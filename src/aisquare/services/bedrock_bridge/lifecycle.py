"""Who starts a slot's bridge, how Claude Code finds it, and how it comes back.

**One bridge per Amazon Ergo slot**, a detached process of rlx's own (``python -m
aisquare.services.bedrock_bridge serve <slot>``), in its own session (POSIX) or detached
from the console (Windows), so closing the pane or restarting the agent does not end it.
A slot's own key and region stay with its own process; a slot removed takes its bridge with
it.

**Who starts it.** :func:`ensure_running`, which the provider calls at every launch onto an
Ergo slot (the fleet's spawn, restart and switch, and a plain session rlx starts), before
Claude Code starts; and the slot's ``apiKeyHelper`` (:func:`key_helper`), which Claude Code
runs at its start and again every :data:`HELPER_TTL_MS`: it makes sure the bridge runs and
prints the local token. So a bridge that ended (idle, or killed) is back by Claude Code's
next helper call, and a plain ``claude`` on the slot finds one too. Two at once on one slot
start one (the slot's ``lock``).

**How Claude Code finds it.** Its base URL, ``http://127.0.0.1:<port>``, in the slot's
settings (:func:`settings_for`). The port is the slot's own: each bridge binds again the one
its last had, so the URL stays right across restarts; only when another program holds it does
a new one come, and :func:`ensure_running` returns the new URL for the settings.

**The token** is random, made once per slot, 0600 in the slot, and kept across restarts, so a
running Claude Code keeps working when its bridge comes back. Claude Code sends a key
helper's output both as its API key header and as ``Authorization: Bearer``; a request
without it is refused.

**The Bedrock key** is the provider's 0600 file in the slot. Only the bridge process reads it,
per request; it is in no argv, no environment, no settings file and no log.

**When it ends.** After :data:`IDLE_SECONDS` with no request, at :func:`stop`, or when the
slot's bridge files are gone (:func:`forget`, at the slot's removal).
"""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

from aisquare.core import locking, procs
from aisquare.services.bedrock_bridge import converse, slot_files, upstream

MODULE: Final = "aisquare.services.bedrock_bridge"
IDLE_SECONDS: Final = 30 * 60
HELPER_TTL_MS: Final = 60_000
"""How often Claude Code should run the slot's key helper, and so how soon a bridge that ended
is started again: a minute (Claude Code's default is five). The provider sets it in the slot's
settings env with the rest of Claude Code's variables."""
START_WAIT_S: Final = 15.0
LOCK_WAIT_S: Final = 20.0
HEALTH_TIMEOUT_S: Final = 3.0
STOP_WAIT_S: Final = 10.0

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

    @property
    def base_url(self) -> str | None:
        return f"http://127.0.0.1:{self.port}" if self.port else None


def endpoint_for(region: str) -> str:
    """Where the slot's requests go: Bedrock's runtime endpoint for ``region``. The tests
    point it at their fake Bedrock on loopback (the only other place a key may go)."""
    return upstream.endpoint_for(region)


def _config(slot: BridgeSlot) -> slot_files.Config:
    if not upstream.REGION.match(slot.region):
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
        endpoint=endpoint_for(slot.region),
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
    config_dir = real(config_dir)
    try:
        place = slot_files.made_folder(config_dir)
        with locking.holding(place / slot_files.LOCK, wait_s=LOCK_WAIT_S, mode=0o600):
            slot_files.write_config(config_dir, config)
            token = slot_files.ensure_token(config_dir)
            found = _answering(config_dir, token)
            if found is not None:
                return found
            return _started(config_dir, token, wait_s)
    except TimeoutError:
        raise BridgeError("another start of this slot's bridge did not finish in time") from None
    except BridgeError:
        raise
    except OSError as exc:
        raise BridgeError(
            f"the slot's bridge could not be started ({type(exc).__name__})"
        ) from None


def _get(port: int, token: str, path: str) -> dict[str, Any] | None:
    import http.client

    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=HEALTH_TIMEOUT_S)
    try:
        connection.request("GET", path, headers={"Authorization": f"Bearer {token}"})
        response = connection.getresponse()
        body = response.read()
        if response.status != 200:
            return None
        found: Any = json.loads(body)
        return found if isinstance(found, dict) else None
    except (OSError, http.client.HTTPException, ValueError):
        return None
    finally:
        connection.close()


def _post(port: int, token: str, path: str) -> bool:
    import http.client

    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=HEALTH_TIMEOUT_S)
    try:
        headers = {"Authorization": f"Bearer {token}", "content-type": "application/json"}
        connection.request("POST", path, body=b"{}", headers=headers)
        return connection.getresponse().status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def _health(config_dir: Path, port: int, token: str) -> dict[str, Any] | None:
    found = _get(port, token, "/_bridge/health")
    if found is None or found.get("slot") != str(config_dir):
        return None
    return found


def _answering(config_dir: Path, token: str) -> Running | None:
    """The slot's bridge when the one its state names is alive and answers as this slot's."""
    state = slot_files.read_state(config_dir)
    if state is None or state.pid <= 0 or not alive(state.pid):
        return None
    found = _health(config_dir, state.port, token)
    if found is None or found.get("pid") != state.pid:
        return None
    return Running(_base_url(state.port), slot_files.token_file(config_dir), state.port, state.pid)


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


def _started(config_dir: Path, token: str, wait_s: float) -> Running:
    process = _spawn(config_dir)
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if process.poll() is not None:
            tail = slot_files.log_tail(config_dir, 3)
            said = f": {tail[-1]}" if tail else ""
            raise BridgeError(
                f"the slot's bridge ended as it started (status {process.returncode}){said}"
            )
        state = slot_files.read_state(config_dir)
        if state is not None and state.pid == process.pid:
            found = _health(config_dir, state.port, token)
            if found is not None and found.get("pid") == process.pid:
                return Running(
                    _base_url(state.port),
                    slot_files.token_file(config_dir),
                    state.port,
                    process.pid,
                )
        with contextlib.suppress(subprocess.TimeoutExpired):  # ends at once if it exits
            process.wait(timeout=0.05)
    raise BridgeError(f"the slot's bridge did not answer within {wait_s:.0f}s")


def stop(config_dir: Path) -> bool:
    """Stop the slot's bridge; whether one was running. Asked to stop over its own endpoint
    (with the token); a bridge that no longer answers is ended by pid only when the process
    is provably the slot's bridge."""
    config_dir = real(config_dir)
    state = slot_files.read_state(config_dir)
    token = slot_files.read_token(config_dir)
    if state is None or state.pid <= 0 or not alive(state.pid):
        return False
    asked = token is not None and _post(state.port, token, "/_bridge/stop")
    if not asked and _ours(state.pid, config_dir):
        try:
            import signal

            os.kill(state.pid, signal.SIGTERM)
            asked = True
        except OSError:
            return False
    if not asked:
        return False
    deadline = time.monotonic() + STOP_WAIT_S
    while alive(state.pid) and time.monotonic() < deadline:
        _pause(0.05)
    return True


def _pause(seconds: float) -> None:
    time.sleep(seconds)


def _ours(pid: int, config_dir: Path) -> bool:
    found = procs.invocation(pid)
    if found is None:
        return False
    argv = found.argv
    return MODULE in argv and "serve" in argv and str(config_dir) in argv


def status(config_dir: Path) -> BridgeStatus:
    """What the slot's bridge is doing now, for the doctor: never the key or the token."""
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
        )

    if state.pid <= 0 or not alive(state.pid):
        return said("stopped")
    token = slot_files.read_token(config_dir)
    found = _health(config_dir, state.port, token) if token is not None else None
    if found is None or found.get("pid") != state.pid:
        return said("unresponsive", state.pid)
    return said("running", state.pid)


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


def helper_token(config_dir: Path) -> tuple[int, str, str]:
    """The ``token`` command's (exit status, stdout, stderr): the bridge made sure of with
    the slot's config as it is, then the token. A bridge that will not start still gets the
    token printed (Claude Code then says it cannot connect), and why on stderr."""
    config_dir = real(config_dir)
    config = slot_files.read_config(config_dir)
    token = slot_files.read_token(config_dir)
    if config is None or token is None:
        return 1, "", "rlx: this slot has no bridge yet; start its agent through rlx\n"
    try:
        _ensure(config_dir, config, wait_s=START_WAIT_S)
    except BridgeError as exc:
        return 0, token + "\n", f"rlx: {exc}\n"
    return 0, token + "\n", ""
