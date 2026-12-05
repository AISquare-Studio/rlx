"""The native Kimi kit's hook tap (``tests/test_kimi_native.py``'s ``kimi_kit``).

Kimi Code 2.9.0 runs most of its hooks fire-and-forget and keeps no record of them, so when a
native test's wait ran out the board's state was all it could say. The kit installs Kimi's hooks
as ``<python> -P tests/kimi_hook_tap.py <log> -m aisquare hook …`` (still rlx's own to
``agents``: ``-m aisquare hook <event>`` ends it). Each run is two JSON lines of ``<log>``: one
as it begins (its event, session, turn, decision or reason) and one as it ends (how it exited),
and between them ``aisquare`` runs in this same process with the hook's own argv, stdin, stdout
and exit: the hook is unchanged, and the wait's message can name the last ones that ran.

A test may hold one event back (:func:`hold`, ``<log>.hold``). Its run then returns to Kimi Code
at once, and a detached copy, out of reach of Kimi Code's hook timeout, runs it once a hook of
``until``, of the same session and turn, has ended (or after :data:`HOLD_SECONDS`): the order
#117 part 2 orders (``agent_events._turn_over``), forced.
"""

from __future__ import annotations

import io
import json
import os
import re
import runpy
import subprocess
import sys
import time
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

HELD = "--held"
"""The detached copy's flag, after ``<log>``."""
HOLD_SECONDS = 30.0
"""How long a held run waits for its turn's end before it runs anyway (its log says so)."""
_FIELDS = ("hook_event_name", "session_id", "agent_id", "turn_id", "decision", "reason")
_JOURNAL_PARTS = re.compile(r"[\\/]")


def command(log: Path, program: Sequence[str]) -> list[str]:
    """``program`` (``<python> -P -m aisquare``) with the tap before ``-m``: what the kit's
    ``agents._aisquare_command`` gives ``install_hooks``."""
    assert list(program[-2:]) == ["-m", "aisquare"], program
    return [*program[:-2], str(Path(__file__).resolve()), str(log), "-m", "aisquare"]


def hold(log: Path, event: str, until: Iterable[str]) -> None:
    """Hold each ``event`` from now on until a hook of ``until`` of its turn has ended."""
    Path(f"{log}.hold").write_text(json.dumps({"event": event, "until": list(until)}), "utf-8")


def release(log: Path) -> None:
    Path(f"{log}.hold").unlink(missing_ok=True)


def read(log: Path) -> list[dict[str, Any]]:
    """Every line of ``log``, in the order written."""
    try:
        text = log.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _fields(payload: bytes) -> dict[str, Any]:
    try:
        data = json.loads(payload or b"{}")
    except ValueError:
        return {"payload": "not JSON"}
    if not isinstance(data, dict):
        return {"payload": type(data).__name__}
    fields = {key: data[key] for key in _FIELDS if data.get(key) is not None}
    journal = data.get("transcript_path")
    if isinstance(journal, str) and _JOURNAL_PARTS.split(journal)[-3:-2] == ["agents"]:
        # A Stop names no agent_id: its agent is its journal's folder, agents/<agent>/ (#117).
        fields["journal_agent"] = _JOURNAL_PARTS.split(journal)[-2]
    return fields


def _write(log: Path, phase: str, fields: dict[str, Any], **more: Any) -> None:
    line = json.dumps({"at": time.time(), "phase": phase, "pid": os.getpid(), **fields, **more})
    handle = os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(handle, (line + "\n").encode())  # one append of one line: lines stay whole
    finally:
        os.close(handle)


def _held_for(log: Path, fields: dict[str, Any]) -> list[str] | None:
    try:
        asked = json.loads(Path(f"{log}.hold").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None
    if asked.get("event") != fields.get("hook_event_name"):
        return None
    return [str(event) for event in asked.get("until", ())]


def _ended(log: Path, fields: dict[str, Any], until: list[str]) -> bool:
    return any(
        line.get("phase") == "ended"
        and line.get("hook_event_name") in until
        and line.get("session_id") == fields.get("session_id")
        and line.get("turn_id") == fields.get("turn_id")
        for line in read(log)
    )


def _aisquare(argv: list[str], payload: bytes) -> int:
    """``python -m aisquare <argv>`` in this process, ``payload`` its stdin; its exit status."""
    sys.argv = ["aisquare", *argv]
    sys.stdin = io.TextIOWrapper(io.BytesIO(payload), encoding="utf-8")
    try:
        runpy.run_module("aisquare", run_name="__main__", alter_sys=True)
    except SystemExit as stopped:
        if stopped.code is None or isinstance(stopped.code, int):
            return stopped.code or 0
        print(stopped.code, file=sys.stderr)
        return 1
    finally:
        sys.stdout.flush()
    return 0


def main(argv: list[str]) -> int:
    log, rest = Path(argv[0]), argv[1:]
    held = rest[:1] == [HELD]
    if held:
        rest = rest[1:]
    assert rest[:2] == ["-m", "aisquare"], rest
    payload = sys.stdin.buffer.read()
    fields = _fields(payload)
    if held:
        until = _held_for(log, fields) or []
        deadline = time.monotonic() + HOLD_SECONDS
        while not _ended(log, fields, until) and time.monotonic() < deadline:
            time.sleep(0.1)
        if not log.parent.is_dir():
            return 0  # the kit is gone: its home with it, nothing to run against
        _write(log, "released", fields, ended=_ended(log, fields, until))
    elif (awaited := _held_for(log, fields)) is not None:
        copy = subprocess.Popen(
            [sys.executable, "-P", __file__, str(log), HELD, *rest],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        assert copy.stdin is not None
        copy.stdin.write(payload)
        copy.stdin.close()
        _write(log, "held", fields, until=awaited, copy=copy.pid)
        return 0
    _write(log, "began", fields)
    status = 1
    try:
        status = _aisquare(rest[2:], payload)
    finally:
        _write(log, "ended", fields, exit=status)
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
