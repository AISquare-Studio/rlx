"""rlxd's PTYs as the fleet's other host (#88, handoff 1.8): an agent on rlxd is acted on the
way an agent on tmux is, through the one placed handle (``services.fleet.PlacedPane``).

:class:`RlxdHost` is the server ``services.fleet.server_for`` answers for
``services.fleet.RLXD_SOCKET``: it answers the questions and takes the acts a fleet row's
pane is put to on tmux (``core.tmux.TmuxServer``'s), for the PTYs of this home's rlxd, a PTY's
id (``pty.spawn``'s, 32 hex) standing where a tmux pane id stands:

- its facts (``pty.screen``, ``pty.list``): its size, cursor, screens, whether it ended and
  how, the program in it (its process's name, as tmux's ``pane_current_command``: the launcher
  until it execs the agent), and when it last printed (``last_output_at``, as tmux's
  ``window_activity``);
- its screen, with its escapes (``capture``: ``pty.screen``'s text is byte for byte
  ``capture-pane -e -p``'s) and without (``screen_text``);
- keys (``send_keys``: tmux's key names), text typed as it is (``send_literal``) and a
  paste (``paste``, bracketed when the program asked for it), each one ``pty.write``;
- its kill (``kill_window``: ``pty.kill``, its process group and then the PTY);
- the listing's one answer for the whole host (``every_window``: one ``pty.list``), and a new
  agent's PTY (``spawn_window``: ``pty.spawn``, with its label, folder and environment).

What tmux has and rlxd has not answers as tmux's own "nothing there": no sessions (an agent on
rlxd has no ``tmux_session``), no window names to change, no server start to compare (a PTY id
is never given again, where every tmux server numbers its panes from ``%0``). Any other tmux
command — everything this class does not override — reaches the runner, which refuses it with
:class:`RlxdUnreachable`, a ``TmuxError``: the fail-open path every caller has for a tmux that
cannot answer holds, and no tmux runs for an agent on rlxd.

rlxd is asked through its own command line (``upgrade_daemons.Rlxd``: ``rlxd call <method> -``,
one process a call, its params on stdin), told this rlx's home (``core.spawn.rlxd_env``, #74),
or in the TUI, for what only reads, on one connection it keeps (``services.rlxd_pipe``, #89).
Whether it runs has three answers, as tmux's has: it answers; it says none runs for this home
(``not_running``), and then none of its PTYs does either; or it could not be asked, which is
no evidence that it is gone (:func:`rlxd_up`).

:func:`ensure_running` starts it when a spawn, a restart or a resume needs it: ``rlxd serve
--detach``, which disclaims its starter's responsibility on macOS (#869), so a force-quit of the
caller (rlx.app, a terminal) cannot take it down. A host that cannot be used is
:class:`HostUnavailable`, which the fleet says as ``host_unavailable``, naming the fix; it never
falls back to tmux. :func:`wind_down` stops it again once the fleet has left it and it holds
nothing: rlxd decides that itself, in one step (``stop_if_idle``), so an agent that starts
meanwhile is never ended by it.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from aisquare.core import paths, process_table
from aisquare.core.tmux import (
    DEFAULT_WINDOW_HEIGHT,
    DEFAULT_WINDOW_WIDTH,
    Capture,
    Completed,
    PaneFacts,
    PanePids,
    SocketAnswer,
    TmuxError,
    TmuxPartlyTyped,
    TmuxServer,
    TmuxTimedOut,
    TmuxUnavailable,
    WindowInfo,
    check_key_names,
    framed,
    pane_clipboard_on,
)

_log = logging.getLogger(__name__)

SESSION = "rlxd"
"""What the listing files every PTY under: rlxd has no sessions, and an agent on it no
``tmux_session``."""

# rlxd's own words for a refusal, which :attr:`RlxdUnreachable.code` carries.
UNKNOWN_PTY = "unknown_pty"
"""rlxd holds no such PTY: gone, as tmux's "can't find pane"."""
NOT_RUNNING = "not_running"
"""No rlxd runs for this home: said by its command line, which looked."""
ALREADY_RUNNING = "already_running"
STOPPING = "stopping"
"""A ``pty.spawn`` an rlxd that is stopping refused: nothing of it started."""
NOT_IDLE = "not_idle"
"""``stop_if_idle``: rlxd holds something, named in the message, and goes on."""
UNKNOWN_METHOD = "unknown_method"
NOT_INSTALLED = "not_installed"
"""This module's own: no rlxd beside rlx to ask with."""

SERVE_SECONDS = 60.0
"""How long ``rlxd serve --detach`` may take: rlxd gives its start 15 s and its brain 35 s
more, and answers only then (``rlxd/crates/rlxd/src/serve.rs``)."""
START_SECONDS = 60.0
"""How long :func:`ensure_running` goes on while an rlxd that is stopping holds the home's lock
(up to about 30 s), or one that is starting has yet to answer."""
COPIES = 5
"""How many of a program's copies a view keeps (:class:`RlxdView`)."""
CLIPBOARD_SECONDS = 1.0
"""How long what ``[fleet] pane_clipboard`` says is taken to stand (:meth:`RlxdView.copied`)."""
NOT_TAKEN = "not-taken"
"""What a kept copy is named after when ``[fleet] pane_clipboard`` is off: it has no text."""
WRITE_BYTES = 120 * 1024
"""The most text one ``pty.write`` is given, under rlxd's 128 KiB."""

_ESCAPE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
"""A CSI escape (an SGR among them), an OSC, or a two-byte escape: what ``screen_text`` takes
out of ``pty.screen``'s text, as ``capture-pane`` without ``-e`` leaves them out."""


_CODE = re.compile(r"([a-z][a-z_]*): ")


class RlxdUnreachable(TmuxError):
    """rlxd could not be asked, or refused: not running, or a call that failed. ``code`` is
    rlxd's word for it (``unknown_pty``), read off the message, which starts with it, and
    ``said`` the rest. A ``TmuxError``, so the fleet's fail-open paths, written for a tmux that
    cannot answer, hold for rlxd."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        found = _CODE.match(message)
        self.code = found.group(1) if found is not None else ""
        self.said = message[found.end() :] if found is not None else message


class RlxdMissing(RlxdUnreachable, TmuxUnavailable):
    """No rlxd is installed beside rlx: there is nothing to ask with, as with no tmux."""

    def __init__(self) -> None:
        super().__init__(f"{NOT_INSTALLED}: rlxd is not installed beside rlx")


class RlxdTimedOut(RlxdUnreachable, TmuxTimedOut):
    """rlxd did not answer in time, or the connection went after the request was sent: what it
    was asked may still happen, so a message may still arrive (:class:`TmuxTimedOut`)."""


class HostUnavailable(Exception):
    """A host the fleet must use and cannot (#88): ``host`` (``tmux`` or ``rlxd``), the
    ``cause`` as it was met, and the ``hint``, one sentence naming the fix."""

    def __init__(self, host: str, cause: str, hint: str) -> None:
        super().__init__(f"the fleet's host {host} cannot be used: {cause}. {hint}")
        self.host = host
        self.cause = cause
        self.hint = hint


Call = Callable[[str, dict[str, Any]], dict[str, Any]]
"""``rlxd call <method> <params>``'s data, or :class:`RlxdUnreachable`."""


def _call_rlxd(method: str, params: dict[str, Any]) -> dict[str, Any]:
    """The one way this module asks rlxd: on the TUI's kept connection, where there is one that
    answers (``services.rlxd_pipe``: reads alone), else the rlxd installed beside rlx, told this
    home, with ``params`` on its stdin (``Rlxd.call_unseen``)."""
    from aisquare.services import rlxd_pipe, upgrade_daemons

    kept = rlxd_pipe.kept_connection()
    try:
        if kept is not None and (reply := kept.ask(method, params)) is not None:
            return upgrade_daemons.data_of(reply)
        rlxd = upgrade_daemons.find_rlxd()
        if rlxd is None:
            raise RlxdMissing
        data = rlxd.call_unseen(method, params)
        if kept is not None:
            kept.heard_by_process(method, data, rlxd.command)
        return data
    except upgrade_daemons.RlxdError as exc:
        late = isinstance(exc.__cause__, subprocess.TimeoutExpired) or exc.code == "disconnected"
        raise (RlxdTimedOut if late else RlxdUnreachable)(f"{exc.code}: {exc}") from exc


def installed() -> bool:
    """Whether rlxd is installed beside rlx (``upgrade_daemons.installed_rlxd``)."""
    from aisquare.services import upgrade_daemons

    return upgrade_daemons.installed_rlxd() is not None


def status_or_none(call: Call | None = None) -> dict[str, Any] | None:
    """This home's rlxd's ``status``; ``None`` when none answers."""
    try:
        return (call or _call_rlxd)("status", {})
    except RlxdUnreachable:
        return None


def rlxd_up(call: Call | None = None) -> bool:
    """Whether this home's rlxd runs: ``True``, it answers; ``False``, its command line looked
    and none runs (``not_running``). Anything else is no evidence either way, a timeout or a
    wedged rlxd whose agents run on, and raises :class:`RlxdUnreachable`."""
    try:
        (call or _call_rlxd)("status", {})
    except RlxdUnreachable as exc:
        if exc.code == NOT_RUNNING:
            return False
        raise
    return True


def rlxd_running(call: Call | None = None) -> bool:
    """Whether this home's rlxd answers; ``False`` also when it could not be asked."""
    try:
        return rlxd_up(call)
    except RlxdUnreachable:
        return False


def _pause(seconds: float) -> None:
    time.sleep(seconds)


def ensure_running(*, hint: str, call: Call | None = None) -> bool:
    """This home's rlxd, answering, started when none runs (:func:`_serve_detached`); whether
    this started it. One that is stopping is waited out and started again; one that is still
    starting is waited for, :data:`START_SECONDS` in all. :class:`HostUnavailable`, with
    ``hint``, when rlxd is not installed, does not start or does not answer."""
    deadline = time.monotonic() + START_SECONDS
    while True:
        if rlxd_running(call):
            return False
        try:
            _serve_detached()
        except RlxdUnreachable as exc:
            if rlxd_running(call):  # up all the same: a slow start, or another's
                return False
            if exc.code != ALREADY_RUNNING or time.monotonic() >= deadline:
                raise HostUnavailable("rlxd", exc.said, hint) from exc
            _pause(0.25)
        else:
            return True


def _serve_detached() -> None:
    """``rlxd serve --detach``: the rlxd installed beside rlx, told this home
    (``core.spawn.rlxd_env``), which disclaims its starter's responsibility on macOS (#869), so
    the caller's end (rlx.app force-quit, a terminal closed) is not its. Returns once rlxd
    answers. :class:`RlxdUnreachable` when none is installed, when it does not start, or when
    one holds the home already (``already_running``): running, starting or stopping."""
    from aisquare.services import upgrade_daemons

    rlxd = upgrade_daemons.find_rlxd(SERVE_SECONDS)
    if rlxd is None:
        raise RlxdMissing
    try:
        rlxd.command_data("serve", "--detach")
    except upgrade_daemons.RlxdError as exc:
        if exc.code == ALREADY_RUNNING:
            raise RlxdUnreachable(f"{ALREADY_RUNNING}: {exc}") from exc
        raise RlxdUnreachable(f"rlxd did not start ({exc.code}: {exc})") from exc


# --- an rlxd an SSH login started (macOS) --------------------------------------------------


def _ssh_mark() -> Path:
    """``run/rlxd-over-ssh``: the pid of the rlxd an SSH login on macOS started, if one did."""
    return paths.run_dir() / "rlxd-over-ssh"


def mark_over_ssh(call: Call | None = None) -> None:
    """Say the running rlxd was started from an SSH login: its PTYs are in that login's
    security session, where no Keychain login can be read (``services.fleet``'s rule for a tmux
    server, #20). It names that rlxd's pid, so it says nothing of the next one. Best effort."""
    status = status_or_none(call)
    with contextlib.suppress(OSError):
        _ssh_mark().parent.mkdir(parents=True, exist_ok=True)
        _ssh_mark().write_text(str((status or {}).get("pid") or ""), encoding="utf-8")


def marked_over_ssh(call: Call | None = None) -> bool:
    """Whether the rlxd that runs now is one :func:`mark_over_ssh` named."""
    try:
        marked = _ssh_mark().read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return False
    status = status_or_none(call)
    return bool(marked) and status is not None and str(status.get("pid")) == marked


def _count(word: str, n: int) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def why_kept(call: Call | None = None) -> str | None:
    """What keeps this home's running rlxd up, in one line, or ``None`` when it holds nothing
    live: the rlx service it runs (``status.service.wanted``: the login item keeps it, #19), a
    live PTY of any kind (an agent's or not), a run going or queued, an enabled job, or a
    connected app, TUI or Remote client. For ``fleet ls`` and the doctor to say, in the words
    ``stop_if_idle`` refuses with; what stops rlxd is that, never this (:func:`wind_down`)."""
    ask = call or _call_rlxd
    status = ask("status", {})
    service = status.get("service")
    if isinstance(service, dict) and service.get("wanted"):
        return "rlxd runs the service, which its login item keeps"
    ptys = ask("pty.list", {}).get("ptys")
    live = (
        [p for p in ptys if isinstance(p, dict) and not p.get("exited")]
        if isinstance(ptys, list)
        else []
    )
    if live:
        return f"rlxd holds {_count('live PTY', len(live))}"
    runs = status.get("runs")
    going = sum(int(runs.get(k) or 0) for k in ("live", "queued")) if isinstance(runs, dict) else 0
    if going:
        return f"rlxd has {_count('run', going)} going or queued"
    jobs = ask("job.list", {}).get("jobs")
    enabled = (
        [j for j in jobs if isinstance(j, dict) and j.get("enabled") and not j.get("paused")]
        if isinstance(jobs, list)
        else []
    )
    if enabled:
        return f"rlxd has {_count('enabled job', len(enabled))}"
    clients = status.get("clients")
    if isinstance(clients, dict):
        held = [role for role in ("app", "tui", "remote") if int(clients.get(role) or 0) > 0]
        if held:
            return f"rlxd has a connected {' and '.join(held)} client"
    return None


def wind_down(call: Call | None = None) -> tuple[bool, str | None]:
    """This home's rlxd stopped when it holds nothing: ``(True, None)``. ``(False, why)`` when
    it stays, ``why`` one line, or ``None`` when no rlxd runs (or is installed).

    rlxd decides (``stop_if_idle``): its look and its stop are one step, which a PTY is never
    started inside, so no agent that starts meanwhile is ended. Returns once it has agreed, not
    once it has gone. An rlxd from before the method refuses it, and is left running."""
    try:
        (call or _call_rlxd)("stop_if_idle", {})
    except RlxdUnreachable as exc:
        if exc.code in (NOT_RUNNING, NOT_INSTALLED):
            return False, None
        if exc.code == NOT_IDLE:
            return False, exc.said
        if exc.code == UNKNOWN_METHOD:
            return False, "it runs an older rlxd, which can't say whether it is empty"
        raise
    _log.info("rlxd stopped: the fleet's host is tmux, and rlxd held nothing live")
    return True, None


def _when(text: object) -> datetime | None:
    if not isinstance(text, str):
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


def _pty_exit_code(info: Mapping[str, Any]) -> int | None:
    """An ended PTY's exit as tmux's ``pane_dead_status`` says it: its status, else 128 plus
    the signal that ended it."""
    if not info.get("exited"):
        return None
    signal = info.get("signal")
    if isinstance(signal, int) and signal > 0:
        return 128 + signal
    status = info.get("status")
    return status if isinstance(status, int) else None


def _size(pty: Mapping[str, Any]) -> tuple[int, int] | None:
    """A PTY's columns and rows as ``pty.list`` says them."""
    cols, rows = pty.get("cols"), pty.get("rows")
    return (cols, rows) if isinstance(cols, int) and isinstance(rows, int) else None


def _pid(info: Mapping[str, Any]) -> int | None:
    pid = info.get("pid")
    return pid if isinstance(pid, int) and pid > 0 else None


def _argv_name(info: Mapping[str, Any]) -> str:
    argv = info.get("argv")
    if isinstance(argv, list) and argv and isinstance(argv[0], str):
        return os.path.basename(argv[0])
    return ""


Names = Callable[[Sequence[int]], dict[int, str]]
"""Each running pid's program name; the seam the suite fakes."""


def process_names(pids: Sequence[int]) -> dict[int, str]:
    """Each running pid's program, as tmux's ``pane_current_command`` names what runs in a
    pane, from one read of the process table (``core.process_table``, one ``ps -A``); nothing
    where it reads none (Windows), nor for a pid that is gone."""
    if not pids:
        return {}
    table = process_table.read()
    if table is None:
        return {}
    return {pid: table.procs[pid].name for pid in pids if pid in table.procs}


_SETTLED: dict[str, str] = {}
"""Each PTY's program once it is the agent (by ``pty_id``, never given again): a launcher execs
its agent once, so the name it then reads keeps, and a listing reads the process table only for
a PTY still starting (#91's quiet minute: a ``ps -A`` costs about 30 ms on macOS)."""

_STARTING = frozenset({"sh", "bash", "zsh", "dash", "fish", "env", "rlx", "aisquare"})
"""Program names that are no agent yet, beside any ``python…`` (``aisquare launch``)."""


def _settles(name: str) -> bool:
    """Whether ``name`` is an agent's, so it keeps (:data:`_SETTLED`): no launcher, no shell."""
    return bool(name) and not name.startswith("python") and name not in _STARTING


def _refuse(argv: Sequence[str], stdin: bytes | None) -> Completed:
    """The runner of an :class:`RlxdHost`: no tmux command runs for an agent on rlxd."""
    raise RlxdUnreachable(f"rlxd runs no tmux command ({' '.join(argv[1:3])})")


def text_parts(text: str) -> list[str]:
    """``text`` in pieces of at most :data:`WRITE_BYTES` of UTF-8, none cut inside a character."""
    data, pieces, start = text.encode("utf-8"), [], 0
    while len(data) - start > WRITE_BYTES:
        end = start + WRITE_BYTES
        while data[end] & 0xC0 == 0x80:  # inside a character: back to its first byte
            end -= 1
        pieces.append(data[start:end].decode("utf-8"))
        start = end
    tail = data[start:].decode("utf-8")
    return [*pieces, tail] if tail else pieces


def screen_facts(pty_id: str, screen: Mapping[str, Any]) -> PaneFacts:
    """What one ``pty.screen`` says of its PTY, as a tmux pane's facts; what only a listing
    knows (the program's name, when it last printed) is left out. ``size_owner`` is the name of
    the client that owns the size (``services.rlxd_control.tui_name``), not a tmux claim."""
    cursor, modes = screen.get("cursor"), screen.get("modes")
    at: Mapping[str, Any] = cursor if isinstance(cursor, dict) else {}
    mouse = modes.get("mouse") if isinstance(modes, dict) else None
    asked: Mapping[str, Any] = mouse if isinstance(mouse, dict) else {}
    return PaneFacts(
        pane_id=pty_id,
        width=int(screen.get("cols") or 0),
        height=int(screen.get("rows") or 0),
        cursor_x=int(at.get("x") or 0),
        cursor_y=int(at.get("y") or 0),
        cursor_visible=bool(at.get("visible", True)),
        alternate_on=bool(screen.get("alternate")),
        history_size=int(screen.get("history") or 0),
        dead=bool(screen.get("exited")),
        dead_status=_pty_exit_code(screen),
        in_mode=False,
        current_command="",
        title="",
        mouse_on=any(asked.get(how) for how in ("standard", "button", "any")),
        mouse_sgr=bool(asked.get("sgr")),
        mouse_drag=any(asked.get(how) for how in ("button", "any")),
        size_owner=str(screen.get("size_owner") or ""),
    )


def frame_of(screen: Mapping[str, Any], params: Mapping[str, Any]) -> Capture:
    """``pty.screen``'s reply to ``params`` as a frame: a newline after every row, the last
    one's too."""
    rows = str(screen.get("text") or "").split("\n")[:-1]
    scrollback = int(params.get("scrollback") or 0)
    return framed(rows, None, screen_facts(str(params["pty_id"]), screen), scrollback)


def _label(name: str) -> str:
    """``name`` as ``pty.spawn``'s label takes it: 1 to 128 characters, none a control one."""
    kept = "".join(ch for ch in name if ch.isprintable())[:128]
    return kept or "agent"


class RlxdHost(TmuxServer):
    """This home's rlxd, as the fleet puts its questions and acts to the server an agent runs
    on (``services.fleet.server_for`` of ``RLXD_SOCKET``). ``call`` and ``names`` are the
    seams the suite fakes: rlxd's command line (:func:`_call_rlxd`) and the process table
    (:func:`process_names`) by default, each looked up when it is used."""

    def __init__(self, socket: str, call: Call | None = None, names: Names | None = None) -> None:
        super().__init__(socket, runner=_refuse, control=False)
        self._call: Call = call or (lambda method, params: _call_rlxd(method, params))
        self._names: Names = names or (lambda pids: process_names(pids))

    # --- where it is -------------------------------------------------------------------

    def binary(self) -> str:
        raise TmuxUnavailable("an agent on rlxd runs on no tmux")

    def available(self) -> bool:
        return installed()

    def require(self) -> None:
        if not installed():
            raise RlxdMissing

    def at(self, path: Path | None) -> RlxdHost:
        return self

    def answers(self) -> bool:
        return rlxd_running(self._call)

    def reachable(self) -> bool:
        """``False`` only when none runs; an rlxd that could not be asked raises
        (:func:`rlxd_up`), as :meth:`TmuxServer.reachable` has it."""
        return rlxd_up(self._call)

    def server_absent(self) -> bool:
        """Positive evidence only: a timeout or a wedged rlxd is ``False``, as its agents may
        well run (:meth:`TmuxServer.server_absent`)."""
        try:
            return not rlxd_up(self._call)
        except RlxdUnreachable:
            return False

    def listener(self, recorded: Path | None = None) -> SocketAnswer | None:
        """What ``core.tmux.server_may_run`` asks of an agent's server: ``answers``; ``None``,
        none runs, and no PTY outlives its rlxd; ``unasked``, it could not be told."""
        try:
            return "answers" if rlxd_up(self._call) else None
        except RlxdUnreachable:
            return "unasked"

    def server_version(self) -> tuple[int, int] | None:
        """The tmux whose key names and spellings rlxd's ``pty.write`` follows (3.7c's)."""
        return (3, 7)

    def started_at(self) -> datetime | None:
        """``None``: a PTY id is never given again, so no start tells one rlxd's ids from
        another's."""
        return None

    def socket_path(self) -> Path:
        """Where rlxd listens, for a message that names it; no tmux socket."""
        return paths.run_dir() / "rlxd.sock"

    def server_socket_path(self) -> Path | None:
        return None

    def list_sessions(self) -> list[str]:
        return []

    def sessions_or_raise(self) -> list[str]:
        return []

    def has_session(self, name: str) -> bool:
        return False

    def has_session_or_raise(self, name: str) -> bool:
        return False

    # --- the listing -------------------------------------------------------------------

    def _ptys(self) -> list[dict[str, Any]]:
        ptys = self._call("pty.list", {}).get("ptys")
        if not isinstance(ptys, list):
            return []
        return [pty for pty in ptys if isinstance(pty, dict) and pty.get("pty_id")]

    def _info(self, pty_id: str) -> dict[str, Any] | None:
        return next((pty for pty in self._ptys() if pty["pty_id"] == pty_id), None)

    @staticmethod
    def _command(info: Mapping[str, Any], names: Mapping[int, str]) -> str:
        pid = _pid(info)
        return (names.get(pid) if pid is not None else None) or _argv_name(info)

    def _names_of(self, ptys: Sequence[Mapping[str, Any]]) -> dict[int, str]:
        """Each live PTY's program by pid: settled ones from :data:`_SETTLED`, the rest from one
        read of the process table (:attr:`_names`), kept once they are the agent."""
        names: dict[int, str] = {}
        asked: dict[int, str] = {}
        for pty in ptys:
            pid = _pid(pty)
            if pty.get("exited") or pid is None:
                continue
            settled = _SETTLED.get(str(pty["pty_id"]))
            if settled is not None:
                names[pid] = settled
            else:
                asked[pid] = str(pty["pty_id"])
        if asked:
            for pid, name in self._names(list(asked)).items():
                names[pid] = name
                if _settles(name):
                    _SETTLED[asked[pid]] = name
        return names

    def every_window(self) -> tuple[dict[str, list[WindowInfo]], dict[str, datetime]]:
        """Every PTY of the home, from one ``pty.list``, in the one session :data:`SESSION`;
        and when each last printed (``last_output_at``, else when it started)."""
        ptys = self._ptys()
        names = self._names_of(ptys)
        windows = [
            WindowInfo(
                session=SESSION,
                window_id=str(pty["pty_id"]),
                name=str(pty.get("label") or ""),
                pane_id=str(pty["pty_id"]),
                dead=bool(pty.get("exited")),
                dead_status=_pty_exit_code(pty),
                current_command=self._command(pty, names),
                activity=False,
                pid=_pid(pty),
                size=_size(pty),
            )
            for pty in ptys
        ]
        times: dict[str, datetime] = {}
        for pty in ptys:
            when = _when(pty.get("last_output_at")) or _when(pty.get("started_at"))
            if when is not None:
                times[str(pty["pty_id"])] = when
        return ({SESSION: windows} if windows else {}), times

    def list_windows(self, session: str) -> list[WindowInfo]:
        try:
            return self.windows_or_raise(session)
        except RlxdUnreachable:
            return []

    def windows_or_raise(self, session: str) -> list[WindowInfo]:
        return self.every_window()[0].get(session, []) if session == SESSION else []

    def live_panes_or_raise(self) -> dict[str, set[str]]:
        try:
            windows = self.every_window()[0].get(SESSION, [])
        except RlxdUnreachable as exc:
            if exc.code == NOT_RUNNING:
                return {}
            raise
        live = {window.pane_id for window in windows if not window.dead}
        return {SESSION: live} if live else {}

    def pane_pids(self) -> PanePids | None:
        """Every PTY and its process, from one ``pty.list`` (``fleet top``, power saver); an
        empty listing when no rlxd runs."""
        try:
            ptys = self._ptys()
        except RlxdUnreachable as exc:
            return PanePids({}) if exc.code == NOT_RUNNING else None
        return PanePids({str(p["pty_id"]): None if p.get("exited") else _pid(p) for p in ptys})

    # --- one PTY -----------------------------------------------------------------------

    def _screen(self, pty_id: str, scrollback: int = 0) -> dict[str, Any] | None:
        """``pty.screen``'s reply; ``None`` for a PTY rlxd holds none of."""
        params: dict[str, Any] = {"pty_id": pty_id}
        if scrollback > 0:
            params["scrollback"] = scrollback
        try:
            return self._call("pty.screen", params)
        except RlxdUnreachable as exc:
            if exc.code in (UNKNOWN_PTY, NOT_RUNNING):  # gone, with rlxd or on its own
                return None
            raise

    def _facts(self, pty_id: str, screen: Mapping[str, Any]) -> PaneFacts:
        info = self._info(pty_id) or {}
        names = self._names_of([info]) if info and not screen.get("exited") else {}
        return replace(
            screen_facts(pty_id, screen),
            current_command=self._command(info, names),
            last_output=_when(info.get("last_output_at")),
        )

    def pane_facts_or_raise(self, pane_id: str) -> PaneFacts | None:
        screen = self._screen(pane_id)
        return None if screen is None else self._facts(pane_id, screen)

    def pane_facts(self, pane_id: str) -> PaneFacts | None:
        try:
            return self.pane_facts_or_raise(pane_id)
        except RlxdUnreachable:
            return None

    def pane_pid(self, pane_id: str) -> int | None:
        try:
            info = self._info(pane_id)
        except RlxdUnreachable:
            return None
        return None if info is None else _pid(info)

    def pane_session(self, pane_id: str) -> tuple[str, str] | None:
        return None

    def _frame_of(self, pane_id: str, scrollback: int) -> tuple[list[str], PaneFacts]:
        screen = self._screen(pane_id, scrollback)
        if screen is None:
            raise RlxdUnreachable(f"{UNKNOWN_PTY}: rlxd holds no PTY {pane_id}")
        # A newline after every row, the last one's too (``pty.screen``).
        rows = str(screen.get("text") or "").split("\n")[:-1]
        return rows, self._facts(pane_id, screen)

    def capture(
        self,
        pane_id: str,
        *,
        scrollback: int = 0,
        height: int | None = None,
        flags: bool = False,
    ) -> Capture:
        """One screen with its escapes, as ``capture-pane -e -p`` prints it (``pty.screen``'s
        text), starting ``scrollback`` lines above the live one, and the PTY's facts."""
        scrollback = max(0, scrollback)
        rows, facts = self._frame_of(pane_id, scrollback)
        return framed(rows, None, facts, scrollback)

    def capture_history(self, pane_id: str, *, history: int) -> Capture:
        """``history`` lines above the screen, or those there are, and the screen, oldest first."""
        rows, facts = self._frame_of(pane_id, max(0, history))
        return Capture(lines=rows, facts=facts, scrollback=max(0, len(rows) - facts.height))

    def screen_text(self, pane_id: str) -> list[str]:
        """Raises as :meth:`capture` does: a screen that could not be read is not a blank one."""
        return [_ESCAPE.sub("", row) for row in self.capture(pane_id).lines]

    def send_keys(self, pane_id: str, *keys: str) -> None:
        if keys:
            check_key_names(keys)
            self._call("pty.write", {"pty_id": pane_id, "keys": list(keys)})

    def _write_text(self, pane_id: str, kind: str, text: str) -> None:
        """``text`` as one ``pty.write``, or several in order when it is more than one takes
        (:data:`WRITE_BYTES`). One after the first that fails is :class:`TmuxPartlyTyped`: the
        ones before it are in."""
        size, sent = len(text.encode("utf-8")), 0
        for part in text_parts(text):
            try:
                self._call("pty.write", {"pty_id": pane_id, kind: part})
            except RlxdUnreachable as exc:
                if sent:
                    raise TmuxPartlyTyped(exc, sent, size) from exc
                raise
            sent += len(part.encode("utf-8"))

    def send_literal(self, pane_id: str, text: str) -> None:
        self._write_text(pane_id, "text", text)

    def send_bytes(self, pane_id: str, data: bytes) -> None:
        """What text can carry (rlxd types UTF-8); other bytes are refused, nothing typed."""
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RlxdUnreachable(f"rlxd types text, not raw bytes ({exc})") from exc
        self._write_text(pane_id, "text", text)

    def paste(self, pane_id: str, text: str) -> None:
        self._write_text(pane_id, "paste", text)

    def kill_window(self, pane_id: str) -> None:
        """``pty.kill``; a PTY already gone is as killed, as tmux's kill of a window it no
        longer holds is."""
        try:
            self._call("pty.kill", {"pty_id": pane_id})
        except RlxdUnreachable as exc:
            if exc.code not in (UNKNOWN_PTY, NOT_RUNNING):
                raise

    def kill_pane(self, pane_id: str) -> None:
        self.kill_window(pane_id)

    def rename_window(self, pane_id: str, name: str) -> None:
        """Nothing: a PTY's label is its spawn's, and the row's label is the fleet's."""

    def resize(self, pane_id: str, width: int, height: int) -> None:
        self._call("pty.resize", {"pty_id": pane_id, "cols": width, "rows": height})

    # --- a new agent -------------------------------------------------------------------

    def spawn_window(
        self,
        session: str,
        *,
        name: str,
        cwd: Path,
        command: Sequence[str],
        env: Mapping[str, str] | None = None,
        width: int = DEFAULT_WINDOW_WIDTH,
        height: int = DEFAULT_WINDOW_HEIGHT,
        create: bool = False,
    ) -> WindowInfo:
        """A new PTY labelled ``name``, running ``command`` in ``cwd`` with ``env`` over
        rlxd's allowlist (``AISQUARE_FLEET_AGENT`` and the rest a fleet window is given, which
        rlxd keeps out of its own environment): ``pty.spawn``. ``session`` and ``create`` are
        tmux's and mean nothing here."""
        params: dict[str, Any] = {
            "argv": list(command),
            "cwd": str(Path(cwd).absolute()),
            "cols": max(1, min(1000, width)),
            "rows": max(1, min(1000, height)),
            "label": _label(name),
        }
        if env:
            params["env"] = dict(env)
        reply = self._call("pty.spawn", params)
        pty_id = reply.get("pty_id")
        if not isinstance(pty_id, str) or not pty_id:
            raise RlxdUnreachable("rlxd's pty.spawn named no PTY")
        info: dict[str, Any] | None = None
        with contextlib.suppress(RlxdUnreachable):
            info = self._info(pty_id)
        return WindowInfo(
            session=SESSION,
            window_id=pty_id,
            name=name,
            pane_id=pty_id,
            dead=False,
            dead_status=None,
            current_command=os.path.basename(command[0]) if command else "",
            activity=False,
            pid=None if info is None else _pid(info),
        )


class RlxdView(RlxdHost):
    """The PTY one pane of the TUI shows (#89): live, and typed into, through that pane's own
    client (``services.rlxd_control.RlxdControl``), never through this handle. What the pane
    would do by process, on the UI's thread, does nothing here: without a connection the pane is
    read-only, and says so.

    ``copies`` is the text the program copied lately, as a terminal's OSC 52: a pane looks for a
    copy where it looks for one of tmux's, in its server's paste buffers."""

    def __init__(self, socket: str, call: Call | None = None, names: Names | None = None) -> None:
        super().__init__(socket, call, names)
        self._control = True
        self.copies: deque[tuple[str, str]] = deque(maxlen=COPIES)
        self._copied = 0
        self._copying = threading.Lock()
        """``copies`` is added to on the connection's thread, and read on the UI's."""
        self._taken = False
        self._asked_at = -CLIPBOARD_SECONDS

    def copied(self, text: str) -> None:
        """The program copied ``text``: a new buffer each time, as tmux makes one, so the same
        words copied again are seen to be. With ``[fleet] pane_clipboard`` off, the text is
        dropped here, and the buffer says only that (:data:`NOT_TAKEN`). The setting is read again
        after :data:`CLIPBOARD_SECONDS`, not at each copy: a program that prints nothing else
        would have the stream wait for the file each time."""
        now = time.monotonic()
        if now - self._asked_at >= CLIPBOARD_SECONDS:
            self._taken, self._asked_at = pane_clipboard_on(), now
        taken = self._taken
        with self._copying:
            self._copied += 1
            name = "copy" if taken else NOT_TAKEN
            self.copies.append((f"{name}-{self._copied}", text if taken else ""))

    def list_buffers(self) -> list[str]:
        with self._copying:
            return [name for name, _ in reversed(self.copies)]

    def show_buffer(self, name: str) -> str | None:
        with self._copying:
            return next((text for known, text in self.copies if known == name), None)

    def send_keys(self, pane_id: str, *keys: str) -> None:
        """Nothing, by process: a pane with no connection types nothing."""

    def send_literal(self, pane_id: str, text: str) -> None:
        """Nothing, as :meth:`send_keys`."""

    def paste(self, pane_id: str, text: str) -> None:
        """Nothing, as :meth:`send_keys`."""

    def send_bytes(self, pane_id: str, data: bytes) -> None:
        """Nothing, as :meth:`send_keys`."""

    def resize(self, pane_id: str, width: int, height: int) -> None:
        """Nothing, as :meth:`send_keys`."""

    def resize_unless_owned(
        self, pane_id: str, width: int, height: int, *, owner_pid: int, gone: str | None = None
    ) -> str | None:
        """Nothing, as :meth:`send_keys`: ``None``, as for a size nobody refused."""
        return None

    def claim_size(self, pane_id: str, owner: Any, width: int, height: int) -> None:
        """Nothing, as :meth:`send_keys`."""
