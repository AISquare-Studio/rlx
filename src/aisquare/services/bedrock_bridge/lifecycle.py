"""Who starts a slot's bridge, how Claude Code finds it, and how it comes back.

**One bridge per Amazon Ergo slot**, a detached process of rlx's own (``python -m
aisquare.services.bedrock_bridge serve <slot>``), in its own session (POSIX) or detached
from the console (Windows), so closing the pane or restarting the agent does not end it.
A slot's own key and region stay with its own process; a slot removed takes its bridge with
it. Never two: a bridge that no longer answers is asked once more, then ended (SIGTERM, then
SIGKILL) before another starts on the same port, when it is provably the slot's bridge: the
process start token it wrote in its state (``core.procs``) still matches, or its command line
says so. A pid another program has now (a reboot, a crash) is the old bridge gone, and so is
one rlx cannot tell with nothing on the bridge's port: nothing is ended, and no one is told to
end a program. A bridge of an older rlx is replaced the same way once it has no request in
flight; it refuses that stop itself if one came in meanwhile (or answers it as a full bridge),
and is kept. Neither happens while a Claude Code session of the slot runs
(``server.sessions_running``): its requests go to the bridge's port, so rlx never frees that
port under it. An older rlx's bridge is kept until the sessions end, and one that does not
answer is left running, with a :class:`BridgeError` that says why. A call of rlx's that fails
on rlx's own side (no free port or file, a connect the system refuses) says nothing about the
bridge: it reads as a full bridge's answer, busy and never gone (:func:`_own_side`).

**Who starts it.** :func:`ensure_running`, which the provider calls at every launch onto an
Ergo slot (the fleet's spawn, restart and switch, and a plain session rlx starts), before
Claude Code starts; and the slot's ``apiKeyHelper`` (:func:`key_helper`), which Claude Code
runs at its start and again every :data:`HELPER_TTL_MS`: it makes sure the bridge runs and
prints the local token. Two at once on one slot start one (the slot's ``lock``).

**How Claude Code finds it.** Its base URL, ``http://127.0.0.1:<port>``, in the slot's
settings (:func:`settings_for`). The port is the slot's own: each bridge binds again the one
its last had, and a bridge never gives it up while a Claude Code session of the slot runs
(``server.sessions_running``), so the URL stays right. Only when another program took it
while no session ran does a new one come; :func:`ensure_running` returns the new URL for the
settings.

**The token** is random, 0600 in the slot, and new at every bridge start, so one another
program saw is never the slot's again. A running Claude Code gets one 401 from the new bridge,
runs its key helper again and goes on. Claude Code sends a key helper's output both as its API
key header and as ``Authorization: Bearer``; a request without it is refused. It is sent to a
port only after the listener there proved it is the slot's bridge (:func:`_proven`: an HMAC of
a fresh nonce under the token, asked without it), by status, stop, the doctor and every start
alike. The helper fails closed (:func:`helper_token`): no token, and a non-zero exit, unless
the slot's own bridge answers on the very port the settings name, so a program that took the
port never gets it.

**The Bedrock key** is the provider's 0600 file in the slot. Only the bridge process reads it,
per request; it is in no argv, no environment, no settings file and no log.

**When it ends.** After :data:`IDLE_SECONDS` with no request once no Claude Code session of
the slot runs, at :func:`stop`, or when the slot's bridge files are gone (:func:`forget`, at
the slot's removal).
"""

from __future__ import annotations

import contextlib
import errno
import hmac
import json
import os
import shlex
import subprocess
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

from aisquare.core import locking, procs
from aisquare.core.version import __version__
from aisquare.services.bedrock_bridge import converse, slot_files, upstream

MODULE: Final = "aisquare.services.bedrock_bridge"
IDLE_SECONDS: Final = 30 * 60
HELPER_TTL_MS: Final = 60_000
"""How often Claude Code should run the slot's key helper: a minute (Claude Code's default is
five). The helper starts a bridge that ended, so an idle-out between turns costs nothing. A
bridge that dies in the middle of a turn is not back within that minute: Claude Code (2.1.346)
does not run the helper while it retries a refused connection, so that turn fails, and the
next turn or agent start brings the bridge back. The provider sets it in the slot's settings
env with the rest of Claude Code's variables."""
START_WAIT_S: Final = 15.0
LOCK_WAIT_S: Final = 20.0
HEALTH_TIMEOUT_S: Final = 3.0
HEALTH_RETRY_S: Final = 0.5
"""How long before a bridge that did not answer is asked once more, and only then ended."""
STOP_WAIT_S: Final = 10.0
HEALTH_PATH: Final = "/_bridge/health"
STOP_PATH: Final = "/_bridge/stop"
ANSWER_CAP: Final = 16 * 1024
"""The most a proof or health answer may be: a few hundred bytes are."""
BUSY: Final = 409
"""What a bridge asked to stop only if idle answers while a request is in flight."""

OTHER_DROPPED_ENV: Final = ("AWS_BEARER_TOKEN_BEDROCK", "AISQUARE_FLEET_AGENT")
"""Besides every login Claude Code would prefer to its key helper and the base URL (the Claude
Code adapter's words, :func:`bridge_env`), what the bridge process does not inherit from
whoever started it: it reads its key from the slot's file alone, and is no agent session."""


_CHILDREN: dict[int, subprocess.Popen[bytes]] = {}
"""The bridges this process started, by pid: one that ended is reaped when it is asked about
(:func:`alive`), so a long-lived parent (the app) never takes its own exited bridge, a zombie,
for a live one."""


def alive(pid: int) -> bool:
    """Whether bridge ``pid`` runs: for one this process started, by reaping it; for any other,
    as ``core.procs`` tells."""
    child = _CHILDREN.get(pid)
    if child is not None:
        if child.poll() is None:
            return True
        _CHILDREN.pop(pid, None)
        return False
    return procs.alive(pid)


class BridgeError(OSError):
    """The bridge could not be made sure of; its text says why in words a person reads, and
    never holds the key or the token."""

    kept: bool = False
    """Whether the bridge runs and was kept for its sessions (:class:`BridgeKept`), not one
    that would not start."""


class BridgeKept(BridgeError):
    """A bridge that does not answer, left running under its sessions
    (:func:`kept_unanswering`)."""

    kept = True


@dataclass(frozen=True)
class BridgeSlot:
    """What the provider says about an Amazon Ergo slot: the bridge's input."""

    config_dir: Path
    """The slot's directory (its ``CLAUDE_CONFIG_DIR``)."""
    region: str
    """The AWS region the slot's Bedrock key was made in (``us-east-1``)."""
    profile: str
    """The inference profile it calls (:data:`converse.PROFILES`)."""
    key_path: Path
    """The slot's Bedrock key file, 0600, inside :attr:`config_dir`."""


@dataclass(frozen=True)
class Running:
    """A slot's bridge that answers."""

    base_url: str
    """``http://127.0.0.1:<port>``: Claude Code's ``ANTHROPIC_BASE_URL``."""
    token_path: Path
    port: int
    pid: int


BridgeState = Literal["running", "stopped", "unresponsive", "never"]


@dataclass(frozen=True)
class BridgeStatus:
    """What the doctor says about a slot's bridge; never the key or the token."""

    state: BridgeState
    port: int | None = None
    pid: int | None = None
    started_at: float | None = None
    last_error: str | None = None
    last_error_at: float | None = None
    last_ok_at: float | None = None
    full_at: float | None = None
    """When the bridge last turned connections away, being full (:data:`server.KEPT_FOR_RLX`
    keeps rlx's own calls answered then)."""

    @property
    def base_url(self) -> str | None:
        return f"http://127.0.0.1:{self.port}" if self.port else None


def _config(slot: BridgeSlot) -> slot_files.Config:
    if not upstream.region_ok(slot.region):
        raise BridgeError(f"{slot.region!r} is not an AWS region name")
    if slot.profile not in converse.PROFILES:
        raise BridgeError(
            f"{slot.profile!r} is not an Amazon Ergo inference profile "
            f"({' or '.join(converse.PROFILES)})"
        )
    config_dir = Path(os.path.realpath(slot.config_dir))
    key_path = Path(os.path.realpath(slot.key_path))
    if key_path.parent != config_dir:
        raise BridgeError("the slot's Bedrock key file must be in the slot's own directory")
    return slot_files.Config(
        region=slot.region,
        profile=slot.profile,
        key_path=key_path,
        idle_seconds=float(IDLE_SECONDS),
    )


def ensure_running(slot: BridgeSlot, *, wait_s: float = START_WAIT_S) -> Running:
    """The slot's bridge, started if it is not running (or no longer answers). Writes the
    slot's bridge config and makes its token first. :class:`BridgeError` when it cannot."""
    if not slot.config_dir.is_dir():
        raise BridgeError(f"the slot's directory {slot.config_dir} is not there")
    return _ensure(slot.config_dir, _config(slot), wait_s=wait_s)


def real(config_dir: Path) -> Path:
    """The slot's directory as it really is (links resolved): the one spelling the bridge's
    argv, its health answer and every caller agree on."""
    return Path(os.path.realpath(config_dir))


def _ensure(config_dir: Path, config: slot_files.Config, *, wait_s: float) -> Running:
    """Under the slot's lock: the bridge its state names when it is ours, answers and is this
    rlx's (an older one is replaced once idle); else that one ended, then a new one started,
    on the slot's port when it is free. A new token at every start. While a Claude Code session
    of the slot runs (:func:`_sessions_on`), the bridge is neither asked to stop nor ended: an
    older rlx's is kept, and one that does not answer is a :class:`BridgeError`."""
    config_dir = real(config_dir)
    try:
        place = slot_files.made_folder(config_dir)
        with locking.holding(place / slot_files.LOCK, wait_s=LOCK_WAIT_S, mode=0o600):
            slot_files.write_config(config_dir, config)
            token = slot_files.ensure_token(config_dir)
            state = slot_files.read_state(config_dir)
            if state is not None and state.pid > 0 and alive(state.pid):
                found = _answering(config_dir, state, token)
                if found == FULL_ANSWER:  # busy: kept when its start token says it is ours
                    if _bridge_of(state, config_dir) is True:
                        return _running(config_dir, state.port, state.pid)
                    found = None
                if found is not None and (found.get("version") == __version__ or _busy(found)):
                    return _running(config_dir, state.port, state.pid)
                ours = found is not None or _bridge_of(state, config_dir) is True
                sessions = _sessions_on(config_dir) if ours else 0
                if sessions:  # never its port freed under them
                    if found is not None:  # an older rlx's bridge: kept until they end
                        return _running(config_dir, state.port, state.pid)
                    raise BridgeKept(kept_unanswering(sessions))
                asked = False
                if found is not None:  # an older rlx's bridge, idle: asked to stop if still so
                    said = _post(state.port, token, STOP_PATH + "?if_idle=1")
                    if said in (BUSY, FULL):  # a request came in since, or it is full: kept
                        return _running(config_dir, state.port, state.pid)
                    asked = said == 200
                _end(config_dir, state, asked=asked)
            # A new token at every start: one another program saw (on a port it held while
            # no bridge ran, say) is never the slot's again.
            return _started(config_dir, slot_files.renewed_token(config_dir), wait_s)
    except TimeoutError:
        raise BridgeError("another start of this slot's bridge did not finish in time") from None
    except BridgeError:
        raise
    except OSError as exc:
        raise BridgeError(
            f"the slot's bridge could not be started ({type(exc).__name__})"
        ) from None


def _sessions_on(config_dir: Path) -> int:
    """How many Claude Code sessions of the slot run now (``server.sessions_running``). Their
    requests go to the port their settings named at their start, so rlx never frees that port
    under them: another program could take it in the moment before a new bridge binds it."""
    from aisquare.services.bedrock_bridge import server  # here, as in _proven: off rlx's start

    return len(server.sessions_running(config_dir))


def running_sessions(config_dir: Path) -> int:
    """How many Claude Code sessions of the slot run now, by the check that keeps the bridge's
    port while they do (:func:`_sessions_on`), whoever started them: for the slot's removal,
    which stops the bridge (:func:`forget`) and deletes the key under them."""
    return _sessions_on(real(config_dir))


def kept_unanswering(sessions: int) -> str:
    """Why a bridge that does not answer is left running (``sessions`` of the slot's Claude
    Code sessions run on it), and the way out: one that stays so cannot come back while they
    run, so they are ended first. Words a person reads; no process is named."""
    return (
        "the slot's bridge is not answering, and rlx never ends it while the slot's Claude Code "
        f"sessions run on it ({sessions} now). If it does not answer again in a moment, end "
        "those sessions (stop the slot's agents, and quit any other Claude Code on the slot), "
        "then try again: rlx starts a new bridge then"
    )


def _busy(found: dict[str, Any]) -> bool:
    inflight = found.get("inflight")
    return isinstance(inflight, int) and inflight > 0


def _running(config_dir: Path, port: int, pid: int) -> Running:
    return Running(_base_url(port), slot_files.token_file(config_dir), port, pid)


FULL: Final = 503
"""What a full bridge answers past every place it has (``server.MAX_CONNECTIONS`` and the
places kept for rlx's own calls): busy, never gone. A listener that answers it is never taken
for a bridge that does not answer."""
FULL_ANSWER: Final[dict[str, Any]] = {"full": True}
"""What :func:`_health` gives for a listener that answered :data:`FULL`."""
BRIDGE_SIDE: Final[frozenset[int]] = frozenset(
    code
    for code in (
        getattr(errno, name, None)
        for name in (
            "ECONNREFUSED",
            "ECONNRESET",
            "ECONNABORTED",
            "EPIPE",
            "ESHUTDOWN",
            "ETIMEDOUT",
            "EINVAL",
            "EPROTOTYPE",
            "WSAECONNREFUSED",
            "WSAECONNRESET",
            "WSAECONNABORTED",
            "WSAESHUTDOWN",
            "WSAETIMEDOUT",
        )
    )
    if isinstance(code, int)
)
"""The errors that are the listener's own answer, or its silence: nothing accepted the
connection, it was reset, aborted or broken under the call (one the deadline cut off among
them), or it timed out (the ``WSA`` ones as Windows says them). ``EINVAL`` and ``EPROTOTYPE``
are a reset as macOS says it, to a call on a socket the listener has just reset (measured by
reviewer-fu2: 410 of 12000 calls to a listener that resets every connection raised EINVAL).
Every other error of a call of rlx's is rlx's own side (:func:`_own_side`)."""


def _own_side(exc: OSError) -> bool:
    """Whether a call of rlx's that raised ``exc`` failed on rlx's own side, saying nothing
    about the bridge: no free local port, file, buffer or memory, a connect the system does
    not allow (a firewall), a network it calls down. Any error with a number but the
    listener's (:data:`BRIDGE_SIDE`), so one no list here names is never taken for a bridge
    that is gone; such a call reads as a :data:`FULL` answer: busy, never gone. A timeout or a
    hang-up has no number (``TimeoutError``, ``RemoteDisconnected``): the bridge's, and it
    stays what it is."""
    return exc.errno is not None and exc.errno not in BRIDGE_SIDE


def _get(port: int, path: str, token: str | None = None) -> dict[str, Any] | None:
    """A bridge's JSON answer to ``GET path``, or ``None``: within one deadline for the whole
    answer (a listener that drips bytes is cut off at it, not held per read), and at most
    :data:`ANSWER_CAP` bytes of it; :data:`FULL_ANSWER` for a :data:`FULL`, and for a call that
    failed on rlx's own side (:func:`_own_side`, or no thread for the deadline)."""
    import http.client
    import socket
    import threading

    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=HEALTH_TIMEOUT_S)
    deadline: threading.Timer | None = None
    try:
        connection.connect()
        sock = connection.sock
        if isinstance(sock, socket.socket):
            timer = threading.Timer(HEALTH_TIMEOUT_S, _cut_off, args=(sock,))
            timer.daemon = True
            try:
                timer.start()
            except RuntimeError:  # no thread to be had: rlx's own want, not the bridge's
                return dict(FULL_ANSWER)
            deadline = timer
        headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        if response.status == FULL:
            return dict(FULL_ANSWER)
        body = response.read(ANSWER_CAP + 1)
        if response.status != 200 or len(body) > ANSWER_CAP:
            return None
        found: Any = json.loads(body)
        return found if isinstance(found, dict) else None
    except OSError as exc:
        return dict(FULL_ANSWER) if _own_side(exc) else None
    except (http.client.HTTPException, ValueError, RecursionError):
        return None
    finally:
        if deadline is not None:
            deadline.cancel()
            deadline.join(1.0)  # one timer a call, gone with it
        connection.close()


def _cut_off(sock: Any) -> None:
    import socket

    with contextlib.suppress(OSError, ValueError):
        socket.socket.shutdown(sock, socket.SHUT_RDWR)


def _post(port: int, token: str, path: str) -> int | None:
    """The status the bridge on ``port`` answers ``path`` with; ``None`` when it does not, and
    :data:`FULL` when the call failed on rlx's own side (:func:`_own_side`)."""
    import http.client

    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=HEALTH_TIMEOUT_S)
    try:
        headers = {"Authorization": f"Bearer {token}", "content-type": "application/json"}
        connection.request("POST", path, body=b"{}", headers=headers)
        return connection.getresponse().status
    except OSError as exc:
        return FULL if _own_side(exc) else None
    except http.client.HTTPException:
        return None
    finally:
        connection.close()


def _proven(port: int, pid: int, token: str) -> bool | None:
    """Whether the listener on ``port`` is the slot's bridge, process ``pid``: it answers a
    fresh nonce with the HMAC only a holder of the token makes (``server.proof``), asked
    without the token. Before it, no request carries the token to that port. ``None`` when it
    answered :data:`FULL`: busy, so not proven now, and not taken for gone."""
    import secrets  # here, not at import: the ratchet keeps it off rlx's start

    from aisquare.services.bedrock_bridge import server

    nonce = secrets.token_hex(16)
    found = _get(port, f"{server.PROOF}?nonce={nonce}")
    if found == FULL_ANSWER:
        return None
    said = found.get("proof") if found is not None else None
    expected = server.proof(token, nonce, port, pid).encode("ascii")
    return isinstance(said, str) and hmac.compare_digest(said.encode("utf-8", "replace"), expected)


def _health(config_dir: Path, port: int, pid: int, token: str) -> dict[str, Any] | None:
    """The bridge's health answer, when process ``pid`` on ``port`` is this slot's bridge: its
    command line says so where the system tells (:func:`_ours`), it proves it holds the token
    (:func:`_proven`), and only then is it asked with the token. :data:`FULL_ANSWER` when it
    answered :data:`FULL` to either."""
    if _ours(pid, config_dir) is False:
        return None
    proven = _proven(port, pid, token)
    if proven is None:
        return dict(FULL_ANSWER)
    if not proven:
        return None
    found = _get(port, HEALTH_PATH, token)
    if found == FULL_ANSWER:
        return found
    if found is None or found.get("slot") != str(config_dir) or found.get("pid") != pid:
        return None
    return found


def _answering(config_dir: Path, state: slot_files.State, token: str) -> dict[str, Any] | None:
    """The health of the bridge the slot's state names, asked twice before it is taken for
    one that no longer answers; never asked of a process that is another program's now."""
    if _bridge_of(state, config_dir) is False:
        return None
    found = _health(config_dir, state.port, state.pid, token)
    if (found is None or found == FULL_ANSWER) and alive(state.pid):
        _pause(HEALTH_RETRY_S)
        found = _health(config_dir, state.port, state.pid, token)
    return found


def _end(config_dir: Path, state: slot_files.State, *, asked: bool = False) -> None:
    """Make sure the bridge the slot's state names is gone before another starts: never two
    bridges on one slot. One ``asked`` to stop is waited for; then it is ended (SIGTERM, then
    SIGKILL) when it is provably the slot's bridge. A pid that is another program's now, or
    one rlx cannot tell with nothing listening on the bridge's port, is the old bridge long
    gone: nothing is ended. :class:`BridgeError` when it cannot be told apart and something
    holds the port, or it will not end; its words never ask anyone to end a process."""
    pid = state.pid
    if asked:
        deadline = time.monotonic() + STOP_WAIT_S
        while not _gone(pid, config_dir) and time.monotonic() < deadline:
            _pause(0.05)
    if _gone(pid, config_dir):
        return
    ours = _bridge_of(state, config_dir)
    if ours is False or (ours is None and not _listening(state.port)):
        return
    if ours is None:
        raise BridgeError(
            f"the slot's bridge port {state.port} is held by a program that does not answer "
            "as its bridge, and rlx cannot tell whether it is one, so it ends nothing: start "
            "the slot's agent again once that port is free"
        )
    if not _terminated(pid, config_dir):
        raise BridgeError(f"the slot's bridge (process {pid}) does not answer and did not end")


def _bridge_of(state: slot_files.State, config_dir: Path) -> bool | None:
    """Whether the process the slot's state names is still the slot's bridge. The start token
    the bridge wrote must be the process's (another one is another program that got the pid),
    and where the system tells a command line it must be this slot's bridge (:func:`_ours`): a
    state file copied from another slot names that slot's bridge, never this one's. Without a
    start token the command line alone decides; ``None`` where neither can be told."""
    if state.proc_start:
        found = procs.inspect(state.pid)
        if found is not None and found.started:
            if found.started != state.proc_start:
                return False
            return _ours(state.pid, config_dir) is not False
    return _ours(state.pid, config_dir)


def _listening(port: int) -> bool:
    """Whether something accepts connections on loopback ``port``: a live bridge always does,
    so a refused connection says the bridge is gone."""
    import socket

    try:
        with socket.create_connection(("127.0.0.1", port), timeout=HEALTH_TIMEOUT_S):
            return True
    except ConnectionRefusedError:
        return False
    except OSError:
        return True  # something is there, or cannot be told: never taken for gone


def _terminated(pid: int, config_dir: Path) -> bool:
    """SIGTERM, a wait, then SIGKILL and a wait: whether the slot's bridge ``pid`` is gone
    (:func:`_gone`)."""
    import signal

    for how, wait in ((signal.SIGTERM, STOP_WAIT_S), (getattr(signal, "SIGKILL", None), 5.0)):
        if how is None:
            break
        with contextlib.suppress(OSError):
            os.kill(pid, how)
        deadline = time.monotonic() + wait
        while not _gone(pid, config_dir) and time.monotonic() < deadline:
            _pause(0.05)
        if _gone(pid, config_dir):
            return True
    return _gone(pid, config_dir)


def _gone(pid: int, config_dir: Path) -> bool:
    """Whether the slot's bridge ``pid`` has ended: no process holds the pid, or the one that
    does is no longer the bridge by its command line. An ended bridge stays a zombie until the
    process that started it collects it (the rlx app, say, while another process asks), and
    the system still counts a zombie as running; its command line is gone (macOS cannot read
    it, Linux gives it empty), so :func:`_ours` says False for it. One this process started is
    gone once reaped (:func:`alive`), not while it is still ending."""
    if not alive(pid):
        return True
    if pid in _CHILDREN:
        return False
    return _ours(pid, config_dir) is False


def _base_url(port: int) -> str:
    return f"http://127.0.0.1:{port}"


def serve_argv(config_dir: Path) -> list[str]:
    """The bridge process's argv: rlx's own interpreter, isolated (``-E -P``), and the slot's
    directory; never a key."""
    return [sys.executable, "-E", "-P", "-m", MODULE, "serve", str(config_dir)]


def bridge_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """The bridge process's environment: whoever started it's, without a tracing identity,
    any login Claude Code would prefer to its key helper, the base URL, or a Bedrock key in a
    variable (:data:`OTHER_DROPPED_ENV`)."""
    from aisquare.core import spawn
    from aisquare.core.agent_adapters import claude_provider

    env = spawn.untraced_env(base)
    dropped = (*claude_provider.LOGIN_OVERRIDES, claude_provider.BASE_URL_VAR, *OTHER_DROPPED_ENV)
    for name in dropped:
        env.pop(name, None)
    return env


def _spawn(config_dir: Path) -> subprocess.Popen[bytes]:
    """Start the slot's bridge, detached: its own session on POSIX, no console on Windows, so
    a pane closed or an agent restarted leaves it running."""
    options: dict[str, Any] = {}
    if sys.platform == "win32":
        flags = getattr(subprocess, "DETACHED_PROCESS", 0x8) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200
        )
        options["creationflags"] = flags
    else:
        options["start_new_session"] = True
    process = subprocess.Popen(
        serve_argv(config_dir),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd=str(config_dir),
        env=bridge_env(),
        close_fds=True,
        **options,
    )
    _CHILDREN[process.pid] = process
    return process


def _log_said(config_dir: Path) -> str:
    tail = slot_files.log_tail(config_dir, 3)
    return f"; its log ends: {' | '.join(tail)}" if tail else "; its log is empty"


def _started(config_dir: Path, token: str, wait_s: float) -> Running:
    process = _spawn(config_dir)
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise BridgeError(
                f"the slot's bridge ended as it started (status {process.returncode})"
                + _log_said(config_dir)
            )
        state = slot_files.read_state(config_dir)
        if state is not None and state.pid == process.pid:
            found = _health(config_dir, state.port, process.pid, token)
            if found is not None:
                return _running(config_dir, state.port, process.pid)
        with contextlib.suppress(subprocess.TimeoutExpired):  # ends at once if it exits
            process.wait(timeout=0.05)
    process.terminate()  # never left running beside the next try's
    try:
        process.wait(timeout=STOP_WAIT_S)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=STOP_WAIT_S)
    raise BridgeError(
        f"the slot's bridge did not answer within {wait_s:.0f}s" + _log_said(config_dir)
    )


def stop(config_dir: Path) -> bool:
    """Stop the slot's bridge; whether none runs now. Asked over its own endpoint once it
    proved it is the slot's bridge (:func:`_proven`), else ended by pid (SIGTERM, then SIGKILL)
    when the process is provably the slot's bridge; never the token to a port that did not
    prove itself, never a signal to a process that may be another's."""
    config_dir = real(config_dir)
    state = slot_files.read_state(config_dir)
    token = slot_files.read_token(config_dir)
    if state is None or state.pid <= 0 or not alive(state.pid):
        return True
    ours = _bridge_of(state, config_dir)
    if ours is False or (ours is None and not _listening(state.port)):
        return True  # the pid is another program's: the slot's bridge is long gone
    proven = token is not None and _proven(state.port, state.pid, token)
    if proven and token is not None and _post(state.port, token, STOP_PATH) == 200:
        deadline = time.monotonic() + STOP_WAIT_S
        while not _gone(state.pid, config_dir) and time.monotonic() < deadline:
            _pause(0.05)
    if not _gone(state.pid, config_dir) and ours:
        _terminated(state.pid, config_dir)
    return _gone(state.pid, config_dir)


def _pause(seconds: float) -> None:
    time.sleep(seconds)


def _ours(pid: int, config_dir: Path) -> bool | None:
    """Whether process ``pid`` is this slot's bridge, by its command line; ``None`` where the
    system does not tell (Windows). A process whose command line cannot be read on a system
    that tells is another user's: not the bridge."""
    if sys.platform == "win32":
        return None
    found = procs.invocation(pid)
    if found is None:
        return False
    argv = found.argv
    return MODULE in argv and "serve" in argv and str(config_dir) in argv


def status(config_dir: Path) -> BridgeStatus:
    """What the slot's bridge is doing now, for the doctor: never the key or the token, and the
    token sent only to a bridge that proved itself first."""
    config_dir = real(config_dir)
    state = slot_files.read_state(config_dir)
    config = slot_files.read_config(config_dir)
    if state is None:
        return BridgeStatus("never" if config is None else "stopped")

    def said(kind: BridgeState, pid: int | None = None) -> BridgeStatus:
        return BridgeStatus(
            kind,
            port=state.port,
            pid=pid,
            started_at=state.started_at,
            last_error=state.last_error,
            last_error_at=state.last_error_at,
            last_ok_at=state.last_ok_at,
            full_at=state.full_at,
        )

    if state.pid <= 0 or not alive(state.pid):
        return said("stopped")
    ours = _bridge_of(state, config_dir)
    if ours is False or (ours is None and not _listening(state.port)):
        return said("stopped")
    token = slot_files.read_token(config_dir)
    found = _health(config_dir, state.port, state.pid, token) if token is not None else None
    if found is None or (found == FULL_ANSWER and ours is not True):
        return said("unresponsive", state.pid)
    return said("running", state.pid)  # full is running: busy, answering what it can


def forget(config_dir: Path) -> None:
    """At the slot's removal: stop its bridge and delete its bridge files (the token, state,
    config and log). The provider's key file is the provider's to delete."""
    stop(config_dir)
    slot_files.forget(config_dir)


def key_helper(config_dir: Path) -> str:
    """The slot's ``apiKeyHelper``: rlx's own command that makes sure the bridge runs and
    prints the local token. Claude Code runs it in a shell (Git Bash on Windows), so every
    path is POSIX-spelled and quoted."""
    python = shlex.quote(Path(sys.executable).as_posix())
    return f"{python} -E -P -m {MODULE} token {shlex.quote(config_dir.as_posix())}"


def settings_for(slot: BridgeSlot, running: Running) -> dict[str, Any]:
    """What the provider merges into the slot's ``settings.json``: the key helper and the base
    URL. The rest of the slot's env is the provider's: its model variables, and the key
    helper's interval (:data:`HELPER_TTL_MS`)."""
    from aisquare.core.agent_adapters import claude_provider

    return {
        claude_provider.KEY_HELPER: key_helper(slot.config_dir),
        "env": {claude_provider.BASE_URL_VAR: running.base_url},
    }


def settings_port(config_dir: Path, environ: Mapping[str, str] | None = None) -> int | None:
    """The bridge port Claude Code sends to on the slot: its base URL as the helper's
    environment has it (Claude Code hands its settings' env to the helper), else as the slot's
    ``settings.json`` says. ``None`` when neither names a loopback port."""
    from urllib.parse import urlsplit

    from aisquare.core import claude_accounts
    from aisquare.core.agent_adapters import claude_provider, get_adapter

    url = (os.environ if environ is None else environ).get(claude_provider.BASE_URL_VAR)
    if not url:
        settings = config_dir / get_adapter(claude_accounts.AGENT).settings_name
        try:
            found: Any = json.loads(settings.read_text(encoding="utf-8"))
            env = found.get("env") if isinstance(found, dict) else None
            url = env.get(claude_provider.BASE_URL_VAR) if isinstance(env, dict) else None
        except (OSError, ValueError, RecursionError):  # nested past Python's depth: unreadable
            url = None
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost") or not port:
        return None
    return port


def helper_token(
    config_dir: Path, environ: Mapping[str, str] | None = None
) -> tuple[int, str, str]:
    """The ``token`` command's (exit status, stdout, stderr). It fails closed: the token is
    printed only when the slot's own bridge answers (proved, :func:`_ensure`) on the very port
    Claude Code sends to (:func:`settings_port`). A bridge that will not start, or had to take
    another port than the settings name, gets a non-zero status, no token, and why on stderr:
    the agent is started again through rlx, which writes the new port."""
    config_dir = real(config_dir)
    config = slot_files.read_config(config_dir)
    if config is None or slot_files.read_token(config_dir) is None:
        return 1, "", "rlx: this slot has no bridge yet; start its agent through rlx\n"
    wanted = settings_port(config_dir, environ)
    if wanted is None:
        return 1, "", "rlx: this slot's settings name no bridge; start its agent through rlx\n"
    try:
        running = _ensure(config_dir, config, wait_s=START_WAIT_S)
    except BridgeError as exc:
        return 1, "", f"rlx: {exc}\n"
    token = slot_files.read_token(config_dir)
    if running.port != wanted or token is None:
        return (
            1,
            "",
            f"rlx: the slot's bridge now listens on port {running.port}, not the {wanted} its "
            "settings name; start its agent again through rlx\n",
        )
    return 0, token + "\n", ""
