"""The bridge's files in its slot, and the one rule that keeps secrets out of what it writes.

Every file lives in ``<slot>/bedrock-bridge/`` (:data:`FOLDER`, 0700), beside the slot's own
Claude Code files and never in rlx's home, so the bridge of a slot goes where its slot goes
(a home moved, a slot retired):

- ``config.json``: what the bridge serves, written by ``lifecycle.ensure_running`` from the
  provider's :class:`~aisquare.services.bedrock_bridge.lifecycle.BridgeSlot`: the AWS region,
  the inference profile and the path of the slot's Bedrock key file. Never the key itself,
  and no endpoint: where the key goes is the region's Bedrock endpoint alone
  (``upstream.endpoint_in_use``).
- ``token``: the random local token Claude Code sends (0600). Made new at every bridge start
  (:func:`renewed_token`), so one another program saw is never the slot's again; a running
  Claude Code gets one 401 from the new bridge, runs its key helper again and goes on.
  :func:`forget` deletes it with the slot.
- ``state.json``: what the running bridge says about itself (pid, port, when it started, the
  last error Bedrock answered with, redacted). The port is the one the next bridge of the
  slot binds again, so the base URL written into the slot's settings stays right.
- ``bridge.log``: one line a request (method, path, status, time, the upstream's status,
  what the stream held), capped, every character that does not print escaped; never a header
  or a body.
- ``lock``: held while a bridge is made sure of, so two launches on one slot start one.

**Secrets.** The slot's Bedrock key is read only by the bridge process, at each request
(:func:`read_key`), and is sent only to Bedrock. :func:`redacted` takes the key and the token
out of any text before it reaches a log, the state file or an error a person reads.
"""

from __future__ import annotations

import contextlib
import json
import os
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from aisquare.core import atomic, key_rule

FOLDER: Final = "bedrock-bridge"
CONFIG: Final = "config.json"
STATE: Final = "state.json"
TOKEN: Final = "token"
LOG: Final = "bridge.log"
LOCK: Final = "lock"

LOG_CAP_BYTES: Final = 256 * 1024
"""Past this the log is moved to ``bridge.log.1`` (one kept) and a new one begun."""

REDACTED: Final = "[redacted]"

TOKEN_BYTES: Final = 32
"""The local token's randomness: 32 bytes, URL-safe base64 (43 characters)."""


def folder(config_dir: Path) -> Path:
    """``<slot>/bedrock-bridge``: where every file of the slot's bridge is."""
    return config_dir / FOLDER


def made_folder(config_dir: Path) -> Path:
    """:func:`folder`, made owner-only (0700) if it is not there yet."""
    place = folder(config_dir)
    place.mkdir(mode=0o700, parents=False, exist_ok=True)
    if os.name != "nt":
        os.chmod(place, 0o700)
    return place


def _write_json(path: Path, data: dict[str, Any], *, owner_only: bool = True) -> None:
    atomic.write_replacing(
        path, json.dumps(data, indent=2) + "\n", keep_mode=False, owner_only=owner_only
    )
    if os.name != "nt":
        os.chmod(path, 0o600)


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        found: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return found if isinstance(found, dict) else None


# --- config ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Config:
    """What a slot's bridge serves (``config.json``)."""

    region: str
    profile: str
    key_path: Path
    idle_seconds: float

    def as_json(self) -> dict[str, Any]:
        return {
            "region": self.region,
            "profile": self.profile,
            "key_path": str(self.key_path),
            "idle_seconds": self.idle_seconds,
        }


def read_config(config_dir: Path) -> Config | None:
    """The slot's ``config.json``, or ``None`` when there is none or it is not one."""
    found = _read_json(folder(config_dir) / CONFIG)
    if found is None:
        return None
    region, profile = found.get("region"), found.get("profile")
    key_path, idle = found.get("key_path"), found.get("idle_seconds")
    if not all(isinstance(value, str) and value for value in (region, profile, key_path)):
        return None
    if not isinstance(idle, int | float) or isinstance(idle, bool) or idle <= 0:
        return None
    return Config(str(region), str(profile), Path(str(key_path)), float(idle))


def write_config(config_dir: Path, config: Config) -> bool:
    """Write the slot's ``config.json`` when it says something else; whether it was written."""
    if read_config(config_dir) == config:
        return False
    _write_json(made_folder(config_dir) / CONFIG, config.as_json())
    return True


# --- the local token ---------------------------------------------------------------------


def token_file(config_dir: Path) -> Path:
    return folder(config_dir) / TOKEN


def read_token(config_dir: Path) -> str | None:
    """The slot's local token, or ``None`` when there is none (or it is not one)."""
    try:
        text = token_file(config_dir).read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    if len(text) < 32 or any(ch.isspace() or not ch.isprintable() for ch in text):
        return None
    return text


def ensure_token(config_dir: Path) -> str:
    """The slot's local token, made (random, 0600) when it has none yet."""
    found = read_token(config_dir)
    if found is not None:
        return found
    return renewed_token(config_dir)


def renewed_token(config_dir: Path) -> str:
    """A new local token for the slot (random, 0600), in place of any it had: when its bridge
    had to take a new port, so no token a listener on the old one may have seen still works."""
    import secrets  # here, not at import: the ratchet keeps it off rlx's start

    token = secrets.token_urlsafe(TOKEN_BYTES)
    path = made_folder(config_dir) / TOKEN
    if not atomic.write_replacing(path, token + "\n", keep_mode=False, owner_only=True):
        path.unlink(missing_ok=True)
        raise OSError(f"{path} could not be made readable by its owner alone")
    if os.name != "nt":
        os.chmod(path, 0o600)
    return token


# --- the Bedrock key ---------------------------------------------------------------------


def cleaned_key(key: str) -> str | None:
    """``key`` stripped; ``None`` when it is not one key a request can carry, by the one
    rule every provider's key is held to (``core.key_rule``: empty, split by a space or a line
    break, or holding a character no key has). That module alone, not the provider's: the
    bridge process, which reads the key, loads nothing more of rlx for it."""
    key = key.strip()
    return None if key_rule.key_flaw(key) is not None else key


def read_key(key_path: Path) -> str | None:
    """The slot's Bedrock API key, stripped; ``None`` when its file is missing, empty or holds
    more than one word. The bridge process is its one reader, at each request (a re-key takes
    effect at once). What it returns goes into one ``Authorization`` header to Bedrock and
    nowhere else."""
    try:
        return cleaned_key(key_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return None


# --- state -------------------------------------------------------------------------------


@dataclass(frozen=True)
class State:
    """What a slot's bridge last said about itself (``state.json``)."""

    pid: int
    port: int
    started_at: float
    version: str
    last_error: str | None = None
    last_error_at: float | None = None
    last_ok_at: float | None = None
    """When Bedrock last answered well after :attr:`last_error`; ``None`` until it has."""
    proc_start: str = ""
    """The bridge process's start token (``core.procs.inspect``): a pid a reboot or a crash
    handed to another program has another one. ``""`` when the system did not tell."""
    full_at: float | None = None
    """When the bridge last turned connections away, every place it answers on taken (said at
    most once a minute); ``None`` until it has."""


def read_state(config_dir: Path) -> State | None:
    found = _read_json(folder(config_dir) / STATE)
    if found is None:
        return None
    pid, port = found.get("pid"), found.get("port")
    if not isinstance(pid, int) or not isinstance(port, int) or not 0 < port < 65536:
        return None
    error = found.get("last_error")

    def moment(name: str) -> float | None:
        value = found.get(name) if found is not None else None
        return (
            float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None
        )

    return State(
        pid=pid,
        port=port,
        started_at=moment("started_at") or 0.0,
        version=str(found.get("version") or ""),
        last_error=error if isinstance(error, str) else None,
        last_error_at=moment("last_error_at"),
        last_ok_at=moment("last_ok_at"),
        proc_start=str(found.get("proc_start") or ""),
        full_at=moment("full_at"),
    )


def write_state(config_dir: Path, state: State) -> None:
    _write_json(
        made_folder(config_dir) / STATE,
        {
            "pid": state.pid,
            "port": state.port,
            "started_at": state.started_at,
            "version": state.version,
            "last_error": state.last_error,
            "last_error_at": state.last_error_at,
            "last_ok_at": state.last_ok_at,
            "proc_start": state.proc_start,
            "full_at": state.full_at,
        },
    )


# --- secrets out of text -----------------------------------------------------------------


def redacted(text: str, secrets_: Iterable[str | None]) -> str:
    """``text`` with every one of ``secrets_`` in it replaced by :data:`REDACTED`: for any line
    the bridge logs, keeps in its state or puts in an error."""
    for secret in secrets_:
        if secret and len(secret) >= 8:
            text = text.replace(secret, REDACTED)
    return text


# --- the log -----------------------------------------------------------------------------


def log_line(config_dir: Path, line: str) -> None:
    """Append one line to the bridge's log, owner-only, moved aside past
    :data:`LOG_CAP_BYTES`. A log that cannot be written is no failure of the request."""
    path = folder(config_dir) / LOG
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    line = printable(line)
    try:
        if path.exists() and path.stat().st_size > LOG_CAP_BYTES:
            os.replace(path, path.with_name(LOG + ".1"))
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(f"{stamp} {line}\n")
    except OSError:
        pass


def printable(text: str) -> str:
    """``text`` with every character that does not print escaped (``\\x1b``, ``\\n``): a
    request's path or a header's value written into the log can neither split a line nor
    reach a terminal that shows the log as a control sequence."""
    if text.isprintable():
        return text
    return "".join(ch if ch.isprintable() else ascii(ch)[1:-1] for ch in text)


def log_tail(config_dir: Path, lines: int = 5) -> list[str]:
    try:
        text = (folder(config_dir) / LOG).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return text.splitlines()[-lines:]


def forget(config_dir: Path) -> None:
    """Delete the slot's bridge files (token, state, config, log); the slot's key file is the
    provider's and stays."""
    place = folder(config_dir)
    for name in (TOKEN, STATE, CONFIG, LOG, LOG + ".1", LOCK):
        with contextlib.suppress(FileNotFoundError):
            (place / name).unlink()
    with contextlib.suppress(OSError):
        place.rmdir()
