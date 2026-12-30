"""The Accounts page's Kimi box, ``accounts add --kimi`` as a box: the add button's ▾, Kimi
Code, and a Kimi row's *Replace key* (#106; *+ Add Kimi account* before). One of the provider
boxes: the box itself is ``ui.provider_dialog.ProviderAddScreen``, Amazon Ergo's the other.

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

from collections.abc import Callable, Sequence
from typing import Any

from rich.text import Text
from textual.app import ComposeResult
from textual.widgets import Select
from textual.worker import Worker

from aisquare.cli.ui import provider_dialog
from aisquare.cli.ui.provider_dialog import ADD_ANOTHER, KeySlot, ProviderAddScreen
from aisquare.core import claude_accounts as core
from aisquare.core.agent_adapters import claude_kimi
from aisquare.core.agent_adapters import claude_provider as provider_core
from aisquare.models import ClaudeAccountStatus
from aisquare.services import kimi_slots

__all__ = ["ADD_ANOTHER", "FIND_REGION", "KimiAddScreen", "KimiSlot"]

FIND_REGION = "find"
"""The region pick that tries both regions (``check_key`` with no region)."""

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

KimiSlot = KeySlot
"""A Kimi account the box can re-key: its number, what the page calls it, its pins
(``provider_dialog.KeySlot``)."""


def kimi_slots_listed(statuses: Sequence[ClaudeAccountStatus]) -> list[KimiSlot]:
    """The Kimi accounts among an overview's rows (their ``provider``), lowest first."""
    return provider_dialog.slots_listed(statuses, provider_core.KIMI)


def kimi_slots_on_disk() -> list[KimiSlot]:
    """The Kimi accounts there are, read from their markers: for a page with no overview yet."""
    return [
        KimiSlot(account.slot, core.label(account), found.region, found.model)
        for account in kimi_slots.kimi_accounts()
        if (found := provider_core.provider_of(account)) is not None
    ]


class KimiAddScreen(ProviderAddScreen):
    """What the key is for (when a Kimi account exists), the key, the region, the model,
    *Add* and *Cancel* (``provider_dialog.ProviderAddScreen``). Answers the :class:`KimiAdded`
    of a key Kimi took, or ``None`` at Cancel or Escape. ``existing`` is the Kimi accounts
    there are (:func:`kimi_slots_listed`), read from disk when not given. ``replacing`` is the
    slot of one of them whose key is to be replaced, an Accounts row's *Replace key* (#106):
    the box opens chosen on it, its region and model shown, the key field focused."""

    PROVIDER = provider_core.KIMI
    PREFIX = provider_core.KIMI  # its widgets' ids (#kimi-key): the provider's own word
    AUTO_FOCUS = "#kimi-key"
    KEY_LABEL = "Kimi Code key"
    KEY_PLACEHOLDER = "sk-kimi-… (from the Kimi Code Console)"
    CHECKING = "Checking the key with Kimi…"
    NO_KEY = "Paste the key from the Kimi Code Console first."

    def on_disk(self) -> list[KimiSlot]:
        return kimi_slots_on_disk()

    def intro(self) -> Text:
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
        return intro

    def pins(self, replacing: KimiSlot | None) -> ComposeResult:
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

    def show_pins(self, chosen: KimiSlot | None) -> None:
        region = self.query_one("#kimi-region", Select)
        model = self.query_one("#kimi-model", Select)
        region.value = chosen.region if chosen is not None else FIND_REGION
        model.value = chosen.model if chosen is not None else provider_core.DEFAULT_MODEL

    def run_add(self, run: Callable[[], Any]) -> Worker[Any]:
        return self.run_worker(
            run, name=ADD_WORKER, group=ADD_WORKER, thread=True, exit_on_error=False
        )

    def adding(self, key: str, slot: str | None) -> Callable[[], Any] | None:
        region_pick = self.query_one("#kimi-region", Select).value
        region = None if region_pick in (FIND_REGION, Select.NULL) else str(region_pick)
        model = str(self.query_one("#kimi-model", Select).value)
        # `kimi_slots.add` looked up at the call: a test stands in for it there.
        return lambda: kimi_slots.add(key, region=region, model=model, slot=slot, new=slot is None)


def failure_words(error: BaseException | None) -> str:
    """What the box says of a failed add (``provider_dialog.failure_words``): the service's own
    words for what it knows (a key Kimi refused, a plan without Kimi Code, Kimi out of reach,
    no Claude Code), the error's for anything else."""
    return provider_dialog.failure_words(error)


def added_words(added: kimi_slots.KimiAdded) -> str:
    """The Accounts page's line once the box answered: ``✓ added Kimi Code (beta) account 8
    (global · k3.1-pro)``, the kind as the add menu names it, its beta mark on it."""
    status = added.status
    provider = status.provider
    where = f" ({provider.region} · {provider.model})" if provider is not None else ""
    kind = provider.shown if provider is not None else provider_core.KIMI_ROW.shown
    did = "replaced the key of" if added.refreshed else "added"
    line = f"✓ {did} {kind} account {status.account.slot}{where}"
    if not status.hooks_installed:
        line += " — rlx's hooks did not install into it"
    if not claude_kimi.auto_selectable(status.account):
        line += " · out of automatic selection until you press Enable"
    for note in added.notes:
        line += f" — {note}"
    return line
