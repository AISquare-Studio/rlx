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

rlxd is asked through its own command line (``upgrade_daemons.Rlxd``: ``rlxd call <method>``,
one process a call), told this rlx's home (``core.spawn.rlxd_env``, #74). :func:`ensure_running`
starts it when a spawn, a restart or a resume needs it: ``rlxd serve --detach``, which
disclaims its starter's responsibility on macOS (#869), so a force-quit of the caller (rlx.app,
a terminal) cannot take it down. A host that cannot be used is :class:`HostUnavailable`, which
the fleet says as ``host_unavailable``, naming the fix; it never falls back to tmux.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from aisquare.core import process_table
from aisquare.core.tmux import (
    DEFAULT_WINDOW_HEIGHT,
    DEFAULT_WINDOW_WIDTH,
    Capture,
    Completed,
    PaneFacts,
    TmuxError,
    TmuxServer,
    TmuxUnavailable,
    WindowInfo,
)

_log = logging.getLogger(__name__)

SESSION = "rlxd"
"""What the listing files every PTY under: rlxd has no sessions, and an agent on it no
``tmux_session``."""

UNKNOWN_PTY = "unknown_pty"
"""rlxd's word for a PTY it holds none of: gone, as tmux's "can't find pane"."""

_ESCAPE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
"""A CSI escape (an SGR among them), an OSC, or a two-byte escape: what ``screen_text`` takes
out of ``pty.screen``'s text, as ``capture-pane`` without ``-e`` leaves them out."""


class RlxdUnreachable(TmuxError):
    """rlxd could not be asked, or refused: not installed, not running, or a call that
    failed (an error rlxd answered starts with its code: ``unknown_pty: …``). A ``TmuxError``,
    so the fleet's fail-open paths, written for a tmux that cannot answer, hold for rlxd."""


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
    """The one way this module asks rlxd: the rlxd installed beside rlx, told this home."""
    from aisquare.services import upgrade_daemons

    rlxd = upgrade_daemons.find_rlxd()
    if rlxd is None:
        raise RlxdUnreachable("rlxd is not installed beside rlx")
    try:
        return rlxd.call(method, params)
    except upgrade_daemons.RlxdError as exc:
        raise RlxdUnreachable(f"{exc.code}: {exc}") from exc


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


def rlxd_running(call: Call | None = None) -> bool:
    """Whether this home's rlxd answers."""
    try:
        (call or _call_rlxd)("status", {})
    except RlxdUnreachable:
        return False
    return True


def ensure_running(*, hint: str, call: Call | None = None) -> None:
    """This home's rlxd, started when it does not answer (:func:`_serve_detached`).
    :class:`HostUnavailable`, with ``hint``, when rlxd is not installed or does not start."""
    if rlxd_running(call):
        return
    try:
        _serve_detached()
    except RlxdUnreachable as exc:
        raise HostUnavailable("rlxd", str(exc), hint) from exc


def _serve_detached() -> None:
    """``rlxd serve --detach``: the rlxd installed beside rlx, told this home
    (``core.spawn.rlxd_env``), which disclaims its starter's responsibility on macOS (#869), so
    the caller's end (rlx.app force-quit, a terminal closed) is not its. An rlxd another start
    got going first is running all the same (``already_running``). :class:`RlxdUnreachable`
    when none is installed or it does not start."""
    from aisquare.services import upgrade_daemons

    rlxd = upgrade_daemons.find_rlxd()
    if rlxd is None:
        raise RlxdUnreachable("rlxd is not installed beside rlx")
    try:
        rlxd.command_data("serve", "--detach")
    except upgrade_daemons.RlxdError as exc:
        if exc.code != "already_running":
            raise RlxdUnreachable(f"rlxd did not start ({exc.code}: {exc})") from exc


def _count(word: str, n: int) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def why_kept(call: Call | None = None) -> str | None:
    """Why this home's running rlxd may not be stopped, in one line, or ``None`` when it holds
    nothing live (#88's cleanup): the rlx service it runs (``status.service.wanted``: the login
    item keeps it, #19), a live PTY of any kind (an agent's or not), a run going or queued, an
    enabled job, or a connected app, TUI or Remote client. Asked of rlxd itself; a question it
    cannot answer raises :class:`RlxdUnreachable`, and nothing is stopped."""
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
    """This home's rlxd stopped (``rlxd stop``, told this home) when it runs and holds nothing
    live (:func:`why_kept`): ``(True, None)``. ``(False, why)`` when it stays, ``why`` one line,
    or ``None`` when no rlxd runs. Never a live process ended; one log line each stop."""
    if not rlxd_running(call):
        return False, None
    why = why_kept(call)
    if why is not None:
        return False, why
    _stop_rlxd()
    _log.info("rlxd stopped: the fleet's host is tmux, and rlxd held nothing live")
    return True, None


def _stop_rlxd() -> None:
    """``rlxd stop``, the rlxd beside rlx told this home (``upgrade_daemons.Rlxd.stop``)."""
    from aisquare.services import upgrade_daemons

    rlxd = upgrade_daemons.find_rlxd()
    if rlxd is None:
        raise RlxdUnreachable("rlxd is not installed beside rlx")
    try:
        rlxd.stop()
    except upgrade_daemons.RlxdError as exc:
        raise RlxdUnreachable(f"{exc.code}: {exc}") from exc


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
            raise RlxdUnreachable("rlxd is not installed beside rlx")

    def at(self, path: Path | None) -> RlxdHost:
        return self

    def answers(self) -> bool:
        return rlxd_running(self._call)

    def reachable(self) -> bool:
        return rlxd_running(self._call)

    def server_absent(self) -> bool:
        return not rlxd_running(self._call)

    def started_at(self) -> datetime | None:
        """``None``: a PTY id is never given again, so no start tells one rlxd's ids from
        another's."""
        return None

    def socket_path(self) -> Path:
        raise TmuxUnavailable("an agent on rlxd has no tmux socket")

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
        windows = self.every_window()[0].get(SESSION, [])
        live = {window.pane_id for window in windows if not window.dead}
        return {SESSION: live} if live else {}

    # --- one PTY -----------------------------------------------------------------------

    def _screen(self, pty_id: str, scrollback: int = 0) -> dict[str, Any] | None:
        """``pty.screen``'s reply; ``None`` for a PTY rlxd holds none of."""
        params: dict[str, Any] = {"pty_id": pty_id}
        if scrollback > 0:
            params["scrollback"] = scrollback
        try:
            return self._call("pty.screen", params)
        except RlxdUnreachable as exc:
            if str(exc).startswith(UNKNOWN_PTY):
                return None
            raise

    def _facts(self, pty_id: str, screen: Mapping[str, Any]) -> PaneFacts:
        info = self._info(pty_id) or {}
        names = self._names_of([info]) if info and not screen.get("exited") else {}
        cursor = screen.get("cursor")
        at: Mapping[str, Any] = cursor if isinstance(cursor, dict) else {}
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
            current_command=self._command(info, names),
            title="",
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

    def capture(
        self,
        pane_id: str,
        *,
        scrollback: int = 0,
        height: int | None = None,
        flags: bool = False,
    ) -> Capture:
        """The screen with its escapes, as ``capture-pane -e -p`` prints it (``pty.screen``'s
        text, ``scrollback`` lines of history above it), and the PTY's facts."""
        screen = self._screen(pane_id, scrollback)
        if screen is None:
            raise RlxdUnreachable(f"{UNKNOWN_PTY}: rlxd holds no PTY {pane_id}")
        facts = self._facts(pane_id, screen)
        shown = min(scrollback, facts.history_size) if scrollback > 0 else 0
        lines = str(screen.get("text") or "").split("\n")
        return Capture(
            lines=lines[: (height or facts.height) + shown], facts=facts, scrollback=shown
        )

    def screen_text(self, pane_id: str) -> list[str]:
        try:
            screen = self._screen(pane_id)
        except RlxdUnreachable:
            return []
        if screen is None:
            return []
        lines = str(screen.get("text") or "").split("\n")
        rows = int(screen.get("rows") or len(lines))
        return [_ESCAPE.sub("", line) for line in lines[:rows]]

    def send_keys(self, pane_id: str, *keys: str) -> None:
        if keys:
            self._call("pty.write", {"pty_id": pane_id, "keys": list(keys)})

    def send_literal(self, pane_id: str, text: str) -> None:
        self._call("pty.write", {"pty_id": pane_id, "text": text})

    def paste(self, pane_id: str, text: str) -> None:
        self._call("pty.write", {"pty_id": pane_id, "paste": text})

    def kill_window(self, pane_id: str) -> None:
        """``pty.kill``; a PTY already gone is as killed, as tmux's kill of a window it no
        longer holds is."""
        try:
            self._call("pty.kill", {"pty_id": pane_id})
        except RlxdUnreachable as exc:
            if not str(exc).startswith(UNKNOWN_PTY):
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
    """A PTY of rlxd's to look at and not type into: the TUI's view of an agent on rlxd (#88,
    Q6's v1), its screen read off ``pty.screen`` as :class:`RlxdHost` reads it. Keys, pastes and
    resizes go nowhere; ``rlx fleet attach --label`` is how keys reach the agent."""

    def send_keys(self, pane_id: str, *keys: str) -> None:
        """Nothing: a view of an agent on rlxd types into it through ``fleet attach`` alone."""

    def send_literal(self, pane_id: str, text: str) -> None:
        """Nothing, as :meth:`send_keys`."""

    def paste(self, pane_id: str, text: str) -> None:
        """Nothing, as :meth:`send_keys`."""

    def send_bytes(self, pane_id: str, data: bytes) -> None:
        """Nothing, as :meth:`send_keys`."""

    def resize(self, pane_id: str, width: int, height: int) -> None:
        """Nothing: the PTY keeps the size its spawn or its attached terminal gave it."""

    def resize_unless_owned(
        self, pane_id: str, width: int, height: int, *, owner_pid: int, gone: str | None = None
    ) -> str | None:
        """``None``, sized as far as a view goes: it sizes nothing (:meth:`resize`)."""
        return None

    def claim_size(self, pane_id: str, owner: Any, width: int, height: int) -> None:
        """Nothing, as :meth:`resize`."""
