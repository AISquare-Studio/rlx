"""*Your own* names for the roles (NT1): one field a role, an empty one keeping its plain name.

App settings ▸ Display ▸ *Names* opens it. It only answers what was typed: the page saves it, as it
saves every other pick there.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import ClassVar

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, Static

from aisquare.core import role_names
from aisquare.services import settings as settings_service


class OwnNamesScreen(ModalScreen[dict[str, str] | None]):
    """A name for each role, as the person types them; ``None`` when they changed their mind."""

    DEFAULT_CSS = """
    OwnNamesScreen { align: center middle; }
    OwnNamesScreen #own-names-box { width: 58; max-width: 96%; height: auto; max-height: 96%;
                                    border: heavy $accent; background: $surface; padding: 0 1; }
    OwnNamesScreen #own-names-head { height: auto; padding: 0 0 1 0; }
    OwnNamesScreen #own-names-fields { height: auto; }
    OwnNamesScreen .own-name { height: 1; }
    OwnNamesScreen .own-name > Label { width: 11; color: $text-muted; }
    OwnNamesScreen Input { width: 26; border: none; height: 1; padding: 0 1;
                           background: $foreground 10%; }
    OwnNamesScreen Input:focus { border: none; background: $foreground 20%; }
    OwnNamesScreen #own-names-status { height: auto; color: $text-error; display: none; }
    OwnNamesScreen #own-names-buttons { height: auto; align-horizontal: right; margin-top: 1; }
    OwnNamesScreen #own-names-buttons Button { margin-left: 2; }
    """
    BINDINGS: ClassVar = [Binding("escape", "cancel", "cancel")]

    def __init__(self, held: Mapping[str, str]) -> None:
        super().__init__()
        self.held = {role: held.get(role, "") for role in role_names.ROLES}

    def compose(self) -> ComposeResult:
        head = Text("Your own names", style="bold")
        head.append(
            "\nLeave one empty to keep the plain name. An agent may answer to its name when it "
            "speaks with you; its work stays the same.",
            style="dim not bold",
        )
        with Vertical(id="own-names-box"):
            yield Static(head, id="own-names-head")
            with VerticalScroll(id="own-names-fields", can_focus=False):
                for role in role_names.ROLES:
                    plain = role_names.PLAIN_NAMES[role]
                    with Horizontal(classes="own-name"):
                        yield Label(plain)
                        yield Input(
                            self.held[role],
                            placeholder=plain,
                            id=f"own-name-{role}",
                        )
            yield Static(id="own-names-status")
            with Horizontal(id="own-names-buttons"):
                yield Button("Use these names", id="own-names-save", variant="primary")
                yield Button("Cancel", id="own-names-cancel")

    @on(Input.Changed)
    def _typed(self, event: Input.Changed) -> None:
        """What was wrong is gone; a name that is too long says so as it is typed or pasted, and
        stays whole in its field."""
        role = (event.input.id or "").removeprefix("own-name-")
        self._say(role_names.too_long(role, event.value))

    def _say(self, wrong: str) -> None:
        status = self.query_one("#own-names-status", Static)
        status.update(Text(wrong))
        status.display = bool(wrong)

    @on(Input.Submitted)
    @on(Button.Pressed, "#own-names-save")
    def _save(self) -> None:
        typed = {
            role: " ".join(self.query_one(f"#own-name-{role}", Input).value.split())
            for role in role_names.ROLES
        }
        wrong = settings_service.wrong_name(typed)
        if wrong is None:
            self.dismiss(typed)
            return
        role, why = wrong
        self._say(why)
        self.query_one(f"#own-name-{role}", Input).focus()

    @on(Button.Pressed, "#own-names-cancel")
    def action_cancel(self) -> None:
        self.dismiss(None)
