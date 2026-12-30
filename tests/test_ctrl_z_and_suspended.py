"""CZ1: ctrl+z in an agent's pane undoes, and a suspended agent gets a Resume button.

Measured in a scratch tmux (3.8) on a scratch home with Claude Code 2.1.340, run as a fleet
pane runs it (the pane's first process): ``send-keys C-_`` took back the text just typed, and
``send-keys C-z`` printed "Claude Code is suspended. Run `fg` to bring it back · ctrl+_ to undo
typing" and left it reading nothing, ``ps`` state ``Ss+`` (the kernel discards a ``SIGTSTP``
to a process whose group has no parent in its session), until a ``SIGCONT`` brought its prompt
back. A raw reader in a pane got ``1a`` for ``C-z`` and ``C-S-z``, ``1b 1a`` for ``C-M-z``,
``1f`` for ``C-_``.

What these pin: an agent's pane sends its adapter's undo key for ctrl+z and never the byte
(nothing for an agent with none, or a chord on z), says so once a run, and leaves ctrl+z as it
was in every other pane and on the sidebar; the process table's state column; the listing's
``suspended`` flag; the bar over a pane whose tree holds a stopped process, or whose agent's
screen says it waits; and a Resume that signals that tree's stopped processes and nothing else.
"""

from __future__ import annotations

import asyncio
import signal
import sys
import time
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, TypeVar

import pytest
from textual import events
from textual.app import App, ComposeResult
from textual.geometry import Spacing
from textual.notifications import SeverityLevel
from textual.pilot import Pilot
from textual.widgets import Button

from aisquare.cli.ui import icons
from aisquare.cli.ui.sidebar import STATE_CHIP, agent_row_text, row_mark
from aisquare.cli.ui.suspended_bar import PROGRAM_STOPPED_WORDS, SuspendedBar
from aisquare.cli.ui.terminal import (
    NO_SUSPEND_TOLD,
    UNDO_TOLD,
    SelectionHost,
    TerminalPane,
)
from aisquare.cli.ui.theme import ACTION_BUTTON
from aisquare.cli.ui.views import project as project_view
from aisquare.cli.ui.views.agent import AgentView, info_line
from aisquare.cli.ui.views.project import ManagerTab
from aisquare.core import keys, process_table
from aisquare.core.agent_adapters import adapters, get_adapter
from aisquare.core.agent_adapters.claude_screen import PROMPT_MARK, suspended_showing
from aisquare.core.tmux import TmuxServer
from aisquare.models import FleetAgent, FleetAgentState, FleetAgentStatus, ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import suspended
from tests.pane_harness import FakePane, FakeTmux, post_terminal_input

T = TypeVar("T")

SIGCONT: int = getattr(signal, "SIGCONT", 0)
"""Read so on Windows too, whose ``signal`` has none: the tests that send it are skipped there."""
posix_only = pytest.mark.skipif(
    sys.platform == "win32", reason="no SIGCONT and no ps on Windows: rlx's fleet has no tmux there"
)

#: Claude Code 2.1.340's screen after ctrl+z, as capture-pane gave it in the scratch tmux.
SUSPENDED_SCREEN = [
    "Claude Code is suspended. Run `fg` to bring it back · ctrl+_ to undo typing",
    "",
]
#: Its prompt again after the SIGCONT, inline: the line stays above the box it drew.
RESUMED_SCREEN = [
    "Claude Code is suspended. Run `fg` to bring it back · ctrl+_ to undo typing",
    "─" * 60,
    f"{PROMPT_MARK} abc",
    "─" * 60,
    "  ⏵⏵ auto mode on (shift+tab to cycle)",
]
#: The line merely QUOTED (review of #914): a search's hits, as Claude Code shows a tool's
#: result in its transcript, indented under it; the agent is not suspended.
QUOTED = [
    '● Search(pattern: "is suspended", path: "tests")',
    "  ⎿  tests/test_ctrl_z_and_suspended.py:64:",
    "     Claude Code is suspended. Run `fg` to bring it back · ctrl+_ to undo typing",
    "Claude Code is suspended. Run `fg` to bring it back · ctrl+_ to undo typing",
]
#: A permission dialog under it, as Claude Code draws one: no input box while it is up.
PERMISSION_DIALOG = [
    "─" * 60,
    " Bash command",
    "",
    "   grep -rn suspended tests",
    "   Search the tests",
    "",
    " Do you want to proceed?",
    f" {PROMPT_MARK} 1. Yes",
    "   2. No, and tell Claude what to do differently (esc)",
]
#: A picker the person opened under it, its footer last.
PICKER = [
    " Select model",
    f" {PROMPT_MARK} 1. Default (recommended)",
    "   2. Opus",
    " Enter to confirm · Esc to exit",
]
LINE = SUSPENDED_SCREEN[0]


def run(coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


async def wait_until(
    pilot: Pilot[None], predicate: Callable[[], bool], timeout: float = 3.0
) -> None:
    """Poll ``predicate`` between event-loop turns; fail loudly on timeout."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        await pilot.pause(0.02)
        if predicate():
            return
    raise AssertionError(f"condition not met within {timeout:.1f}s")


@pytest.fixture
def fake() -> FakeTmux:
    tmux = FakeTmux()
    tmux.panes["%1"] = FakePane(screen=[f"{PROMPT_MARK} "], cursor=(2, 0))
    return tmux


@pytest.fixture(autouse=True)
def forgotten() -> None:
    suspended.forget()


class Host(SelectionHost):
    """Panes as an agent view and a non-agent page build them, with toasts recorded."""

    def __init__(
        self,
        server: TmuxServer,
        *,
        agent: bool = True,
        undo_key: str | None = None,
        panes: int = 1,
    ) -> None:
        super().__init__()
        self._server = server
        self._agent = agent
        self._undo_key = undo_key
        self._panes = panes
        self.notices: list[tuple[str, SeverityLevel]] = []

    def compose(self) -> ComposeResult:
        for n in range(self._panes):
            yield TerminalPane(
                "%1",
                server=self._server,
                agent=self._agent,
                undo_key=self._undo_key,
                id=f"pane{n}",
            )

    def pane(self, n: int = 0) -> TerminalPane:
        return self.query_one(f"#pane{n}", TerminalPane)

    def notify(
        self,
        message: str,
        *,
        title: str = "",
        severity: SeverityLevel = "information",
        timeout: float | None = None,
        markup: bool = True,
    ) -> None:
        self.notices.append((message, severity))


def _typed(fake: FakeTmux, tmp_path: Path, raw: list[str], **host: Any) -> Host:
    """``raw`` typed into pane 0 as a terminal sends it, through Textual's parser."""

    async def drive() -> Host:
        app = Host(fake.server(tmp_path), **host)
        async with app.run_test(size=(60, 6)) as pilot:
            app.pane().focus()
            await pilot.pause()
            for chunk in raw:
                post_terminal_input(app, chunk)
                await pilot.pause()
        return app

    return run(drive())


# --- the key ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "carries"),
    [
        ("C-z", True),  # 1a
        ("C-S-z", True),  # 1a: the shift is lost on a pane that asked for no extended keys
        ("C-M-z", True),  # 1b 1a
        ("C-M-S-z", True),
        ("C-Z", True),
        ("C-_", False),  # 1f: Claude Code's undo
        ("M-z", False),
        ("z", False),
        ("C-a", False),
        ("Z", False),
    ],
)
def test_every_ctrl_chord_on_z_carries_the_suspend_byte(name: str, carries: bool) -> None:
    assert keys.carries_suspend(name) is carries


def test_claude_codes_undo_is_its_chat_undo_and_no_adapter_undoes_with_the_suspend_byte() -> None:
    assert get_adapter("claude-code").undo_key == "C-_"
    assert get_adapter("codex").undo_key is None  # none measured: ctrl+z sends nothing
    for adapter in adapters():
        undo = adapter.undo_key
        assert undo is None or not keys.carries_suspend(undo), adapter.id


@pytest.mark.parametrize("undo", [get_adapter("claude-code").undo_key, "M-u"])
def test_ctrl_z_in_an_agent_pane_sends_the_agents_undo_key_never_ctrl_z(
    fake: FakeTmux, tmp_path: Path, undo: str
) -> None:
    """The pane sends what its adapter says, whatever that is, for the byte a terminal sends."""
    app = _typed(fake, tmp_path, ["a", "\x1a", "b"], undo_key=undo)
    sent = fake.sent()
    assert (undo,) in sent, sent
    assert all(not any(keys.carries_suspend(arg) for arg in call) for call in sent), sent
    assert app.notices == [(UNDO_TOLD, "information")]


@pytest.mark.parametrize("undo", [get_adapter("codex").undo_key, "C-z", "C-M-z"])
def test_ctrl_z_sends_nothing_to_an_agent_with_no_undo_key(
    fake: FakeTmux, tmp_path: Path, undo: str | None
) -> None:
    """Codex has none; an undo key that is itself the suspend byte is never sent either
    (defence in depth: the adapters are pinned above, a tester's mutant on #914)."""
    app = _typed(fake, tmp_path, ["\x1a"], undo_key=undo)
    assert fake.sent() == []
    assert app.notices == [(NO_SUSPEND_TOLD.format(key="Ctrl+Z"), "information")]


@pytest.mark.parametrize("key", ["ctrl+shift+z", "alt+ctrl+z"])
def test_a_chord_on_z_sends_nothing_to_an_agent_even_with_an_undo_key(
    fake: FakeTmux, tmp_path: Path, key: str
) -> None:
    """Shift or alt held with ctrl+z: still the suspend byte, and no undo is meant."""

    async def drive() -> Host:
        app = Host(fake.server(tmp_path), undo_key="C-_")
        async with app.run_test(size=(60, 6)) as pilot:
            app.pane().focus()
            await pilot.pause()
            app.pane().post_message(events.Key(key, None))
            await pilot.pause()
        return app

    app = run(drive())
    assert fake.sent() == []
    assert len(app.notices) == 1 and "can't be suspended" in app.notices[0][0]


def test_ctrl_z_in_a_pane_that_shows_no_agent_still_types_it(
    fake: FakeTmux, tmp_path: Path
) -> None:
    """A sign-in, an editor, a fix's shell, any tmux pane: a shell there has job control."""
    app = _typed(fake, tmp_path, ["\x1a"], agent=False, undo_key="C-_")
    assert fake.sent() == [("C-z",)]
    assert app.notices == []


def test_the_toast_is_said_once_a_run_across_every_pane_and_again_in_the_next_run(
    fake: FakeTmux, tmp_path: Path
) -> None:
    async def drive() -> Host:
        app = Host(fake.server(tmp_path), undo_key="C-_", panes=2)
        async with app.run_test(size=(60, 12)) as pilot:
            for n in (0, 1, 0):
                app.pane(n).focus()
                await pilot.pause()
                post_terminal_input(app, "\x1a")
                await pilot.pause()
        return app

    first = run(drive())
    assert fake.sent() == [("C-_",)] * 3
    assert first.notices == [(UNDO_TOLD, "information")]
    again = run(drive())  # a new run: said again, once
    assert again.notices == [(UNDO_TOLD, "information")]


# --- the process table and the screen ----------------------------------------------------


def test_the_process_table_reads_each_processs_state_and_a_five_column_line_still() -> None:
    table = process_table.parse(
        "  100     1   0.0  1024 01:00 Ss+\n"
        "  101   100   0.0  2048 00:30 T\n"
        "  102   100   1.5  4096 00:30 R+\n"
        "  103     1   0.0   512 00:10\n"
        "  104     1   0.0   512 00:10 t+\n"
    )
    assert {pid: (p.state, p.stopped) for pid, p in table.procs.items()} == {
        100: ("Ss+", False),
        101: ("T", True),
        102: ("R+", False),
        103: ("", False),
        104: ("t+", False),  # Linux's stopped by a debugger: its tracer resumes it, never rlx
    }
    # comm stays last (AS1): it may hold spaces, so it is the rest of the line.
    assert process_table.ps_argv() is None or process_table.ps_argv()[-1].endswith(",state=,comm=")  # type: ignore[index]


def _wrapped(line: str, width: int) -> list[str]:
    """``line`` as tmux shows it soft-wrapped at ``width``, each row's trailing blanks gone."""
    return [line[at : at + width].rstrip() for at in range(0, len(line), width)]


@pytest.mark.parametrize(
    ("rows", "shown"),
    [
        (SUSPENDED_SCREEN, True),
        (["\x1b[1mClaude Code is suspended. Run `fg` to bring it back\x1b[0m"], True),
        (["older rows", LINE, "", LINE, "", ""], True),  # resized while suspended: said twice
        (_wrapped(LINE, 30), True),  # a narrow pane: wrapped, one row's wrap on a space
        (_wrapped(LINE, 13), True),
        (RESUMED_SCREEN, False),
        ([f"{PROMPT_MARK} hello", "  ⏵⏵ auto mode on"], False),
        # Quoted (review of #914): never suspended, so the dialog's Enter is the dialog's.
        (QUOTED + PERMISSION_DIALOG, False),
        (QUOTED + PICKER, False),
        (QUOTED[:3], False),  # indented under a tool's result, even as the last row
        ([LINE, *PERMISSION_DIALOG], False),  # starting its row, but not the last
        ([LINE + "  Esc to cancel"], False),  # more on its row
        ([f"{LINE} · Enter to confirm"], False),
        (["note:", *_wrapped(LINE, 30)[1:]], False),  # a wrap's tail alone
    ],
)
def test_claude_codes_suspended_screen_is_its_line_ending_the_screen(
    rows: list[str], shown: bool
) -> None:
    assert suspended_showing(rows) is shown


def test_claude_code_reads_its_own_screen_and_codex_none() -> None:
    screen = get_adapter("claude-code").screen
    assert screen is not None and screen.suspended_on_screen is suspended_showing
    codex = get_adapter("codex").screen
    assert codex is None or codex.suspended_on_screen is None


# --- telling it, and resuming it ----------------------------------------------------------

#: A pane whose root (100) runs a child stopped (101) with a grandchild stopped (103) and one
#: running (102); 200 is stopped too, under another parent: never this pane's to continue.
PS = (
    "  100     1   0.0  1024 01:00 Ss+\n"
    "  101   100   0.0  2048 00:30 T\n"
    "  102   100   0.0  2048 00:30 S\n"
    "  103   101   0.0   512 00:10 T\n"
    "  200     1   0.0   512 00:10 T\n"
)


@posix_only
def test_resume_signals_the_trees_stopped_processes_deepest_first_and_nothing_else() -> None:
    sent: list[tuple[int, int]] = []
    pids = suspended.resume(100, reader=lambda: PS, signaller=lambda p, s: sent.append((p, s)))
    assert pids == (103, 101)
    assert sent == [(103, SIGCONT), (101, SIGCONT)]


@posix_only
def test_resume_continues_the_agent_itself_only_when_its_screen_says_it_waits() -> None:
    running = PS.replace(" T\n", " S\n")
    sent: list[int] = []
    record: suspended.Signaller = lambda pid, sig: sent.append(pid)  # noqa: E731
    assert suspended.resume(100, reader=lambda: running, signaller=record) == ()
    assert suspended.resume(100, waiting=True, reader=lambda: running, signaller=record) == (100,)
    assert suspended.resume(999, waiting=True, reader=lambda: running, signaller=record) == ()
    assert sent == [100]


@posix_only
def test_resume_skips_a_process_gone_since_the_read() -> None:
    def gone(pid: int, sig: int) -> None:
        if pid == 103:
            raise ProcessLookupError(pid)

    assert suspended.resume(100, reader=lambda: PS, signaller=gone) == (101,)


@posix_only
def test_resume_checks_each_pid_again_just_before_its_signal() -> None:
    """Review of #914: a stopped pid that exited after the first read may name another
    process by the signal. Each is read again: still under the pane's root by its parents,
    and still stopped, or it is not continued."""
    reads = [
        PS,
        PS.replace("  103   101", "  103     1"),  # 103: another process now, not the tree's
        PS.replace("  101   100   0.0  2048 00:30 T", "  101   100   0.0  2048 00:30 S"),
    ]
    sent: list[int] = []
    pids = suspended.resume(
        100, reader=lambda: reads.pop(0), signaller=lambda pid, sig: sent.append(pid)
    )
    assert pids == () and sent == []  # 103 left the tree, 101 runs again: neither continued
    assert reads == []  # one read for the targets, then one just before each signal


def test_a_listing_reads_ps_once_for_every_row_and_not_at_all_with_no_pane() -> None:
    reads: list[int] = []

    def reader() -> str:
        reads.append(1)
        return PS

    assert suspended.stopped_rows({}, reader) == {}
    assert reads == []
    # Each row with its tree stopped, and whether the stopped one is its root, the agent.
    assert suspended.stopped_rows({"a": 100, "b": 102, "c": 300}, reader) == {"a": False}
    assert suspended.stopped_rows({"b": 101}, reader) == {"b": True}  # the kept read
    assert reads == [1]


def _status(
    *,
    agent: str = "claude-code",
    stopped: bool = False,
    program: bool = False,
    state: FleetAgentState = "waiting",
    label: str = "coder-1",
) -> FleetAgentStatus:
    """A live row in ``state``: ``stopped``, its agent itself stopped (the listing's
    ``suspended``); ``program``, a program it runs stopped (``program_stopped``)."""
    row = FleetAgent(
        id=f"fa_{label}",
        project_id="prj_1",
        label=label,
        role="manager" if label == fleet_service.MANAGER_LABEL else "coder",
        agent=agent,
        pane_id="%1",
        cwd=Path.cwd(),
        created_at=datetime.now(UTC),
    )
    return FleetAgentStatus(
        agent=row,
        state=state,
        detail="needs a yes" if state == "attention" else None,
        suspended=stopped,
        program_stopped=program,
    )


def test_the_sidebar_row_and_the_agents_header_both_say_suspended() -> None:
    """One test for the row's mark, its word and the header's state, so no two disagree: a
    header saying "waiting" beside a row saying "suspended" was the manager's catch on cz-01."""
    said = f"{icons.SUSPENDED_ICON} suspended"
    status = _status(stopped=True)
    assert row_mark(status) == (icons.SUSPENDED_ICON, "paused")
    assert said in agent_row_text(status).plain
    header = info_line(status).plain
    assert said in header and "waiting" not in header
    assert row_mark(_status()) != row_mark(status)
    assert said not in info_line(_status()).plain and "waiting" in info_line(_status()).plain
    dumped = set(_status(stopped=True, program=True).model_dump())
    assert not {"suspended", "program_stopped"} & dumped  # out of every dump: fleet ls, Remote
    # Neither says it where something else is said first: a failed hand-over, an end.
    for update in ({"handover_failed": True}, {"state": "exited"}, {"state": "paused"}):
        other = status.model_copy(update=update)
        assert said not in agent_row_text(other).plain, update
        assert said not in info_line(other).plain, update
        assert row_mark(other)[0] != icons.SUSPENDED_ICON, update


@pytest.mark.parametrize("state", ["attention", "working", "waiting"])
def test_a_stopped_program_keeps_the_agents_own_state_needs_you_first(
    state: FleetAgentState,
) -> None:
    """Tester's MAJOR on #914: a stopped program under a running agent (a grandchild in
    state T, as the listing test reads it) is not the agent suspended. The row keeps its own
    mark (the needs-you mark for attention), its word and its header."""
    plain, held = _status(state=state), _status(state=state, program=True)
    assert row_mark(held) == row_mark(plain) == (STATE_CHIP[state][0], state)
    assert agent_row_text(held).plain == agent_row_text(plain).plain
    assert info_line(held).plain == info_line(plain).plain
    assert "suspended" not in agent_row_text(held).plain + info_line(held).plain


class ViewHost(App[None]):
    def __init__(self, server: TmuxServer, status: FleetAgentStatus) -> None:
        super().__init__()
        self._server = server
        self._status = status
        self.notices: list[str] = []

    def compose(self) -> ComposeResult:
        yield AgentView(self._status, server=self._server, escape_key="f12", id="view")

    def notify(self, message: str, **_kwargs: Any) -> None:
        self.notices.append(message)


def _resumable(bar: SuspendedBar) -> bool:
    """The bar and its row shown, the Resume button mounted (made the first time it shows)."""
    return bool(bar.display and bar.row.display and bar.row.query("#suspended-resume"))


def _resume_button(bar: SuspendedBar) -> Button:
    return bar.row.query_one("#suspended-resume", Button)


#: The agent itself (the pane's root, 100) stopped, nothing under it; 200, outside it, too.
PS_AGENT_STOPPED = (
    "  100     1   0.0  1024 01:00 T\n"
    "  101   100   0.0  2048 00:30 S\n"
    "  102   100   0.0  2048 00:30 S\n"
    "  103   101   0.0   512 00:10 S\n"
    "  200     1   0.0   512 00:10 T\n"
)


@pytest.fixture
def signals(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, int]]:
    """Every signal a Resume sends, recorded, never sent: the pane's pid is 100 and the
    process table :data:`PS_AGENT_STOPPED`."""
    sent: list[tuple[int, int]] = []
    monkeypatch.setattr(TmuxServer, "pane_pid", lambda self, pane_id: 100)
    monkeypatch.setattr(SuspendedBar, "reader", staticmethod(lambda: PS_AGENT_STOPPED))
    monkeypatch.setattr(
        SuspendedBar, "signaller", staticmethod(lambda pid, sig: sent.append((pid, sig)))
    )
    return sent


@posix_only
def test_a_stopped_agent_gets_the_notice_over_its_pane_and_a_large_resume_under_it(
    fake: FakeTmux, tmp_path: Path, signals: list[tuple[int, int]]
) -> None:
    """The owner's design: the one-line notice at the top, and Resume under the pane, after
    the agent's own suspended line, as the Manager tab's Start manager is drawn: a primary
    button at Textual's own height in the one shared rule (``theme.ACTION_BUTTON``)."""

    async def drive() -> tuple[str, tuple[int, int, int], Button, bool, bool]:
        app = ViewHost(fake.server(tmp_path), _status(stopped=True))
        async with app.run_test(size=(80, 16)) as pilot:
            view = app.query_one("#view", AgentView)
            bar = app.query_one("#agent-suspended", SuspendedBar)
            await wait_until(pilot, lambda: _resumable(bar))
            await pilot.pause()
            words = str(bar.query_one(".suspended-words").render())
            button = _resume_button(bar)
            places = (bar.region.y, view.pane.region.y, button.region.y)
            assert view.pane.region.bottom <= button.region.y - 1  # its margin under the pane
            assert button.region.height == 3  # Textual's own height, as Start manager's
            button.press()
            await wait_until(pilot, lambda: bar.resumed is not None)
            await wait_until(pilot, lambda: not bar.display)
            return words, places, button, view.pane.suspended, bar.row.display

    words, (top, pane, under), button, still, row = run(drive())
    assert words == f"{icons.SUSPENDED_ICON} This agent is suspended."
    assert top < pane < under
    assert button.variant == "primary" and not button.compact
    assert ACTION_BUTTON in button.classes
    assert button.styles.margin == Spacing(1, 1, 1, 1)  # Start manager's (views/project.py)
    assert signals == [(100, SIGCONT)]  # the agent alone, never 200
    assert (still, row) == (False, False)


@posix_only
def test_enter_in_a_pane_whose_agent_is_stopped_resumes_it_and_types_nothing(
    fake: FakeTmux, tmp_path: Path, signals: list[tuple[int, int]]
) -> None:
    async def drive() -> None:
        app = ViewHost(fake.server(tmp_path), _status(stopped=True))
        async with app.run_test(size=(80, 16)) as pilot:
            view = app.query_one("#view", AgentView)
            bar = app.query_one("#agent-suspended", SuspendedBar)
            await wait_until(pilot, lambda: bar.display and view.pane.frames >= 1)
            view.pane.focus()
            await pilot.pause()
            post_terminal_input(app, "\r")
            await wait_until(pilot, lambda: bar.resumed is not None)

    run(drive())
    assert signals == [(100, SIGCONT)]
    assert not any("Enter" in call for call in fake.sent()), fake.sent()


@posix_only
def test_a_stopped_program_of_a_working_agent_gets_its_own_words_and_enter_reaches_the_agent(
    fake: FakeTmux,
    tmp_path: Path,
    signals: list[tuple[int, int]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review of #914: the agent still reads its keys while a program it runs is stopped, so
    Enter is the agent's, and the bar does not say the agent is suspended; its button
    continues the program."""
    monkeypatch.setattr(SuspendedBar, "reader", staticmethod(lambda: PS))

    async def drive() -> tuple[str, list[tuple[str, ...]]]:
        app = ViewHost(fake.server(tmp_path), _status(state="attention", program=True))
        async with app.run_test(size=(80, 16)) as pilot:
            view = app.query_one("#view", AgentView)
            bar = app.query_one("#agent-suspended", SuspendedBar)
            await wait_until(pilot, lambda: _resumable(bar) and view.pane.frames >= 1)
            words = str(bar.query_one(".suspended-words").render())
            view.pane.focus()
            await pilot.pause()
            post_terminal_input(app, "\r")
            await wait_until(pilot, lambda: ("Enter",) in fake.sent())
            typed = fake.sent()
            assert signals == [] and bar.resumed is None
            _resume_button(bar).press()
            await wait_until(pilot, lambda: bar.resumed is not None)
            return words, typed

    words, typed = run(drive())
    assert words == f"{icons.SUSPENDED_ICON} {PROGRAM_STOPPED_WORDS}"
    assert ("Enter",) in typed
    assert signals == [(103, SIGCONT), (101, SIGCONT)]  # the program's, never the agent's


@pytest.mark.parametrize(
    "screen",
    [QUOTED + PERMISSION_DIALOG, QUOTED + PICKER, QUOTED[:3]],
    ids=["above-a-permission-dialog", "above-a-picker", "inside-a-tool-result"],
)
def test_the_line_quoted_on_screen_shows_no_bar_and_enter_reaches_the_agent(
    fake: FakeTmux, tmp_path: Path, signals: list[tuple[int, int]], screen: list[str]
) -> None:
    """The blocker on #914, reproduced live by its tester: Claude Code's suspended line on
    screen in a search's result, a permission dialog or a picker under it. No bar, Enter
    answers the dialog, and nothing is signalled."""
    fake.panes["%1"] = FakePane(screen=list(screen))

    async def drive() -> tuple[bool, bool, bool]:
        app = ViewHost(fake.server(tmp_path), _status())
        async with app.run_test(size=(80, 20)) as pilot:
            view = app.query_one("#view", AgentView)
            bar = app.query_one("#agent-suspended", SuspendedBar)
            await wait_until(pilot, lambda: view.pane.frames >= 1)
            view.pane.focus()
            await pilot.pause()
            post_terminal_input(app, "\r")
            await wait_until(pilot, lambda: ("Enter",) in fake.sent())
            bar.resume()  # nothing in the pane is suspended: a Resume does nothing
            await pilot.pause()
            return bar.display, view.pane.suspended, view.pane.waits_to_continue

    assert run(drive()) == (False, False, False)
    assert signals == []


@posix_only
def test_claude_codes_own_suspended_screen_gets_the_bar_and_resume_continues_it(
    fake: FakeTmux, tmp_path: Path, signals: list[tuple[int, int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fleet's real case: no process stopped, the agent waits for its SIGCONT.

    The resumed screen comes up as the SIGCONT is sent, by the signaller's stand-in, as the
    real signal brings it back. The test put it up just before its press: on a slow runner the
    pane read it before the press was handled, the bar went, Resume found nothing suspended,
    and the test waited out its 3 s (ci.yml 50256136328 and 50314217939)."""
    monkeypatch.setattr(SuspendedBar, "reader", staticmethod(lambda: PS.replace(" T\n", " S\n")))
    fake.panes["%1"] = FakePane(screen=list(SUSPENDED_SCREEN))

    def continued(pid: int, sig: int) -> None:  # the SIGCONT brings Claude Code's prompt back
        signals.append((pid, sig))
        if sig == SIGCONT:
            fake.panes["%1"].screen = list(RESUMED_SCREEN)

    monkeypatch.setattr(SuspendedBar, "signaller", staticmethod(continued))

    async def drive() -> tuple[bool, str, bool]:
        app = ViewHost(fake.server(tmp_path), _status())
        async with app.run_test(size=(80, 16)) as pilot:
            view = app.query_one("#view", AgentView)
            bar = app.query_one("#agent-suspended", SuspendedBar)
            await wait_until(pilot, lambda: _resumable(bar))
            waited = view.pane.waits_to_continue
            words = str(bar.query_one(".suspended-words").render())
            _resume_button(bar).press()
            await wait_until(pilot, lambda: bar.resumed is not None and not bar.display)
            return waited, words, view.pane.suspended

    waited, words, still = run(drive())
    assert waited and not still
    assert words == f"{icons.SUSPENDED_ICON} This agent is suspended."
    assert signals == [(100, SIGCONT)]


@posix_only
def test_the_bar_does_not_hide_claude_codes_suspended_line_by_taking_the_panes_rows(
    fake: FakeTmux, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bar and its Resume take rows from the pane, which until the debounced resize shows
    the pane's LAST rows: the line, at the top of Claude Code's screen, is not among them. Read
    off the rows shown, the bar went, the pane grew back, the next frame put it up again, and
    each turn put the resize off (polled at 50 ms, for good): the bar blinked and a Resume
    pressed while it was down did nothing. The line is read off the pane's whole screen. Here
    tmux holds the window at its size, the window before the resize held open."""
    fake.panes["%1"] = FakePane(screen=list(SUSPENDED_SCREEN), height=15)
    fake.apply_resize = False
    shows: list[tuple[bool, int]] = []
    show = SuspendedBar.show

    def told(bar: SuspendedBar, shown: bool) -> None:
        shows.append((shown, bar.pane.content_size.height))
        show(bar, shown)

    monkeypatch.setattr(SuspendedBar, "show", told)

    async def drive() -> tuple[int, bool]:
        app = ViewHost(fake.server(tmp_path), _status())
        async with app.run_test(size=(80, 16)) as pilot:
            pane = app.query_one("#view", AgentView).pane
            bar = app.query_one("#agent-suspended", SuspendedBar)
            await wait_until(pilot, lambda: _resumable(bar) and pane.content_size.height < 15)
            read = len(fake.captures)
            await wait_until(pilot, lambda: len(fake.captures) >= read + 2)
            return pane.content_size.height, bar.display

    rows, shown = run(drive())
    assert shows[0] == (True, 15), "the pane showed all of the screen when the bar came"
    assert rows < 15, "the bar took the pane's rows"
    assert shows == [(True, 15)] and shown


def test_an_agent_that_is_not_suspended_shows_no_bar_and_enter_reaches_it(
    fake: FakeTmux, tmp_path: Path, signals: list[tuple[int, int]]
) -> None:
    async def drive() -> bool:
        app = ViewHost(fake.server(tmp_path), _status())
        async with app.run_test(size=(80, 10)) as pilot:
            view = app.query_one("#view", AgentView)
            await wait_until(pilot, lambda: view.pane.frames >= 1)
            view.pane.focus()
            await pilot.pause()
            post_terminal_input(app, "\r")
            await pilot.pause()
            bar = app.query_one("#agent-suspended", SuspendedBar)
            bar.resume()  # no bar: a Resume asked anyway sends nothing
            await pilot.pause()
            return bool(bar.display or bar.row.display or bar.row.query("#suspended-resume"))

    assert run(drive()) is False  # no bar, and no button made: nothing restyled for it
    assert signals == []
    assert ("Enter",) in fake.sent()


@posix_only
def test_a_resume_drops_the_kept_read_so_the_next_listing_does_not_flag_it_again() -> None:
    """Tester's mutant on #914: with the kept ``ps`` read left after a Resume, the listing
    flagged the row again for up to ten seconds, the bar came back and took Enter."""
    tables = [PS_AGENT_STOPPED]
    reads: list[int] = []

    def reader() -> str:
        reads.append(1)
        return tables[0]

    assert suspended.stopped_rows({"a": 100}, reader) == {"a": True}

    def continued(pid: int, sig: int) -> None:
        tables[0] = PS_AGENT_STOPPED.replace("01:00 T", "01:00 S")

    assert suspended.resume(100, reader=reader, signaller=continued) == (100,)
    before = len(reads)
    assert suspended.stopped_rows({"a": 100}, reader) == {}
    assert len(reads) == before + 1  # read again, not the kept table


class ManagerHost(App[None]):
    """The Manager tab as the shell holds it, its manager shown on the fake tmux."""

    def __init__(self, tmp_path: Path) -> None:
        super().__init__()
        self.project = ProjectInfo(id="prj_1", root=tmp_path)

    def compose(self) -> ComposeResult:
        yield ManagerTab(self.project, escape_key="f12", id="tab")


@posix_only
def test_the_manager_tabs_pane_undoes_on_ctrl_z_and_its_bar_resumes_the_manager(
    fake: FakeTmux,
    tmp_path: Path,
    signals: list[tuple[int, int]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tester's mutants on #914: nothing pinned that the manager's pane, the one typed into
    most, never sends the suspend byte, nor that its bar resumes it."""
    server = fake.server(tmp_path)
    monkeypatch.setattr(ManagerTab, "refresh_from_service", lambda self: None)
    monkeypatch.setattr(
        project_view, "TmuxServer", lambda *_a, **_k: SimpleNamespace(at=lambda _at: server)
    )
    manager = _status(label=fleet_service.MANAGER_LABEL)

    async def drive() -> tuple[list[tuple[str, ...]], str]:
        app = ManagerHost(tmp_path)
        async with app.run_test(size=(80, 20)) as pilot:
            tab = app.query_one("#tab", ManagerTab)
            tab.show(manager)
            pane = tab.query_one("#manager-pane", TerminalPane)
            await wait_until(pilot, lambda: pane.frames >= 1)
            pane.focus()
            await pilot.pause()
            for chunk in ("a", "\x1a", "b"):
                post_terminal_input(app, chunk)
                await pilot.pause()
            typed = fake.sent()
            tab.show(manager.model_copy(update={"suspended": True}))
            bar = tab.query_one("#manager-suspended", SuspendedBar)
            await wait_until(pilot, lambda: _resumable(bar))
            words = str(bar.query_one(".suspended-words").render())
            # One rule for both (theme.ACTION_BUTTON): Start manager kept its own look.
            start = tab.query_one("#start-manager", Button)
            looks = {(b.variant, b.compact, b.styles.margin) for b in (start, _resume_button(bar))}
            assert looks == {("primary", False, Spacing(1, 1, 1, 1))}, looks
            _resume_button(bar).press()
            await wait_until(pilot, lambda: bar.resumed is not None and not bar.display)
            return typed, words

    typed, words = run(drive())
    assert ("C-_",) in typed, typed
    assert all(not any(keys.carries_suspend(arg) for arg in call) for call in typed), typed
    assert words == f"{icons.SUSPENDED_ICON} This agent is suspended."
    assert signals == [(100, SIGCONT)]
