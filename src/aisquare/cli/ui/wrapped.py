"""What stays of a manager that has wrapped up (board task 205): one line on its project's board,
and its conversation, to read.

The line asks for nothing and wakes nobody. It is the newest such manager's until a person hides
it, then the one's before, and it is on the board of a project with one manager left too.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import ClassVar

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.geometry import Size
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Button, Static
from textual.worker import Worker, WorkerState

from aisquare.models import ProjectInfo
from aisquare.services import conversation as conversation_service
from aisquare.services.wrap_up import Ended

CONVERSATION_WORKER = "read-a-conversation"


def said_of(ended: Ended) -> Text:
    """``docs has wrapped up. It finished 3 tasks, the last #14 Write the guide.``"""
    text = Text(ended.name, style="bold")
    text.append(" has wrapped up. ", style="not bold")
    if not ended.finished:
        text.append("It finished no task.", style="not bold dim")
        return text
    many = "" if ended.finished == 1 else "s"
    text.append(f"It finished {ended.finished} task{many}", style="not bold dim")
    if ended.tasks:
        number, title = ended.tasks[0]
        text.append(", the last " + (f"#{number} " if number is not None else ""), "not bold dim")
        text.append(title, style="not bold dim")
    text.append(".", style="not bold dim")
    return text


class LineButton(Button, can_focus=False):
    """A button of :class:`WrappedLine`: clicked, or its key pressed anywhere on the board, and
    not tabbed to. The key is said on it, as on a row of what needs you."""

    def __init__(self, does: str, key: str, *, id: str) -> None:
        super().__init__(Text.assemble((f"{key} ", "bold cyan"), does), id=id, compact=True)
        self.board_key = key


class WrappedLine(Horizontal):
    """The line, with *Read* and *Hide*; no line at all while there is nothing to say."""

    DEFAULT_CSS = """
    WrappedLine { height: 1; padding: 0 1; display: none; }
    WrappedLine #wrapped-said { width: 1fr; text-wrap: nowrap; text-overflow: ellipsis; }
    WrappedLine Button { min-width: 0; margin-left: 1; background: transparent; }
    """

    class Hidden(Message):
        """A person put ``ended``'s line away."""

        def __init__(self, ended: Ended) -> None:
            super().__init__()
            self.ended = ended

    class Read(Message):
        """A person wants to read ``ended``'s conversation."""

        def __init__(self, ended: Ended) -> None:
            super().__init__()
            self.ended = ended

    ended: Ended | None = None

    def compose(self) -> ComposeResult:
        yield Static(id="wrapped-said")
        yield LineButton("Read", "e", id="wrapped-read")
        yield LineButton("Hide", "h", id="wrapped-hide")

    def show(self, ended: Collection[Ended], hidden: Collection[int]) -> bool:
        """The newest of ``ended`` that is not ``hidden``; whether the line came or went."""
        self.ended = next((one for one in ended if one.seq not in hidden), None)
        before, self.display = self.display, self.ended is not None
        if self.ended is not None:
            self.query_one("#wrapped-said", Static).update(said_of(self.ended))
            self.query_one("#wrapped-read").display = self.ended.session_id is not None
        return before != self.display

    @on(Button.Pressed)
    def _pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.act(reads=event.button.id == "wrapped-read")

    def act(self, *, reads: bool) -> None:
        """*Read* or *Hide*, by a click or its key; nothing where there is no line, or no
        conversation of its manager to read."""
        if self.ended is not None and (not reads or self.ended.session_id is not None):
            self.post_message((self.Read if reads else self.Hidden)(self.ended))


class ConversationPages(VerticalScroll):
    """The pages read so far. One put over them moves nothing on screen."""

    keep: int | None = None
    """How far above the end the text on screen starts, until the new page is laid out."""

    def watch_virtual_size(self, laid_out: Size) -> None:
        """The pages have their new height: a refresh after the update can come before it.
        Forced, as Textual scrolls nothing whose scrollbar is not up yet."""
        keep, self.keep = self.keep, None
        if keep is not None:
            self.scroll_to(y=laid_out.height - keep, animate=False, immediate=True, force=True)


class ConversationScreen(ModalScreen[None]):
    """A conversation that is over, its newest page first and the one before it on *Older*."""

    DEFAULT_CSS = """
    ConversationScreen { align: center middle; }
    ConversationScreen > Vertical { width: 116; max-width: 96%; height: 90%;
                                    border: heavy $accent; background: $surface; padding: 0 1; }
    ConversationScreen #conversation-head { height: auto; padding: 0 0 1 0; }
    ConversationScreen #conversation-pages { height: 1fr; scrollbar-gutter: stable; }
    ConversationScreen #conversation-text { height: auto; }
    ConversationScreen #conversation-buttons { height: auto; align-horizontal: right;
                                               margin-top: 1; }
    ConversationScreen #conversation-buttons Button { margin-left: 2; }
    """
    BINDINGS: ClassVar = [
        Binding("escape", "close", "close"),
        Binding("o", "older", "older"),
    ]
    AUTO_FOCUS = "#conversation-pages"

    def __init__(self, project: ProjectInfo, name: str, session_id: str) -> None:
        super().__init__()
        self.project = project
        self.called = name
        self.session_id = session_id
        self._pages: list[Text] = []
        self._before: int | None = None
        self._reading = False

    def compose(self) -> ComposeResult:
        head = Text(f"{self.called}'s conversation", style="bold")
        head.append("\nIt is over: you can read it, not answer it.", style="not bold dim")
        with Vertical():
            yield Static(head, id="conversation-head")
            with ConversationPages(id="conversation-pages"):
                yield Static("reading …", id="conversation-text")
            with Horizontal(id="conversation-buttons"):
                older = Button("Older", id="conversation-older")
                older.disabled = True
                yield older
                yield Button("Close", id="conversation-close", variant="primary")

    def on_mount(self) -> None:
        self._ask_for_a_page()

    def _ask_for_a_page(self) -> None:
        if self._reading:
            return
        self._reading = True
        self.query_one("#conversation-older", Button).disabled = True
        before = self._before
        self.run_worker(
            lambda: conversation_service.read_conversation(
                self.project, self.session_id, before=before
            ),
            name=CONVERSATION_WORKER,
            thread=True,
            exit_on_error=False,  # none is kept, or it cannot be read: said here, not a crash
        )

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.worker.name != CONVERSATION_WORKER:
            return
        if event.state is WorkerState.SUCCESS and event.worker.result is not None:
            self._show_page(event.worker.result)
        elif event.state is WorkerState.ERROR:
            self._reading = False
            error = event.worker.error
            known = isinstance(error, conversation_service.NoConversation)
            why = str(error) if known else f"{type(error).__name__}: {error}"
            if self._pages:
                self.notify(why, severity="warning", timeout=8, markup=False)
            else:
                self.query_one("#conversation-text", Static).update(Text(why))

    def _show_page(self, found: conversation_service.Conversation) -> None:
        """The page before the oldest one shown, put over it with the text on screen kept still."""
        text = self.query_one("#conversation-text", Static)
        page, first = found.page, not self._pages
        self._pages.insert(0, Text.from_ansi("\n".join(page.lines)))
        self._before = int(page.cursor) if page.cursor is not None else None
        pages = self.query_one("#conversation-pages", ConversationPages)
        pages.keep = 0 if first else round(pages.virtual_size.height - pages.scroll_y)
        text.update(Text("\n").join(self._pages) if any(self._pages) else Text("nothing was said"))

        self._reading = False
        self.query_one("#conversation-older", Button).disabled = self._before is None

    @on(Button.Pressed, "#conversation-older")
    def action_older(self) -> None:
        if self._before is not None:
            self._ask_for_a_page()

    @on(Button.Pressed, "#conversation-close")
    def action_close(self) -> None:
        self.dismiss(None)
