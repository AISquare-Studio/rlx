"""An opencode session under a new name: a fork, and the move to another account.

An account of rlx's is a database, and a session is in one of them. opencode's ``session export``
and ``session import`` carry one over with all it said, in half a second each (2.7.0, seen). rlx
gives the copy new ids all through, for a fork on the same account as for a move to another:

- an import of a session the account already has says ``Session already exists``, exits 0 and
  leaves the old one (seen): moved away and back, an agent would go on from where it first left;
- nothing is overwritten and nothing removed: the session it came from stays as it was.

**What the copy has**: every message that was finished, its folder the launch's own, and nothing
spent, as opencode's own fork starts. A reply still being written stays behind, as do subagents'
sessions and messages undone. A working session is not disturbed: only opencode's background
service takes up a turn it finds unfinished, and this starts none.

**Its journal** (:mod:`opencode_transcript`) starts with the other's records, each with ``was``, the
session it is of: shown as this one's past, and never counted again.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import tempfile
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from aisquare.core.agent_adapters import opencode_home, opencode_start
from aisquare.core.agent_adapters.opencode_transcript import JOURNALS, SESSION_ID

LIMIT = 60.0
"""Seconds one of the two commands may take."""
_COPIED = re.compile(r"_c[0-9a-f]{8}$")
_NOTHING = {"input": 0, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}}
_NOT_OURS = ("parentID", "fork", "revert", "outcome")
_SAID = frozenset({"prompt", "note", "context", "turn", "title", "undo"})


class NotCopied(ValueError):
    """The session was not copied, and why. The one it is of is as it was."""


def journal(home: Path, session: str) -> Path:
    return home / JOURNALS / f"{session}.jsonl"


def home_of(transcript: Path | None) -> Path | None:
    """The account whose session's journal ``transcript`` is, or ``None``."""
    if transcript is None or transcript.parent.name != JOURNALS:
        return None
    return transcript.parent.parent


_WAITING = (
    "SELECT type, payload FROM session_inbox WHERE session_id = ? "
    "AND type IN ('user', 'synthetic') ORDER BY enqueued_seq"
)
_WORKS_IN = "SELECT directory FROM session_v2 WHERE id = ?"
_LAST_IN = (
    "SELECT id FROM session_v2 WHERE directory = ? AND parent_id IS NULL "
    "AND time_archived IS NULL AND (fork_session_id IS NULL OR metadata IS NULL "
    "OR json_type(metadata, '$.\"$opencode_experimental_side\"') IS NOT 'true') "
    "ORDER BY time_updated DESC, id DESC LIMIT 1"
)
"""As opencode asks it (2.7.0): no subagent's, none put away, and no ``/btw`` beside another."""


def works_in(home: Path, session: str) -> Path | None:
    """The folder ``session`` of the account at ``home`` works in; ``None`` for one it does not
    have. ``ValueError`` for a database that would not say."""
    found = _held(home, _WORKS_IN, session)
    return Path(found) if found else None


def last_in(home: Path, folder: Path) -> str | None:
    """The account's newest session in ``folder`` itself, as opencode's ``--continue`` takes."""
    return _held(home, _LAST_IN, str(folder))


def waiting(home: Path, session: str) -> tuple[str, ...]:
    """What ``session`` took that its agent was not given yet, as opencode keeps it: a copy has
    none of it. The board's news that rlx puts beside a message or at a turn's end
    (``opencode_plugin/index.js``) is of it, since the board counts that as read; what opencode
    adds itself is not. What was attached to a message is named, and stays behind."""
    said = []
    for kind, held in _rows(home, _WAITING, session):
        try:
            message = json.loads(held)
            if kind == "synthetic" and message["metadata"]["rlx"] not in ("context", "again"):
                continue
            attached = [one.get("name") or one.get("uri") for one in message.get("files") or ()]
            text = str(message["text"])
        except (ValueError, KeyError, TypeError, AttributeError):
            continue  # not as 2.7.0 keeps one
        with_it = ", ".join(str(name)[:200] for name in attached if name)
        said.append(f"{text}\n[attached to it: {with_it}]" if with_it else text)
    return tuple(said)


def _held(home: Path, asked: str, of: str) -> str | None:
    rows = _rows(home, asked, of)
    return str(rows[0][0]) if rows and rows[0][0] else None


def _rows(home: Path, asked: str, of: str) -> list[tuple[Any, ...]]:
    database = home / opencode_home.DATABASE
    if not database.is_file():
        return []
    try:
        uri = f"{database.absolute().as_uri()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=opencode_home.BUSY_SECONDS)) as held:
            return held.execute(asked, (of,)).fetchall()
    except sqlite3.Error as exc:
        if "no such table" in str(exc):
            return []  # opencode is only just making it
        raise ValueError(f"opencode's sessions in {database} cannot be read ({exc})") from exc


def copy(
    session: str,
    new: str,
    *,
    source: tuple[Path, Mapping[str, str]],
    target: tuple[Path, Mapping[str, str]],
    cwd: Path,
    binary: str,
) -> None:
    """Make ``new`` of ``session``: ``source`` and ``target`` are an account and the environment
    opencode runs in on it, ``cwd`` the folder the copy works in. Raises :class:`NotCopied`."""
    if not SESSION_ID.fullmatch(session):
        raise NotCopied(f"{session!r} is no session of opencode's")
    held = _run(binary, ["session", "export", session], source)
    try:
        told = renamed(json.loads(held.stdout), new, keeps_model=source[0] == target[0])
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise NotCopied(f"opencode's export of {session} is not one rlx knows ({exc!r})") from exc
    try:
        # In the account's own folder, the user's alone: a conversation is in no shared one.
        with tempfile.TemporaryDirectory(prefix="copying-", dir=target[0]) as folder:
            file = Path(folder) / "session.json"
            file.write_text(json.dumps(told), encoding="utf-8")
            taken = ["session", "import", str(file), "--directory", str(cwd)]
            said = _run(binary, taken, target)
        if new not in said.stdout:  # it exits 0 on one it did not take
            why = _why(said)
            raise NotCopied(f"opencode did not take the copy of {session}: {why}")
        carry_journal(session, new, source=source[0], target=target[0], cwd=cwd)
    except OSError as exc:
        raise NotCopied(f"the copy of {session} could not be written ({exc})") from exc


def renamed(told: Mapping[str, Any], new: str, *, keeps_model: bool) -> dict[str, Any]:
    """What ``session export`` said, as the session ``new``. A message's id keeps its order, and
    what a summary kept from (``keepID``) is the only other place one stands (2.7.0's own fork
    changes the same two). Another account may not have the model, which its launch sets."""
    info = {key: value for key, value in told["info"].items() if key not in _NOT_OURS}
    info.update(id=new, cost=0, tokens=_NOTHING)
    info["time"] = {key: at for key, at in info["time"].items() if key in ("created", "updated")}
    if not keeps_model:
        info.pop("model", None)
    mark = f"_c{uuid.uuid4().hex[:8]}"
    messages = list(_before_undone(told))
    ids = {each["id"]: f"{_COPIED.sub('', each['id'])}{mark}" for each in messages}
    return {"info": info, "messages": [_message(each, ids) for each in messages]}


def _before_undone(told: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
    """The messages but those an ``/undo`` hid, which are there until the next one is sent."""
    first = (told["info"].get("revert") or {}).get("messageID")
    for message in told["messages"]:
        if first is not None and message["id"] == first:
            return
        yield message


def _message(message: Mapping[str, Any], ids: Mapping[str, str]) -> dict[str, Any]:
    held = {**message, "id": ids[message["id"]]}
    metadata = held.get("metadata")
    if held.get("type") == "compaction" and isinstance(metadata, dict):
        gone = ("subagents", "background")  # the other session's, and still its own
        kept = {key: value for key, value in metadata.items() if key not in gone}
        if kept.get("keepID") in ids:
            kept["keepID"] = ids[kept["keepID"]]
        held["metadata"] = kept
    return held


def _run(
    binary: str, words: Sequence[str], account: tuple[Path, Mapping[str, str]]
) -> subprocess.CompletedProcess[str]:
    """The command, ended well, run in the account's own folder: no project's settings there."""
    home, env = account
    what = " ".join(words[:2])
    # A server of its own: the background one would take up the turns it finds unfinished.
    start = opencode_start.command(binary, ["--standalone", *words], folder=home)
    try:
        done = subprocess.run(
            start.argv,
            cwd=start.folder,
            env=dict(env),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=LIMIT,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise NotCopied(f"opencode's {what} took over {LIMIT:g} seconds") from exc
    except OSError as exc:
        raise NotCopied(f"opencode's {what} could not start ({exc.strerror or exc})") from exc
    if done.returncode != 0:
        why = _why(done) or f"it exited {done.returncode}"
        raise NotCopied(f"opencode's {what} failed: {why}")
    return done


def _why(done: subprocess.CompletedProcess[str]) -> str:
    """What opencode said, less the places in its own code it lists below."""
    rows = [row.strip() for row in (done.stderr or done.stdout).splitlines()]
    said = " ".join(row for row in rows if row and not row.startswith("at "))
    return said.removeprefix("Error: ")[-300:]


# --- the journal --------------------------------------------------------------------------------


def carry_journal(session: str, new: str, *, source: Path, target: Path, cwd: Path) -> None:
    """Begin ``new``'s journal with ``session``'s. One that cannot be read is no reason to stop:
    the agent has the conversation, and rlx's page begins where it goes on."""
    began = {"type": "open", "timestamp": _now(), "session": new, "cwd": str(cwd)}
    try:
        with open(journal(source, session), encoding="utf-8", errors="replace") as held:
            past = [{"was": session, **record} for record in settled(_records(held))]
    except OSError:
        past = []
    file = journal(target, new)
    file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(file, "x", encoding="utf-8", opener=_private) as out:
        for record in ({**began, "copied": session}, *past, {"type": "closed", "was": session}):
            whole = {"timestamp": _now(), **record}  # as the plugin writes one, without blanks
            out.write(json.dumps(whole, ensure_ascii=False, separators=(",", ":")) + "\n")


def settled(records: Iterator[dict[str, Any]]) -> list[dict[str, Any]]:
    """The records of what the copy holds: a reply being written is not in it, nor is a message
    not given to the agent yet."""
    held = list(records)
    last = max((at for at, one in enumerate(held) if one.get("type") == "step"), default=-1)
    kept = [one for at, one in enumerate(held) if at <= last or one.get("type") in _SAID]
    given = {one.get("id") for one in kept if one.get("type") in ("prompt", "note")}
    waits = ("queued", "unqueued")
    return [one for one in kept if one.get("type") not in waits or one.get("id") in given]


def _records(lines: Iterator[str] | Any) -> Iterator[dict[str, Any]]:
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue  # cut off as it was written
        if isinstance(record, dict):
            yield record


def _now() -> str:
    return datetime.now(tz=UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _private(path: str, flags: int) -> int:
    return os.open(path, flags, 0o600)
