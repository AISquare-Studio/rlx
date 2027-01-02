"""opencode's message door: a message left in the launch's own folder, taken by rlx's plugin.

Typing into opencode is not safe: with a permission question open, a pasted line is dropped and
the Enter after it approves the command (2.7.0, seen). Its plugin puts a message into the running
session instead; the window shows it, and a half-written draft stays as it is.

While its session is given up for another the door is shut (:meth:`OpencodeDoor.shut`), by a
lock that ends with the process that holds it.

One folder a session, the user's alone, under ``run/doors``. rlx writes ``<id>.json`` there, whole
or not at all; the plugin takes it by renaming it to ``<id>.taken`` and answers in ``<id>.done``.
rlx takes back a message nobody took by renaming it too, so exactly one of the two has it: it
was sent, or it was not. One taken and not answered yet is sent: opencode takes a prompt once
rlx's words for it are there, and one it then refuses is said on the agent's row. Only one that is
gone without an answer is a ``maybe``, or a ``no`` where a new launch cleared the folder.

A launch's first message lies there before its window opens (:func:`leave_first`). On opencode's
command line it would run whether the plugin is there or not, and the plugin holds the check of
every command.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from aisquare.core import locking, paths
from aisquare.core.agent_adapters import opencode_sessions
from aisquare.core.agent_adapters.types import DoorAnswer, DoorPlace, Waiting

POLL = 0.05
ANSWER_GRACE = 2.0
"""How much longer a message already taken may take to be answered."""
TAKEN_SECONDS = 25.0
"""How long opencode may take to have a message its plugin took: rlx's own words for it come first,
from a hook of 20 seconds at most."""
TAKEN_GRACE = 5.0
"""How long :meth:`OpencodeDoor.waiting` waits for that."""
SHUT_SECONDS = 10.0
"""How long :meth:`OpencodeDoor.shut` waits for a message on its way, longer than one takes."""
_LOCK = "lock"
_FIRST = "-first.json"
_LEFT = (".json", ".taken", ".done", ".part", ".back", ".server")


def root() -> Path:
    return paths.run_dir() / "doors"


def folder(native_id: str) -> Path:
    return root() / native_id


def open_door(native_id: str) -> tuple[Path, str]:
    """The folder for a launch of ``native_id`` and the key each of its messages carries, a new
    one for each launch: a message left for an earlier one is removed here. The earlier one may
    be ending still, and its plugin leaves what has another key alone."""
    at = folder(native_id)
    at.mkdir(mode=0o700, parents=True, exist_ok=True)
    at.chmod(0o700)
    for left in at.iterdir():
        if left.suffix in _LEFT:
            left.unlink(missing_ok=True)
    key = os.urandom(16).hex()
    _write(at / "key", key)
    return at, key


def leave_first(at: Path, key: str, text: str, *, spawned: bool) -> None:
    """Leave ``text`` for the launch ``at`` was opened for, whose plugin begins its session with
    it: a spawn's (``spawned``), or what a person gave a launch of their own. One nobody takes is
    gone with the next launch's :func:`open_door`."""
    does = "spawned" if spawned else "first"
    _write(at / f"{time.time_ns()}{_FIRST}", json.dumps({"key": key, "do": does, "text": text}))


def _write(path: Path, text: str) -> None:
    part = path.with_name(f"{path.name}.part")
    part.unlink(missing_ok=True)
    with open(part, "x", encoding="utf-8", opener=_private) as out:
        out.write(text)
    part.replace(path)


def _private(path: str, flags: int) -> int:
    return os.open(path, flags, 0o600)


class OpencodeDoor:
    """:class:`~aisquare.core.agent_adapters.types.MessageDoor`."""

    def root(self) -> Path:
        return root()

    def send(self, place: DoorPlace, text: str, *, wait: float) -> DoorAnswer:
        return self._hand_in(place, {"text": text}, wait)

    def interrupt(self, place: DoorPlace, *, wait: float) -> DoorAnswer:
        """End the turn that runs, as Esc does, so that it is over in opencode's record too. (A
        window's own server never runs an unfinished one again; opencode's shared one does,
        2.7.0, ``server/src/process.ts``.)"""
        return self._hand(place, {"do": "interrupt"}, wait)

    def compact(self, place: DoorPlace, keep: str, *, wait: float) -> DoorAnswer:
        """opencode's own ``/compact``, which takes no words of its own: ``keep`` goes with the
        summary's request (``opencode_plugin/index.js``)."""
        return self._hand_in(place, {"do": "compact", "keep": keep}, wait)

    def waiting(self, place: DoorPlace) -> Waiting:
        """One that the plugin took and opencode does not have yet lies in the launch's folder
        alone, which the next launch clears. So does the launch's first one."""
        at = folder(place.native_id)
        held = _taken(at)
        deadline = time.monotonic() + TAKEN_GRACE
        while any(age < TAKEN_SECONDS for age, _ in held) and time.monotonic() < deadline:
            time.sleep(POLL)
            held = _taken(at)
        kept = opencode_sessions.waiting(Path(place.home), place.native_id) if place.home else ()
        return Waiting(kept, tuple(text for _, text in held if text not in kept))

    @contextmanager
    def shut(self, place: DoorPlace) -> Iterator[None]:
        at = folder(place.native_id)
        if not at.is_dir():
            yield  # no launch ever opened it
            return
        lock = locking.open_lock_file(at / _LOCK, mode=0o600)
        try:
            locking.acquire(lock, wait_s=SHUT_SECONDS)
            yield
        finally:
            os.close(lock)

    def _hand_in(self, place: DoorPlace, message: dict[str, Any], wait: float) -> DoorAnswer:
        """:meth:`_hand`, beside others that do, while the door is not :meth:`shut`."""
        try:
            lock = locking.open_lock_file(folder(place.native_id) / _LOCK, mode=0o600)
        except OSError:
            return self._hand(place, message, wait)  # which says that there is no door
        try:
            locking.acquire(lock, wait_s=0, shared=True)
            return self._hand(place, message, wait)
        except TimeoutError:
            return DoorAnswer("no", "it is being moved or started again just now")
        finally:
            os.close(lock)

    def _hand(self, place: DoorPlace, message: dict[str, Any], wait: float) -> DoorAnswer:
        at = folder(place.native_id)
        name = f"{time.time_ns()}-{os.urandom(4).hex()}"
        left, taken, done = (at / f"{name}.{end}" for end in ("json", "taken", "done"))
        listens = round((wait + ANSWER_GRACE) * 1000)
        try:
            key = (at / "key").read_text(encoding="utf-8")
            _write(left, json.dumps({"key": key, "wait": listens, **message}))
        except OSError:
            return DoorAnswer("no", "rlx's plugin is not running in its window")
        answer = _await(done, wait)
        if answer is None:
            back = at / f"{name}.back"
            try:
                left.rename(back)
            except OSError:  # taken just now, or being answered
                answer = _await(done, ANSWER_GRACE)
            else:
                back.unlink(missing_ok=True)
                return DoorAnswer("no", f"rlx's plugin did not take it in {wait:g} seconds")
        if answer is None and taken.exists():
            return DoorAnswer("yes")  # opencode takes its time: rlx's own words come first
        if answer is None and _key(at) != key:
            return DoorAnswer("no", "opencode was started again on its session just then")
        if answer is None:
            return DoorAnswer("maybe", "rlx's plugin took it and gave no answer")
        done.unlink(missing_ok=True)
        if answer.get("ok") is True:
            return DoorAnswer("yes")
        return DoorAnswer("no", f"opencode refused it: {answer.get('why') or 'no reason given'}")


def _key(at: Path) -> str | None:
    try:
        return (at / "key").read_text(encoding="utf-8")
    except OSError:
        return None


def _taken(at: Path) -> list[tuple[float, str]]:
    """The messages the plugin took from ``at`` and has not answered, and the launch's first one
    (:func:`leave_first`), taken or not, oldest first: how many seconds ago each was left there,
    and its text."""
    key, found = _key(at), []
    for file in sorted((*at.glob("*.taken"), *at.glob(f"*{_FIRST}"))):
        try:
            message = json.loads(file.read_text(encoding="utf-8"))
            if message["key"] == key and "text" in message:
                left = int(file.name.partition("-")[0]) / 1e9
                found.append((time.time() - left, str(message["text"])))
        except (OSError, ValueError, KeyError, TypeError):
            continue  # answered just now, or none of rlx's
    return found


def _await(done: Path, seconds: float) -> dict[str, Any] | None:
    deadline = time.monotonic() + seconds
    while True:
        try:
            answer = json.loads(done.read_text(encoding="utf-8"))
            return answer if isinstance(answer, dict) else {}
        except OSError:
            pass
        except ValueError:
            return {}
        if time.monotonic() >= deadline:
            return None
        time.sleep(POLL)


DOOR = OpencodeDoor()
