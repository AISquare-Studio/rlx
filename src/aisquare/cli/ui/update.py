"""The ⬆ row's dialog: update aisquare to the newest release, or say how.

It opens on the release the last check found, which can be a day old, says it is checking,
and asks PyPI again (``services.updates.refresh_latest``, off the UI thread as the dialog
opens). *Restart & update* waits for that answer, for :data:`REFRESH_DEADLINE_SECONDS` at
most: the update installs uv's newest, unpinned, exactly as ``aisquare upgrade`` does, so a
number named before PyPI answered could be one the update does not install (a probe named
0.9.1 and installed 0.9.2). An ask that found no answer, or none by then, leaves the button
on, worded as "the newest release" with the last check's number as that, never as the one
installed. An answer that nothing is newer closes the dialog (``FleetApp._update_refreshed``).
Only the answer to the open dialog's own ask counts, and only by then. Unpinned on purpose: a
pinned receipt (``aisquare-cli==0.8.3``) would hold every later ``uv tool upgrade`` back, a
lasting change to the install nobody asked for (review of #301).

It opens only when the row is clicked or activated, never on its own: a dialog that rose
by itself would take the keys the owner is typing into a pane. *Restart & update* answers
``True`` and the shell hands the terminal to ``aisquare upgrade --one-click``, the path
Doctor's Update takes (``FleetApp.on_doctor_view_hand_off``). Cancel or Escape answers
``False`` and nothing changes.

With nothing newer, the press makes what the same upgrade makes on the release that runs: the
move of a home from before 0.10.2 (#31, *Restart & move*), and the ``tray`` extra an install
lacks when 0.10.1's upgrade moved it here (PL15, *Restart & add*), its icon named as the OS
names it (``install_route.tray_icon``).

An install asq does not update itself (Homebrew, pip, pipx) gets the command that does,
from the same plan ``aisquare upgrade`` builds (:attr:`UpgradePlan.command`,
:attr:`UpgradePlan.reason`), and a Close button: there is nothing to restart into.

Nor is *Restart & update* offered while another program's ``rlx`` or ``relax`` sits where
uv puts this install's commands (:attr:`UpgradePlan.commands_taken`): the update's
reinstall would replace it without a word, so ``aisquare upgrade`` refuses it, and offered
here, asq closed, the command refused, and asq came back after Enter (0.10.1's final
review). The dialog refuses instead, naming the file (:func:`taken_line`), with Close.

Every string reaches the screen as a :class:`rich.text.Text` built with ``append``: a
command or a Remote's name is data, never markup.
"""

from __future__ import annotations

from typing import ClassVar

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from aisquare.services.install_route import tray_icon
from aisquare.services.lifecycle import RESUME_LEFT, UpgradePlan, newer_release, taken_refusal

PLAN_WORKER = "update-plan"
"""The read the row starts before the dialog opens: how this install upgrades, and whether
Remote is on in another process (:func:`~aisquare.services.lifecycle.upgrade_plan`)."""
REFRESH_WORKER = "update-refresh"
"""The dialog's own ask of PyPI as it opens, so the release it names is the newest now."""
PRESS_WORKER = "update-press"
"""*Restart & update*'s read of the agents alive at the press, and its record of them
(``services.updates.agents_alive_now``, ``record_press``): it writes."""
REATTACH_WORKER = "update-reattach"
"""The reopened asq's look at the agents the press recorded, restarting any that are gone."""
CHECK_WORKER = "update-check"
"""The daily release check (``services.updates.check_for_release``)."""


CHECKING = "checking PyPI for the newest release…"
"""The dialog's status line while its ask of PyPI runs."""
UNCONFIRMED = "not confirmed: PyPI did not answer just now"
"""The status line when that ask found no answer: the number shown is the last check's."""
REFRESH_DEADLINE_SECONDS = 5.0
"""How long the dialog waits for its ask's answer, by the clock: past it, the ask counts as
one that found none, and its answer is dropped when it lands. The lookup's own timeout
(``install_route.LOOKUP_TIMEOUT_SECONDS``) is per read, with DNS outside it: a server
trickling its answer held the button off for 36 s (review of #301, m5)."""


def agents_line(live: int) -> str:
    """What the update does to the ``live`` agents: nothing, and what happens if one is gone."""
    if live == 0:
        return "No agent is running."
    if live == 1:
        return (
            "1 agent keeps running; if its pane is gone afterwards, it is restarted on its session."
        )
    return (
        f"{live} agents keep running; any whose pane is gone afterwards is restarted on its "
        "session."
    )


TAKEN_AGAIN = "open the ⬆ row again"
"""The refusal's last step in asq's words (R13: asq names no command to type)."""


def taken_line(plan: UpgradePlan) -> str | None:
    """Why the dialog will not update: the refusal ``aisquare upgrade`` makes over another
    program's ``rlx`` or ``relax`` in uv's directory (``lifecycle.taken_refusal``), naming
    each file, its remedy ending in the ⬆ row; ``None`` when nothing is in the way."""
    return taken_refusal("upgrade", plan.commands_taken, again=TAKEN_AGAIN)


def home_pause_text(plan: UpgradePlan, live: int) -> Text:
    """What the home's move pauses and resumes after it (0.10.2.1), as the plan read it
    (``UpgradePlan.home_busy``: ``home_migration.WhatPauses.said``): the agents by project,
    the watcher, Remote, the other rlx windows, the service and any session rlx cannot resume,
    each once, in rlx's words, and what that costs each agent; or the ``live`` agents the frame
    shows when the plan read none (the reviewer's m7 on #31). asq names no command (R13)."""
    text = Text()
    if plan.home_blocked is not None:
        text.append("⚠ rlx cannot pause everything on this home, so it does not move it: ")
        text.append(plan.home_blocked)
        return text
    if plan.home_move is not None and plan.home_move.startswith(RESUME_LEFT):
        # Moved already by a run that stopped before it resumed: the press resumes, and pauses
        # and moves nothing (the tester's MINOR on #758).
        text.append("The home moved, but the run that moved it stopped before it resumed what")
        text.append(" it paused. rlx resumes:")
        for line in plan.home_busy:
            text.append("\n")
            text.append(line)
        return text
    if not plan.home_busy:
        if live:
            agents = "the running agent" if live == 1 else f"the {live} running agents"
            text.append(
                f"To move it, rlx pauses {agents} and resumes each after it, under its own name."
            )
        else:
            text.append("Nothing runs on this home: nothing is paused.")
        return text
    text.append("To move it, rlx pauses everything that runs on it and resumes it all after:")
    for line in plan.home_busy:
        text.append("\n")
        text.append(line)
    return text


def remote_line(plan: UpgradePlan) -> str | None:
    """:attr:`UpgradePlan.remote_warning`, short: a Remote on in another process."""
    if plan.remote is None:
        return None
    return (
        f"⚠ Remote is on ({plan.remote}): it can fail while the install is replaced, and runs "
        f"{plan.current} until it is started again."
    )


class UpdateScreen(ModalScreen[bool]):
    """Update aisquare ``plan.current`` → the newest release: Restart & update, or Cancel; Esc
    cancels."""

    DEFAULT_CSS = """
    UpdateScreen { align: center middle; }
    UpdateScreen > Vertical { width: 52; max-width: 92%; height: auto; border: heavy $accent;
                              border-title-color: $text; background: $surface; padding: 0 1; }
    UpdateScreen .update-text { height: auto; }
    UpdateScreen #update-buttons { height: auto; align-horizontal: center; padding: 1 0 0 0; }
    UpdateScreen #update-buttons Button { margin: 0 1; }
    """
    BINDINGS: ClassVar = [Binding("escape", "cancel", "cancel")]

    def __init__(
        self, plan: UpgradePlan, live: int, version: str, *, checking: bool = True
    ) -> None:
        super().__init__()
        self.plan = plan
        self.live = live
        """How many agents are alive at the moment the dialog opened."""
        self.version = version
        """The newest release as the dialog knows it: the last check's, then PyPI's answer."""
        self.status: str | None = CHECKING if checking else None
        """What the dialog says of that number: :data:`CHECKING`, :data:`UNCONFIRMED`, or
        nothing once PyPI has answered."""

    @property
    def confirmed(self) -> bool:
        """Whether :attr:`version` is PyPI's answer to the dialog's own ask: else the last
        check's, said as that."""
        return self.status is None

    def show_latest(self, found: str | None) -> None:
        """PyPI's answer to the dialog's ask: ``found`` replaces the number shown, and ``None``
        (no answer) leaves the last check's, saying so. Either way *Restart & update* is on."""
        if found is None:
            self.status = UNCONFIRMED
        else:
            self.version, self.status = found, None
        if not self.is_mounted:
            return
        self.query_one("#update-box", Vertical).border_title = self.heading()
        self.query_one("#update-text", Static).update(self.body())
        for button in self.query("#update-confirm").results(Button):
            button.disabled = False
            button.label = self.confirm_label

    @property
    def moves_home_only(self) -> bool:
        """Whether the press moves a home from before 0.10.2 and installs nothing: the plan has
        a move (``UpgradePlan.home_move``) and :attr:`version` is no newer than the one that
        runs (#31). A newer release PyPI names makes it an update that also moves the home."""
        return (
            self.plan.home_move is not None
            and newer_release(self.version, self.plan.current) is not True
        )

    @property
    def adds_tray_only(self) -> bool:
        """Whether the press adds the tray extra this install lacks and installs nothing newer,
        with no home to move: the plan adds it (``UpgradePlan.tray``) and :attr:`version` is no
        newer than the one that runs (PL15). A newer release makes it an update, which adds it
        too, as every update of such an install does."""
        return (
            self.plan.tray
            and self.plan.home_move is None
            and newer_release(self.version, self.plan.current) is not True
        )

    @property
    def tray_words(self) -> str:
        """What the tray extra shows on this install's OS: the menu bar icon, or the tray's."""
        return tray_icon(self.plan.route.facts.platform)

    @property
    def confirm_label(self) -> str:
        """The press's words: the home moved alone, the tray's icon added alone, or an update."""
        if self.moves_home_only:
            return "Restart & move"
        return "Restart & add" if self.adds_tray_only else "Restart & update"

    @property
    def offers_update(self) -> bool:
        """Whether *Restart & update* is offered: an install asq updates, with nothing of
        another program's in the way (:func:`taken_line`); or the home's move alone, which is
        rlx's own on any install (#31), unless there is something on the home rlx cannot pause
        (``UpgradePlan.home_blocked``), which the dialog says instead."""
        if self.moves_home_only:
            return self.plan.home_blocked is None
        return self.plan.runnable and taken_line(self.plan) is None

    def body(self) -> Text:
        """What the dialog says, above its buttons."""
        text = Text()
        move = self.plan.home_move
        if self.moves_home_only and move is not None:
            if move.startswith(RESUME_LEFT):
                where = move.rpartition(": ")[2]
                text.append(
                    f"rlx closes, finishes the move of its home ({where}) and reopens here.\n"
                )
            else:
                text.append(f"rlx closes, moves its home ({move}) and reopens here.\n")
            text.append(home_pause_text(self.plan, self.live))
            if self.plan.tray:
                # The same run reinstalls the release that runs with the extra (PL15).
                text.append(f"\nIt also adds rlx's {self.tray_words}.")
            if self.status is not None:
                text.append("\n")
                text.append(self.status, style="dim")
            return text
        taken = taken_line(self.plan) if self.plan.runnable else None
        if taken is not None:
            text.append("rlx cannot update this install now: ", style="bold")
            text.append(taken)
            text.append(" The agents keep running.")
            if self.status is not None:
                text.append("\n")
                text.append(self.status, style="dim")
            return text
        if not self.plan.runnable:
            # The way it was installed updates it; asq names no command to type (R13).
            text.append(f"rlx does not update this install itself ({self.plan.reason}).")
            text.append(
                " Update it the way you installed it, then start rlx again. "
                "The agents keep running."
            )
            if self.status is not None:
                text.append("\n")
                text.append(self.status, style="dim")
            return text
        if self.adds_tray_only:
            text.append(f"rlx closes, adds its {self.tray_words} and reopens here.\n")
            text.append(agents_line(self.live))
        elif self.confirmed:
            text.append(f"rlx closes, installs {self.version} and reopens here.\n")
            text.append(agents_line(self.live))
        else:
            text.append(
                f"rlx closes, installs the newest release ({self.version} when last checked) "
                "and reopens here.\n"
            )
            text.append(agents_line(self.live))
        if move is not None and not self.moves_home_only:
            text.append(
                f"\nIt also moves rlx's home ({move}): it pauses every agent for the move and "
                "resumes each after it."
            )
        remote = remote_line(self.plan)
        if remote is not None:
            text.append("\n")
            text.append(remote, style="yellow")
        if self.status is not None:
            text.append("\n")
            text.append(self.status, style="dim")
        return text

    def heading(self) -> Text:
        """``Update aisquare 0.8.2 → 0.8.3`` once PyPI has answered, ``Update aisquare 0.8.2``
        until then: the versions are data, never markup."""
        if self.moves_home_only:
            return Text("Move rlx's home")
        if self.adds_tray_only:
            return Text(f"Add rlx's {self.tray_words}")
        text = Text("Update rlx ")
        text.append(self.plan.current)
        if self.confirmed:
            text.append(" → ")
            text.append(self.version)
        return text

    def compose(self) -> ComposeResult:
        box = Vertical(id="update-box")
        box.border_title = self.heading()
        with box:
            yield Static(self.body(), id="update-text", classes="update-text")
            with Horizontal(id="update-buttons"):
                if self.offers_update:
                    yield Button(
                        self.confirm_label,
                        id="update-confirm",
                        variant="primary",
                        disabled=self.status == CHECKING,
                    )
                    yield Button("Cancel", id="update-cancel")
                else:
                    yield Button("Close", id="update-cancel")

    def on_mount(self) -> None:
        self.query_one("#update-cancel", Button).focus()

    @on(Button.Pressed, "#update-confirm")
    def _confirm(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(True)

    @on(Button.Pressed, "#update-cancel")
    def _cancel(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(False)

    def action_cancel(self) -> None:
        self.dismiss(False)
