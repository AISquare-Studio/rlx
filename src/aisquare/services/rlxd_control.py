"""One PTY of rlxd's on screen in the TUI (#89, handoff 1.9): what
:class:`~aisquare.core.tmux_control.ControlClient` is to a tmux pane, with the calls
``cli.ui.terminal.TerminalPane`` makes of one.

The pane has an ``rlxd pipe`` of its own (``services.rlxd_pipe``), open exactly while it is on
screen, and everything goes on it:

- **The stream** (``pty.subscribe``): a ``pty.output``, a ``pty.snapshot`` or a ``pty.exited`` is
  only the signal that there is something new to show, as tmux's ``%output`` is. The TUI has no
  terminal emulator.
- **The frames** (``pty.screen``), with the modes the program set and its trailing spaces, asked
  when the pane says so. The text is ``capture-pane -e -p -N``'s byte for byte.
- **The input** (``pty.write``). rlxd runs what one connection sends in order, so a frame asked
  after a key shows what the key did.
- **The size** (``pty.resize {unless_owned}``, ``pty.claim_size``). A claim lasts as long as its
  connection, so a pane that leaves the screen, or a TUI that is killed, owns nothing.

**Nothing here blocks the UI's thread**, however stuck rlxd is: questions are queued, and what
must run as a process runs on a thread of its own.

**Without a connection** — an rlxd from before ``rlxd pipe``, one that let it go or is silent for
:data:`SILENT_SECONDS` — the pane is :attr:`RlxdControl.read_only`: its frames come by process
(:meth:`RlxdControl._frame_by_process`), and it types nothing, which the pane says. Another
connection is tried after ``rlxd_pipe.AGAIN_SECONDS``, or ``AGAIN_NEVER_SECONDS`` when none was
ever let in; and at once when the last was given up for its silence and a frame by process
shows that rlxd answers again. A new one has ``rlxd_pipe.HELLO_SECONDS`` to be let in: the
frames come by process once it has taken :data:`SILENT_SECONDS`, and what is typed waits for it.

**Input is never sent twice.** When the connection goes with input unanswered, rlxd can't be
asked what it ran, as tmux can (``tmux_control.sent_stamp``). It is answered :class:`Lost`, and
the pane tells its person to look: a second Enter submits twice, where a key missing is seen.
A long text cut off between its parts is :class:`Cut`: its start arrived, and only that is sure.

**The program's copies.** Outside tmux a program copies with OSC 52, which a terminal acts on.
The text is kept on the pane's server (``rlxd_host.RlxdView.copies``), where the pane looks for
a copy after a mouse release it forwarded, as it looks in tmux's paste buffers. A program that
copies with no such gesture changes no clipboard, and none does while ``[fleet] pane_clipboard``
is off, its default (``RlxdView.copied``): the text is not kept, only that there was one.

Every method is the UI thread's, and so is every callback: they come through ``deliver``.
"""

from __future__ import annotations

import base64
import binascii
import os
import threading
import time
from collections import deque
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any

from aisquare.core.tmux import Capture, TmuxError, TmuxUnavailable, check_key_names
from aisquare.core.tmux_control import Deliver, Done, Reply
from aisquare.services import rlxd_host, rlxd_pipe, upgrade_daemons

SILENT_SECONDS = 1.0
"""How long a question may wait before the connection is given up."""
PROCESS_SECONDS = 2.0
"""How long a frame asked by process may take: short, as the next try is half a second on."""
COPY_BYTES = 4 * 1024 * 1024
"""The longest OSC 52 copy that is followed, in the base64 it comes in."""

TUI = "rlx-tui"
"""What a TUI's connections are named after: ``rlx-tui:<pid>:<where>``, ``where`` its terminal
(``ssh``, ``mac`` or ``local``), as ``pty.list``'s ``size_owner`` says it."""

UNKNOWN_METHOD = "unknown_method"
"""rlxd's refusal of a method it does not have: it is older than the method."""

_OSC52 = b"\x1b]52;"


@dataclass(frozen=True)
class Lost(Reply):
    """Input whose fate nobody can say, or that was never sent."""

    ran: bool = True
    """Whether rlxd may have run it."""


@dataclass(frozen=True)
class Cut(Reply):
    """A text longer than one write that stopped between its parts: its start reached the
    program, the rest did not, or nobody can say."""


def _lost(*, ran: bool) -> Lost:
    return Lost(False, ["the connection to rlxd went"], ran)


@dataclass
class _Typing:
    """One input: ``pty.write``'s ``text``, ``keys`` or ``paste``, in the parts still to send."""

    kind: str
    parts: deque[Any]
    done: Done | None
    began: bool = False
    """A part of it is in."""


@dataclass
class _Frame:
    """One frame the pane asked for, answered once: by the connection, or by a process."""

    params: dict[str, Any]
    done: Callable[[Capture | TmuxError], None]
    answered: bool = False


def tui_name(where: str, pid: int | None = None) -> str:
    """The name this TUI's connections give: :data:`TUI`."""
    return f"{TUI}:{os.getpid() if pid is None else pid}:{where or 'local'}"


def other_tui(owner: str) -> str | None:
    """``where`` of the TUI that ``owner`` names, or ``None`` when it names no TUI."""
    parts = owner.split(":")
    return parts[2] if len(parts) == 3 and parts[0] == TUI else None


class RlxdControl:
    """The client one pane shows one PTY through, for as long as it is on screen."""

    alive = True
    """Until the pane lets go of it: a connection that ends is this client's to replace, and
    never sends the pane back to polling."""

    def __init__(
        self,
        server: rlxd_host.RlxdView,
        name: str,
        *,
        deliver: Deliver,
        on_output: Callable[[set[str]], None],
    ) -> None:
        self.server = server
        self.name = name
        """Who this connection is, as ``size_owner`` says it."""
        self._deliver = deliver
        self._on_output = on_output
        self._pty_id = ""
        self._pipe: rlxd_pipe.RlxdPipe | None = None
        self._again_at = 0.0
        self._failed = False
        """The last connection went, and no other has been let in since."""
        self._hung = False
        """The last connection was given up for its silence, so rlxd is thought stuck until a
        frame by process says otherwise."""
        self._early: _Frame | None = None
        """The frame asked of a connection that is not let in yet."""
        self.claims = True
        """rlxd knows ``pty.claim_size``, as far as this connection has learnt."""
        self._waking = False
        self._inputs: deque[_Typing] = deque()
        """What is typed and not sent yet: the long text that is going in parts, and what waits
        behind it."""
        self._parting = False
        """A part of it is out, and the next waits for its answer."""
        self._copying: bytearray | None = None

    # --- life --------------------------------------------------------------------------

    def start_client(self, pane_id: str) -> None:
        """Shows ``pane_id``, whose connection opens now."""
        self._pty_id = pane_id
        self._connect()

    @property
    def read_only(self) -> bool:
        """Whether nothing can be typed: no connection, and the last one tried went. A first one
        still opening takes input, which rlxd runs once it is in."""
        pipe = self._pipe
        return pipe is None or (self._failed and not pipe.ready)

    def close_client(self, *, keep: Collection[str] = ()) -> None:
        """The pane leaves the screen: the connection ends once what was typed is in."""
        self.alive = False
        if not self._inputs:
            self._let_pipe_finish()

    def _let_pipe_finish(self) -> None:
        pipe, self._pipe = self._pipe, None
        if pipe is not None:
            pipe.finish()

    def kill_client(self) -> None:
        """As :meth:`close_client`, at once."""
        self.alive = False
        pipe, self._pipe = self._pipe, None
        if pipe is not None:
            pipe.let_go()

    def watch_pane(self, pane_id: str) -> None:
        """Nothing: it watches the PTY it was started on."""

    def unwatch_pane(self, pane_id: str) -> None:
        """Nothing, as :meth:`watch_pane`: a pane that leaves the screen lets go of it."""

    def stalled(self, limit: float) -> bool:
        """``False``: a silent connection is replaced here, and the pane goes on. Asked at each
        of the pane's ticks, which is when it is looked at, and another is tried."""
        pipe = self._pipe
        if pipe is None:
            self._connect()
        elif pipe.answered:
            if pipe.silent_for(SILENT_SECONDS):
                self._give_up(pipe)
        elif self._opening_for(pipe) >= rlxd_pipe.HELLO_SECONDS:
            self._give_up(pipe)
        elif self._slow(pipe):
            early, self._early = self._early, None
            if early is not None and not early.answered:
                early.answered = True  # the connection's own answer comes too late for it
                self._frame_by_process(early.params, early.done)
        return False

    @staticmethod
    def _opening_for(pipe: rlxd_pipe.RlxdPipe) -> float:
        return time.monotonic() - pipe.opened_at

    def _slow(self, pipe: rlxd_pipe.RlxdPipe) -> bool:
        """It is not let in yet, after as long as an answer may take."""
        return not pipe.answered and self._opening_for(pipe) >= SILENT_SECONDS

    def _give_up(self, pipe: rlxd_pipe.RlxdPipe) -> None:
        self._lost(pipe)
        self._hung = True
        pipe.let_go()

    def _connect(self) -> None:
        if not self.alive or self._pipe is not None or time.monotonic() < self._again_at:
            return
        rlxd = upgrade_daemons.find_rlxd()
        try:
            if rlxd is None:
                raise OSError("rlxd is not installed beside rlx")
            # Its end names the pipe, which there is none of before it is made.
            made: list[rlxd_pipe.RlxdPipe] = []
            pipe = rlxd_pipe.RlxdPipe(
                rlxd.command,
                client=self.name,
                on_event=self._heard_event,
                on_end=lambda: self._deliver(lambda: self._lost(made[0])),
            )
            made.append(pipe)
        except OSError:
            self._rest(rlxd_pipe.AGAIN_NEVER_SECONDS)
            return
        self._pipe = pipe
        self._copying = None
        self._hung = False
        self.claims = True
        # Its reply ends the stream: the PTY has gone, or this connection, and a frame says so.
        pipe.ask_on_pipe(
            "pty.subscribe",
            {"pty_id": self._pty_id, "read_only": False},
            partial(self._deliver_reply, lambda _: self._wake_pane()),
            stream=True,
        )

    def _rest(self, seconds: float) -> None:
        self._failed = True
        self._again_at = time.monotonic() + seconds

    def _lost(self, pipe: rlxd_pipe.RlxdPipe) -> None:
        """``pipe`` went, or is given up."""
        if pipe is not self._pipe:
            return
        self._pipe = None
        self._rest(rlxd_pipe.AGAIN_SECONDS if pipe.answered else rlxd_pipe.AGAIN_NEVER_SECONDS)
        self._wake_pane()

    # --- the stream --------------------------------------------------------------------

    def _heard_event(self, event: dict[str, Any]) -> None:
        """One event, on the pipe's thread: the pane is woken, once however many come first."""
        if event.get("type") == "pty.output":
            data = event.get("data")
            if isinstance(data, dict):
                self._follow_copy(str(data.get("bytes_b64") or ""))
        if not self._waking:
            self._waking = True
            self._deliver(self._wake_pane)

    def _wake_pane(self) -> None:
        self._waking = False
        if self.alive:
            self._on_output({self._pty_id})

    def _follow_copy(self, bytes_b64: str) -> None:
        """Keeps the text of each OSC 52 the program prints: ``ESC ] 52 ; c ; <base64>``, to a
        BEL or a string terminator, over as many events as it takes."""
        try:
            printed = base64.b64decode(bytes_b64)
        except (binascii.Error, ValueError):
            return
        held = self._copying
        if held is None and b"\x1b" not in printed:
            return  # nearly all of it, unread
        data = bytes(held or b"") + printed
        while True:
            start = data.find(_OSC52)
            if start < 0:
                # The sequence's own first bytes can end one event.
                tail = next(
                    (n for n in range(len(_OSC52) - 1, 0, -1) if data.endswith(_OSC52[:n])), 0
                )
                self._copying = bytearray(data[-tail:]) if tail else None
                return
            ends = [
                at for at in (data.find(b"\x07", start), data.find(b"\x1b\\", start)) if at >= 0
            ]
            if not ends:
                whole = data[start:]
                self._copying = bytearray(whole) if len(whole) <= COPY_BYTES else None
                return
            _, _, payload = data[start + len(_OSC52) : min(ends)].partition(b";")
            data = data[min(ends) :]
            try:
                text = base64.b64decode(payload, validate=True).decode("utf-8")
            except (binascii.Error, ValueError):
                continue  # a question (``?``), or no text
            if text:
                self.server.copied(text)

    # --- frames ------------------------------------------------------------------------

    def capture(
        self,
        pane_id: str,
        *,
        scrollback: int = 0,
        height: int | None = None,
        flags: bool = False,
        done: Callable[[Capture | TmuxError], None],
    ) -> None:
        """The frame ``scrollback`` lines up in history, or why there is none. ``flags`` is
        tmux's: rlxd does not say which rows wrap."""
        params: dict[str, Any] = {
            "pty_id": pane_id,
            "keep_trailing_spaces": True,
            "include_modes": True,
        }
        if scrollback > 0:
            params["scrollback"] = scrollback
            if height:
                params["limit"] = height  # one screen of it, however far back
        frame, pipe = _Frame(params, done), self._pipe
        if (
            pipe is None
            or self._slow(pipe)
            or not pipe.ask_on_pipe(
                "pty.screen",
                params,
                partial(self._deliver_reply, partial(self._frame_answered, frame)),
            )
        ):
            self._frame_by_process(params, done)
        elif not pipe.answered:
            self._early = frame

    def _frame_answered(self, frame: _Frame, reply: Mapping[str, Any] | None) -> None:
        if frame.answered or not self.alive:
            return
        frame.answered = True
        if reply is None:
            self._frame_by_process(frame.params, frame.done)
            return
        frame.done(_frame_of(reply, frame.params))

    def _frame_by_process(
        self, params: dict[str, Any], done: Callable[[Capture | TmuxError], None]
    ) -> None:
        """The frame through ``rlxd call``, off the UI's thread and within
        :data:`PROCESS_SECONDS`: a stuck rlxd costs a thread that waits."""

        def ask() -> None:
            result: Capture | TmuxError
            rlxd = upgrade_daemons.find_rlxd(PROCESS_SECONDS)
            if rlxd is None:
                result = rlxd_host.RlxdMissing()
            else:
                try:
                    data = rlxd.call_unseen("pty.screen", params)
                    result = _frame_of({"ok": True, "data": data}, params)
                except upgrade_daemons.RlxdError as exc:
                    error = {"code": exc.code, "message": str(exc)}
                    result = _frame_of({"ok": False, "error": error}, params)
            self._deliver(partial(self._frame_came, done, result))

        # A local, whose ``start`` the call-graph guards read as a thread's
        # (tests/test_config_writes_stay_in_the_cli.py).
        worker = threading.Thread(target=ask, name="rlxd-frame", daemon=True)
        worker.start()

    def _frame_came(
        self, done: Callable[[Capture | TmuxError], None], result: Capture | TmuxError
    ) -> None:
        if not self.alive:
            return
        if self._hung and isinstance(result, Capture):
            self._again_at = 0.0  # rlxd answers again
            self._connect()
        done(result)

    # --- input -------------------------------------------------------------------------

    def send_keys(
        self, pane_id: str, *keys: str, done: Done | None = None, stamp: int | None = None
    ) -> None:
        """tmux's key names, which are rlxd's, the same ones refused. ``stamp`` is tmux's."""
        if keys:
            check_key_names(keys)
            self._type("keys", [list(keys)], done)

    def send_literal(
        self, pane_id: str, text: str, *, done: Done | None = None, stamp: int | None = None
    ) -> None:
        if text:
            self._type("text", rlxd_host.text_parts(text), done)

    def send_bytes(
        self, pane_id: str, data: bytes, *, done: Done | None = None, stamp: int | None = None
    ) -> None:
        """What text can carry: a mouse report in the old encoding (X10) past column 95 can't
        be, as rlxd types UTF-8, and is dropped. Claude Code and Codex ask for the new one."""
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            if done is not None:
                self._deliver(partial(done, Reply(True, [])))
            return
        self.send_literal(pane_id, text, done=done)

    def paste(
        self, pane_id: str, text: str, *, done: Done | None = None, stamp: int | None = None
    ) -> bool:
        """One paste, bracketed when the program asked for it: always one this can carry."""
        if text:
            self._type("paste", rlxd_host.text_parts(text), done)
        return True

    def _type(self, kind: str, parts: Sequence[Any], done: Done | None) -> None:
        self._inputs.append(_Typing(kind, deque(parts), done))
        self._send_inputs()

    def _send_inputs(self) -> None:
        """Sends what is typed, in order, as it is typed. A text longer than rlxd takes in one
        write goes a part at a time, each once the one before it is in: none may follow one that
        was refused, and what is typed meanwhile waits behind it."""
        while self._inputs and not self._parting:
            one = self._inputs[0]
            params = {"pty_id": self._pty_id, one.kind: one.parts.popleft()}
            self._parting = bool(one.parts)
            if not self._parting:
                self._inputs.popleft()
            pipe = self._pipe
            if pipe is None or not pipe.ask_on_pipe(
                "pty.write",
                params,
                partial(self._deliver_reply, partial(self._typed, one, self._parting, pipe)),
            ):
                self._answer_input(one, _lost(ran=False), more=self._parting)

    def _typed(
        self,
        one: _Typing,
        more: bool,
        pipe: rlxd_pipe.RlxdPipe,
        reply: Mapping[str, Any] | None,
    ) -> None:
        if reply is None:
            self._answer_input(one, _lost(ran=pipe.answered), more=more)  # never let in, none ran
        elif more and reply.get("ok"):
            one.began = True
            self._parting = False
        else:
            self._answer_input(one, _reply_of(reply), more=more)
        self._send_inputs()
        if not self.alive and not self._inputs:
            self._let_pipe_finish()

    def _answer_input(self, one: _Typing, said: Reply, *, more: bool) -> None:
        """``one`` is over: the rest of it, when there is ``more``, goes nowhere."""
        if more:
            self._parting = False
            self._inputs.popleft()
        if one.began and not said.ok:
            said = Cut(False, said.lines)
        if one.done is not None:
            self._deliver(partial(one.done, said))

    def _deliver_reply(
        self, answered: Callable[[Mapping[str, Any] | None], None], reply: Mapping[str, Any] | None
    ) -> None:
        self._deliver(partial(answered, reply))

    # --- the size ----------------------------------------------------------------------

    def resize_unless_owned(self, width: int, height: int, done: Done) -> None:
        """Sizes the PTY unless another connection owns its size: refused ``size_owned`` then."""
        self._size("pty.resize", width, height, done, unless_owned=True)

    def take_size(self, width: int, height: int, done: Done) -> None:
        """Sizes the PTY, and owns its size from now on. An rlxd that has no claims
        (``unknown_method``) is sent a plain resize, then and from then on."""
        if not self.claims:
            self._size("pty.resize", width, height, done)
            return

        def claimed(reply: Reply) -> None:
            if not reply.ok and str(reply.failure()).startswith(f"{UNKNOWN_METHOD}:"):
                self.claims = False
                self.take_size(width, height, done)
            else:
                done(reply)

        self._size("pty.claim_size", width, height, claimed)

    def _size(self, method: str, width: int, height: int, done: Done, **more: bool) -> None:
        params = {"pty_id": self._pty_id, "cols": min(width, 1000), "rows": min(height, 1000)}

        def answered(reply: Mapping[str, Any] | None) -> None:
            done(_lost(ran=False) if reply is None else _reply_of(reply))

        if self._pipe is None or not self._pipe.ask_on_pipe(
            method, {**params, **more}, partial(self._deliver_reply, answered)
        ):
            self._deliver(partial(answered, None))


def _reply_of(reply: Mapping[str, Any] | None) -> Reply:
    """rlxd's reply as tmux's: refused, its code and then its words."""
    if reply is not None and reply.get("ok"):
        return Reply(True, [])
    error = (reply or {}).get("error") or {}
    return Reply(False, [f"{error.get('code') or 'error'}: {error.get('message') or ''}"])


def _frame_of(reply: Mapping[str, Any], params: Mapping[str, Any]) -> Capture | TmuxError:
    """``pty.screen``'s reply as the frame it is, or the failure."""
    if reply.get("ok"):
        data = reply.get("data")
        return rlxd_host.frame_of(data if isinstance(data, dict) else {}, params)
    error = reply.get("error") or {}
    code = str(error.get("code") or "error")
    text = f"{code}: {error.get('message') or code}"
    if code == rlxd_host.NOT_INSTALLED:
        return TmuxUnavailable(text)
    return rlxd_host.RlxdUnreachable(text)
