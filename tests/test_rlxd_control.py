"""``services.rlxd_control``'s own rules, against a stand-in for its connection: how input is
ordered and answered, what a program's OSC 52 becomes, when a connection is given up and tried
again. tests/test_rlxd_pane.py holds the pane it serves, against the real rlxd."""

from __future__ import annotations

import base64
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, ClassVar

import pytest

from aisquare.cli.ui import terminal as terminal_module
from aisquare.cli.ui.terminal import TerminalPane
from aisquare.core.tmux import Capture, TmuxError
from aisquare.core.tmux_control import Reply
from aisquare.services import rlxd_control, rlxd_host, rlxd_pipe, upgrade_daemons
from aisquare.services.rlxd_control import Cut, Lost, RlxdControl, other_tui, tui_name
from tests.pane_harness import FakePane, FakeTmux
from tests.test_terminal_pane import Host, run, wait_until

PTY = "a" * 32


class Pipe:
    """Stands in for ``rlxd_pipe.RlxdPipe``: a test answers what it was asked."""

    made: ClassVar[list[Pipe]] = []

    def __init__(
        self,
        command: Sequence[str],
        *,
        client: str,
        on_event: Callable[[dict[str, Any]], None],
        on_end: Callable[[], object],
    ) -> None:
        self.client = client
        self.event, self.end = on_event, on_end
        self.asked: list[tuple[str, dict[str, Any], rlxd_pipe.Answer]] = []
        self.ready = self.answered = True
        self.opened_at = time.monotonic()
        self.silent = self.gone = self.finished = False
        Pipe.made.append(self)

    def ask_on_pipe(
        self,
        method: str,
        params: Mapping[str, Any],
        answer: rlxd_pipe.Answer,
        *,
        stream: bool = False,
    ) -> bool:
        if self.gone or self.finished:
            return False
        self.asked.append((method, dict(params), answer))
        return True

    def silent_for(self, seconds: float) -> bool:
        return self.silent

    def finish(self) -> None:
        self.finished = True

    def let_go(self) -> None:
        self.goes()

    def goes(self) -> None:
        """The connection ends: what waits is answered ``None``, then its end is told."""
        if self.gone:
            return
        self.gone, self.ready = True, False
        waiting, self.asked = self.asked, []
        for _, _, answer in waiting:
            answer(None)
        self.end()

    def writes(self) -> list[Any]:
        """What ``pty.write`` was asked to type and not answered yet, oldest first."""
        kinds = ("text", "keys", "paste")
        return [next(p[k] for k in kinds if k in p) for m, p, _ in self.asked if m == "pty.write"]

    def answer(self, method: str = "pty.write", **reply: Any) -> None:
        """Answers the oldest question of ``method``."""
        at = next(i for i, asked in enumerate(self.asked) if asked[0] == method)
        _, _, answer = self.asked.pop(at)
        answer({"ok": True, "data": {}, **reply})


@pytest.fixture
def control(monkeypatch: pytest.MonkeyPatch) -> RlxdControl:
    Pipe.made = []
    monkeypatch.setattr(rlxd_pipe, "RlxdPipe", Pipe)
    monkeypatch.setattr(
        upgrade_daemons, "find_rlxd", lambda timeout=30.0: upgrade_daemons.Rlxd(("rlxd",), timeout)
    )
    woken: list[set[str]] = []
    made = RlxdControl(
        rlxd_host.RlxdView("rlxd/pty"),
        "rlx-tui:1:mac",
        deliver=lambda call: call(),
        on_output=woken.append,
    )
    made.start_client(PTY)
    made.woken = woken  # type: ignore[attr-defined]
    return made


def _last() -> Pipe:
    return Pipe.made[-1]


def test_it_opens_one_connection_named_for_this_tui_and_streams_the_pty(
    control: RlxdControl,
) -> None:
    [pipe] = Pipe.made
    assert pipe.client == "rlx-tui:1:mac"
    assert [(m, p) for m, p, _ in pipe.asked] == [
        ("pty.subscribe", {"pty_id": PTY, "read_only": False})
    ]
    assert not control.read_only


def test_however_much_is_printed_the_pane_is_woken_once_until_it_looks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    Pipe.made = []
    monkeypatch.setattr(rlxd_pipe, "RlxdPipe", Pipe)
    monkeypatch.setattr(upgrade_daemons, "find_rlxd", lambda *a: upgrade_daemons.Rlxd(("rlxd",)))
    later: list[Callable[[], object]] = []
    woken: list[set[str]] = []
    control = RlxdControl(
        rlxd_host.RlxdView("rlxd/pty"), "me", deliver=later.append, on_output=woken.append
    )
    control.start_client(PTY)
    for _ in range(100):
        _last().event({"type": "pty.output", "data": {"pty_id": PTY, "bytes_b64": "aGk="}})
    assert len(later) == 1
    later.pop()()
    assert woken == [{PTY}]
    _last().event({"type": "pty.snapshot", "data": {"pty_id": PTY}})
    assert len(later) == 1, "the next one wakes it again"


def test_a_long_text_goes_a_part_at_a_time_and_what_is_typed_after_it_waits(
    control: RlxdControl,
) -> None:
    pipe, size = _last(), rlxd_host.WRITE_BYTES
    said: list[tuple[str, bool]] = []
    control.paste(PTY, "a" * size + "b" * size + "c", done=lambda r: said.append(("paste", r.ok)))
    control.send_keys(PTY, "Enter", done=lambda r: said.append(("Enter", r.ok)))
    assert pipe.writes() == ["a" * size]
    pipe.answer()
    assert pipe.writes() == ["b" * size]
    pipe.answer()
    # The last part needs no waiting for: what is behind it follows at once, in order.
    assert pipe.writes() == ["c", ["Enter"]]
    assert said == []
    pipe.answer()
    pipe.answer()
    assert said == [("paste", True), ("Enter", True)]


def test_a_part_that_is_refused_ends_its_text_and_not_what_is_typed_after_it(
    control: RlxdControl,
) -> None:
    pipe, size = _last(), rlxd_host.WRITE_BYTES
    said: list[Reply] = []
    control.send_literal(PTY, "a" * size + "b", done=said.append)
    control.send_literal(PTY, "next", done=said.append)
    pipe.answer(ok=False, error={"code": "pty_busy", "message": "it isn't reading"})
    assert pipe.writes() == ["next"], "a part was typed after one that was refused"
    pipe.answer()
    assert [r.ok for r in said] == [False, True]
    assert "pty_busy" in str(said[0].failure())


def test_input_that_goes_with_its_connection_is_lost_and_whether_it_may_have_run_is_said(
    control: RlxdControl,
) -> None:
    said: list[Reply] = []
    for key in ("a", "b"):
        control.send_literal(PTY, key, done=said.append)
    _last().goes()
    assert said == [Lost(False, ["the connection to rlxd went"], True)] * 2
    assert control.read_only
    control.send_literal(PTY, "c", done=said.append)
    assert isinstance(said[-1], Lost) and not said[-1].ran, "never sent, and it says so"

    control._again_at = 0.0
    control.stalled(1.0)
    again = _last()
    assert len(Pipe.made) == 2 and again.writes() == [], "nothing is sent again"
    assert not control.read_only


def test_a_connection_never_let_in_ran_nothing_and_is_tried_once_a_minute(
    control: RlxdControl,
) -> None:
    said: list[Reply] = []
    pipe = _last()
    pipe.answered = pipe.ready = False
    control.send_literal(PTY, "a", done=said.append)
    pipe.goes()
    assert isinstance(said[0], Lost) and not said[0].ran
    assert 55 < control._again_at - time.monotonic() <= rlxd_pipe.AGAIN_NEVER_SECONDS
    # Another that is still opening takes no input: the last one went, so it may well go too.
    control._again_at = 0.0
    control.stalled(1.0)
    _last().ready = False
    assert control.read_only
    _last().ready = True
    assert not control.read_only


def test_a_silent_connection_is_replaced_and_the_frame_comes_by_process(
    control: RlxdControl, monkeypatch: pytest.MonkeyPatch
) -> None:
    by_process: list[dict[str, Any]] = []

    def frame(self: RlxdControl, params: dict[str, Any], done: Any) -> None:
        by_process.append(params)

    monkeypatch.setattr(RlxdControl, "_frame_by_process", frame)
    came: list[Capture | TmuxError] = []
    control.capture(PTY, scrollback=500, height=24, done=came.append)
    pipe = _last()
    pipe.silent = True
    assert control.stalled(1.0) is False, "the pane goes on as it was"
    assert pipe.gone
    [asked] = by_process
    assert asked["scrollback"] == 500 and asked["limit"] == 24
    assert came == []
    assert 4 < control._again_at - time.monotonic() <= rlxd_pipe.AGAIN_SECONDS


def test_a_long_text_cut_between_its_parts_is_said_to_have_arrived_in_part(
    control: RlxdControl,
) -> None:
    """Told "not sent", its person would paste it again, after the start that is there."""
    size = rlxd_host.WRITE_BYTES
    said: list[Reply] = []
    control.paste(PTY, "a" * size + "b", done=said.append)
    _last().answer()
    _last().answer(ok=False, error={"code": "pty_busy", "message": "it isn't reading"})
    assert isinstance(said[-1], Cut) and "pty_busy" in str(said[-1].failure())

    control.paste(PTY, "a" * size + "b", done=said.append)
    _last().answer()
    _last().goes()
    assert isinstance(said[-1], Cut), "its connection went with the second part"

    control._again_at = 0.0
    control.stalled(1.0)
    control.paste(PTY, "a" * size + "b", done=said.append)
    _last().goes()
    assert isinstance(said[-1], Lost), "nothing of it is known to be in"


@pytest.fixture
def by_process(monkeypatch: pytest.MonkeyPatch) -> list[tuple[dict[str, Any], Any]]:
    """The frames asked by process, and what each answer is told to."""
    asked: list[tuple[dict[str, Any], Any]] = []

    def frame(self: RlxdControl, params: dict[str, Any], done: Any) -> None:
        asked.append((params, done))

    monkeypatch.setattr(RlxdControl, "_frame_by_process", frame)
    return asked


def _opening(control: RlxdControl, seconds: float) -> Pipe:
    """The connection, asked ``seconds`` ago and not let in yet."""
    pipe = _last()
    pipe.answered = pipe.ready = False
    pipe.opened_at = time.monotonic() - seconds
    pipe.silent = True
    return pipe


def test_a_connection_slow_to_open_has_hellos_time_and_its_frame_comes_by_process_meanwhile(
    control: RlxdControl, by_process: list[tuple[dict[str, Any], Any]]
) -> None:
    """Given up after a second, it left the pane read-only for a minute."""
    came: list[Capture | TmuxError] = []
    _opening(control, 0.0)
    control.capture(PTY, done=came.append)
    control.stalled(1.0)
    assert by_process == [], "it has not been slow yet"
    pipe = _opening(control, 1.5)
    control.stalled(1.0)
    assert not pipe.gone and len(by_process) == 1
    control.stalled(1.0)
    assert len(by_process) == 1, "one frame, asked by process once"
    control.capture(PTY, done=came.append)
    assert len(by_process) == 2, "the next waits for nothing either"
    # It is let in after all: it goes on, and the frame it answers late is nobody's.
    pipe.answered = pipe.ready = True
    pipe.silent = False
    pipe.answer("pty.screen", data=_screen(80, 20))
    assert came == [] and not control.read_only
    control.stalled(1.0)
    assert not pipe.gone
    control.capture(PTY, done=came.append)
    pipe.answer("pty.screen", data=_screen(80, 20))
    assert len(came) == 1 and len(by_process) == 2


def test_one_never_let_in_is_given_up_at_hellos_time_and_tried_again_once_rlxd_answers(
    control: RlxdControl, by_process: list[tuple[dict[str, Any], Any]]
) -> None:
    pipe = _opening(control, rlxd_pipe.HELLO_SECONDS)
    control.stalled(1.0)
    assert pipe.gone and control.read_only
    control.stalled(1.0)
    assert len(Pipe.made) == 1, "rlxd is stuck, for all that is known"
    came: list[Capture | TmuxError] = []
    control._frame_came(came.append, rlxd_host.RlxdUnreachable("timed_out: no answer"))
    assert len(Pipe.made) == 1 and len(came) == 1
    control._frame_came(came.append, rlxd_host.frame_of(_screen(80, 20), {"pty_id": PTY}))
    assert len(Pipe.made) == 2 and len(came) == 2, "rlxd is back, and the pane still waits"
    assert not control.read_only


def test_one_silent_once_let_in_is_tried_again_as_soon_as_rlxd_answers(
    control: RlxdControl, by_process: list[tuple[dict[str, Any], Any]]
) -> None:
    _last().silent = True
    control.stalled(1.0)
    assert len(Pipe.made) == 1 and control.read_only
    control._frame_came(lambda _: None, rlxd_host.frame_of(_screen(80, 20), {"pty_id": PTY}))
    assert len(Pipe.made) == 2


def test_an_rlxd_that_has_no_pipe_is_not_tried_at_every_frame(
    control: RlxdControl, by_process: list[tuple[dict[str, Any], Any]]
) -> None:
    """It answers by process and refuses the word: a minute is what that is for."""
    pipe = _opening(control, 0.1)
    pipe.goes()
    for _ in range(3):
        control._frame_came(lambda _: None, rlxd_host.frame_of(_screen(80, 20), {"pty_id": PTY}))
        control.stalled(1.0)
    assert len(Pipe.made) == 1


def test_an_rlxd_without_claims_is_resized_plainly_and_asked_for_one_once(
    control: RlxdControl,
) -> None:
    pipe = _last()
    said: list[Reply] = []
    control.take_size(80, 20, said.append)
    refusal = {"code": "unknown_method", "message": "rlxd has no method pty.claim_size"}
    pipe.answer("pty.claim_size", ok=False, error=refusal)
    size = {"pty_id": PTY, "cols": 80, "rows": 20}
    assert [(m, p) for m, p, _ in pipe.asked][-1] == ("pty.resize", size)
    pipe.answer("pty.resize")
    assert [r.ok for r in said] == [True] and not control.claims
    control.take_size(90, 20, said.append)
    assert "pty.claim_size" not in [m for m, _, _ in pipe.asked]
    pipe.answer("pty.resize", ok=False, error={"code": "pty_exited", "message": "over"})
    assert not said[-1].ok, "any other refusal is the answer"


def test_a_pane_that_leaves_lets_a_long_paste_finish_first(control: RlxdControl) -> None:
    pipe, size = _last(), rlxd_host.WRITE_BYTES
    control.paste(PTY, "a" * size + "b")
    control.close_client()
    assert not control.alive and not pipe.finished
    pipe.answer()
    assert pipe.writes() == ["b"]
    assert pipe.finished


def test_a_question_rlxd_refuses_is_the_failure_it_says(control: RlxdControl) -> None:
    came: list[Capture | TmuxError] = []
    control.capture(PTY, done=came.append)
    refusal = {"code": "unknown_pty", "message": "no pty"}
    _last().answer("pty.screen", ok=False, error=refusal)
    [error] = came
    assert isinstance(error, rlxd_host.RlxdUnreachable) and error.code == rlxd_host.UNKNOWN_PTY


def test_an_old_mouse_report_that_is_no_text_is_dropped_and_the_next_input_goes(
    control: RlxdControl,
) -> None:
    said: list[bool] = []
    control.send_bytes(PTY, b"\x1b[M \x20\x21", done=lambda r: said.append(r.ok))
    control.send_bytes(PTY, b"\x1b[M \xff\x21", done=lambda r: said.append(r.ok))
    control.send_keys(PTY, "x")
    assert _last().writes() == ["\x1b[M \x20\x21", ["x"]]
    assert said == [True]


# --- a pane over it, each answer given by hand ----------------------------------------------


def _screen(cols: int, rows: int, owner: str | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {"pty_id": PTY, "text": "\n" * rows, "cols": cols, "rows": rows}
    data["cursor"] = {"x": 0, "y": 0, "visible": True}
    return data if owner is None else {**data, "size_owner": owner}


def test_a_frame_asked_before_the_claim_is_not_taken_for_one_after_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A key claims the size while a frame is on its way. That frame shows the size and the owner
    the claim replaces: believed, the next key would claim again."""
    Pipe.made = []
    monkeypatch.setattr(rlxd_pipe, "RlxdPipe", Pipe)
    monkeypatch.setattr(upgrade_daemons, "find_rlxd", lambda *a: upgrade_daemons.Rlxd(("rlxd",)))

    async def drive() -> None:
        app = Host(rlxd_host.RlxdView("rlxd/pty"), PTY)
        async with app.run_test(size=(80, 20)) as pilot:
            pane, pipe = app.pane, _last()
            pane.focus()

            def asked(method: str) -> int:
                return sum(1 for m, _, _ in pipe.asked if m == method)

            async def answer(method: str, **reply: Any) -> None:
                await wait_until(pilot, lambda: asked(method) > 0)
                pipe.answer(method, **reply)
                await pilot.pause(0.05)

            await answer("pty.resize")
            await answer("pty.screen", data=_screen(50, 12))  # another's size: a Fit
            pane._request_frame(urgent=True)
            assert asked("pty.screen") == 1, "one is on its way as the key is typed"
            await pilot.press("a")
            assert asked("pty.claim_size") == 1
            await answer("pty.claim_size")
            await answer("pty.screen", data=_screen(50, 12))  # the one from before the claim
            assert pane.facts is not None and pane._claiming, "it was taken for a later one"
            await pilot.press("b", "c")
            assert pane._claims == 1
            link = pane._link
            assert link is not None and link.rlxd is not None
            await answer("pty.screen", data=_screen(80, 20, link.rlxd.name))
            assert not pane._claiming
            await pilot.press("d")
            assert pane._claims == 1 and asked("pty.claim_size") == 0

    run(drive())


def test_a_pane_hidden_as_it_sizes_the_pty_still_says_it_was_resized_later(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The answer to that resize is for a connection the pane let go of: waited for, the corner
    would say nothing of a *Fit* for as long as the pane lives."""
    Pipe.made = []
    monkeypatch.setattr(rlxd_pipe, "RlxdPipe", Pipe)
    monkeypatch.setattr(upgrade_daemons, "find_rlxd", lambda *a: upgrade_daemons.Rlxd(("rlxd",)))
    monkeypatch.setattr(TerminalPane, "MISFIT_SAID", 0.0)

    async def drive() -> None:
        app = Host(rlxd_host.RlxdView("rlxd/pty"), PTY)
        async with app.run_test(size=(80, 20)) as pilot:
            pane = app.pane
            await wait_until(
                pilot, lambda: "pty.resize" in [method for method, _, _ in _last().asked]
            )
            pane.display = False
            await wait_until(pilot, lambda: pane._link is None)
            pane.display = True
            await wait_until(pilot, lambda: len(Pipe.made) == 2 and pane._link is not None)
            assert "pty.resize" not in [method for method, _, _ in _last().asked]

            def said() -> bool:
                if "pty.screen" in [method for method, _, _ in _last().asked]:
                    _last().answer("pty.screen", data=_screen(50, 12))
                return pane._marker is not None and "type to fit it here" in pane._marker.text

            await wait_until(pilot, said, timeout=10.0)

    run(drive())


def test_typing_into_an_rlxd_without_claims_resizes_once_and_not_at_every_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    Pipe.made = []
    monkeypatch.setattr(rlxd_pipe, "RlxdPipe", Pipe)
    monkeypatch.setattr(upgrade_daemons, "find_rlxd", lambda *a: upgrade_daemons.Rlxd(("rlxd",)))
    refusal = {"code": "unknown_method", "message": "rlxd has no method pty.claim_size"}

    async def drive() -> None:
        app = Host(rlxd_host.RlxdView("rlxd/pty"), PTY)
        async with app.run_test(size=(80, 20)) as pilot:
            pane, pipe = app.pane, _last()
            pane.focus()
            size = [50, 12]
            sizes: list[str] = []

            async def serve() -> None:
                """An rlxd from before claims, sized 50 by 12 by another client's *Fit*."""
                for _ in range(8):
                    for method, _, _ in list(pipe.asked):
                        if method == "pty.claim_size":
                            sizes.append(method)
                            pipe.answer(method, ok=False, error=refusal)
                        elif method == "pty.resize":
                            sizes.append(method)
                            size[:] = [80, 20]
                            pipe.answer(method)
                        elif method == "pty.screen":
                            pipe.answer(method, data=_screen(size[0], size[1]))
                        elif method == "pty.write":
                            pipe.answer(method)
                    await pilot.pause(0.03)

            await serve()
            size[:] = [50, 12]
            pane._request_frame(urgent=True)
            await serve()
            sizes.clear()
            for key in "abc":
                await pilot.press(key)
                await serve()
            assert sizes == ["pty.claim_size", "pty.resize"], "asked again at every key"
            assert app.notices == []

    run(drive())


def test_input_waiting_for_tmux_to_answer_never_holds_up_a_pty_the_pane_moved_to(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The manager's pane goes from an agent on tmux to one on rlxd, while keys sent to the first
    are still asked about. What is typed next is the PTY's: held behind those, it was handed to
    a view that types nothing by process, and taken for sent."""
    Pipe.made = []
    monkeypatch.setattr(rlxd_pipe, "RlxdPipe", Pipe)
    monkeypatch.setattr(upgrade_daemons, "find_rlxd", lambda *a: upgrade_daemons.Rlxd(("rlxd",)))
    fake = FakeTmux()
    fake.panes["%1"] = FakePane(["old"])
    tmux = fake.server(tmp_path)
    asked: list[str] = []

    def stamp(server: object, pane_id: str) -> int:
        asked.append(pane_id)
        return 0  # tmux ran none of it

    monkeypatch.setattr(terminal_module, "sent_stamp", stamp)

    async def drive() -> None:
        app = Host(rlxd_host.RlxdView("rlxd/pty"), PTY)
        async with app.run_test(size=(80, 20)) as pilot:
            pane = app.pane
            pane.focus()
            pane._inflight = [terminal_module._Input(5, tmux, "%1", "text", "older")]
            pane._begin_recovery()
            assert pane._held == []
            await pilot.press("n", "e", "w")
            assert _last().writes() == ["n", "e", "w"], "it waits for another pane's input"
            await wait_until(pilot, lambda: pane._held is None)
            assert asked == ["%1"], "tmux was asked about a PTY's input"
            assert len(pane._inflight) == 3, "what rlxd has not answered is still on its way"
            for _ in range(3):
                _last().answer()
            await wait_until(pilot, lambda: pane._inflight == [])
            assert app.notices == []

    run(drive())
    assert fake.sent_text() == ["older"]


def test_a_paste_that_arrived_in_part_tells_its_person_to_look_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    Pipe.made = []
    monkeypatch.setattr(rlxd_pipe, "RlxdPipe", Pipe)
    monkeypatch.setattr(upgrade_daemons, "find_rlxd", lambda *a: upgrade_daemons.Rlxd(("rlxd",)))

    async def drive() -> None:
        app = Host(rlxd_host.RlxdView("rlxd/pty"), PTY)
        async with app.run_test(size=(80, 20)) as pilot:
            app.pane.label = "coder-1"
            app.pane.paste_text("a" * rlxd_host.WRITE_BYTES + "b")
            _last().answer()
            _last().goes()
            await wait_until(pilot, lambda: bool(app.notices))
            [said] = app.notices
            assert "only the start of a long text reached coder-1" in said, said
            assert "not sent" not in said

    run(drive())


# --- copies -------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def clipboard_on(monkeypatch: pytest.MonkeyPatch) -> Callable[[bool], None]:
    """``[fleet] pane_clipboard``, on unless a test says otherwise."""

    def now(on: bool) -> None:
        monkeypatch.setattr(rlxd_host, "pane_clipboard_on", lambda: on)

    now(True)
    return now


def test_the_copies_are_read_while_another_comes(control: RlxdControl) -> None:
    """The UI's thread looks as the connection's adds: a deque walked meanwhile raises."""
    view, stop = control.server, threading.Event()

    def copies() -> None:
        while not stop.is_set():
            view.copied("again")

    adds = threading.Thread(target=copies, daemon=True)
    adds.start()
    try:
        until = time.monotonic() + 0.5
        while time.monotonic() < until:
            names = view.list_buffers()
            assert len(names) <= rlxd_host.COPIES
            view.show_buffer("gone")
    finally:
        stop.set()
        adds.join()


def test_only_a_copy_made_since_the_press_is_told_as_not_taken(
    monkeypatch: pytest.MonkeyPatch, clipboard_on: Callable[[bool], None]
) -> None:
    """A copy an agent printed by itself is no answer to the click that comes after it."""
    Pipe.made = []
    monkeypatch.setattr(rlxd_pipe, "RlxdPipe", Pipe)
    monkeypatch.setattr(upgrade_daemons, "find_rlxd", lambda *a: upgrade_daemons.Rlxd(("rlxd",)))
    clipboard_on(False)

    async def drive() -> None:
        view = rlxd_host.RlxdView("rlxd/pty")
        app = Host(view, PTY)
        async with app.run_test(size=(80, 20)):
            view.copied("by itself")
            at_the_press = frozenset(view.list_buffers())
            assert not app.pane._copy_not_taken(view, at_the_press) and app.notices == []
            view.copied("after a drag")
            assert app.pane._copy_not_taken(view, at_the_press) and len(app.notices) == 1

    run(drive())


def test_with_pane_clipboard_off_a_copy_is_noted_and_its_text_is_kept_nowhere(
    control: RlxdControl, clipboard_on: Callable[[bool], None]
) -> None:
    """The setting's own words: off, a program a pane runs can't write the clipboard. A change
    needs no restart: it counts a second on."""
    view = control.server
    clipboard_on(False)
    _prints(_copy("a secret"))
    [(name, text)] = view.copies
    assert name.startswith(rlxd_host.NOT_TAKEN) and text == ""
    clipboard_on(True)
    view._asked_at -= rlxd_host.CLIPBOARD_SECONDS
    _prints(_copy("wanted"))
    assert view.show_buffer(view.list_buffers()[0]) == "wanted"


def test_a_program_that_only_copies_has_the_setting_read_once_a_second(
    control: RlxdControl, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each read parses ``config.toml`` on the thread that reads the stream."""
    read: list[bool] = []

    def asked() -> bool:
        read.append(True)
        return True

    monkeypatch.setattr(rlxd_host, "pane_clipboard_on", asked)
    for n in range(300):
        _prints(_copy(f"copy {n}"))
    assert 1 <= len(read) <= 2 and len(control.server.copies) == rlxd_host.COPIES


def _prints(*chunks: bytes) -> None:
    for chunk in chunks:
        data = {"pty_id": PTY, "bytes_b64": base64.b64encode(chunk).decode()}
        _last().event({"type": "pty.output", "data": data})


def _copy(text: str, end: bytes = b"\x07") -> bytes:
    return b"\x1b]52;c;" + base64.b64encode(text.encode()) + end


def test_a_programs_copy_is_kept_wherever_its_bytes_are_cut(control: RlxdControl) -> None:
    whole = b"before" + _copy("one 日") + b"between" + _copy("two", b"\x1b\\") + b"after"
    for cut in range(1, len(whole)):
        control.server.copies.clear()
        _prints(whole[:cut], whole[cut:])
        assert [text for _, text in control.server.copies] == ["one 日", "two"], cut
    control.server.copies.clear()
    _prints(*(bytes([b]) for b in whole))
    assert [text for _, text in control.server.copies] == ["one 日", "two"]


def test_the_newest_copy_comes_first_and_the_same_words_again_are_a_new_one(
    control: RlxdControl,
) -> None:
    view = control.server
    _prints(_copy("same"), _copy("same"))
    newest, before = view.list_buffers()
    assert newest != before
    assert view.show_buffer(newest) == view.show_buffer(before) == "same"
    assert view.show_buffer("gone") is None
    for n in range(20):
        _prints(_copy(str(n)))
    assert len(view.list_buffers()) == rlxd_host.COPIES


def test_what_is_no_copy_is_none_and_one_that_never_ends_is_let_go(
    control: RlxdControl, monkeypatch: pytest.MonkeyPatch
) -> None:
    _prints(b"\x1b]52;c;?\x07", b"\x1b]52;c;\x07", b"\x1b]52;c;!!!\x07", b"\x1b]0;title\x07")
    assert control.server.list_buffers() == []
    monkeypatch.setattr(rlxd_control, "COPY_BYTES", 1000)
    _prints(b"\x1b]52;c;" + b"A" * 900, b"A" * 900)
    assert control._copying is None, "an endless one is kept in memory"
    _prints(_copy("the next"))
    assert [text for _, text in control.server.copies] == ["the next"]


def test_a_tuis_name_says_where_its_terminal_is() -> None:
    assert tui_name("ssh", 42) == "rlx-tui:42:ssh"
    assert tui_name("", 42) == "rlx-tui:42:local"
    assert other_tui("rlx-tui:42:ssh") == "ssh"
    for name in ("rlxd-attach", "rlx.app", "rlx-tui", "a:b:c", ""):
        assert other_tui(name) is None
