"""The native Kimi kit's hook tap (``tests/kimi_hook_tap.py``): a hook through it is the hook it
was, rlx still knows it for its own, and a held event runs only once its turn's end has.

The told-command case of ``tests/test_kimi_native.py`` holds its refusal's ``PermissionResult``
back until its turn's ``Stop`` has run (#117 part 2's order, forced): that check is only as good
as the hold. Each run here is ``aisquare --version`` behind the tap, as Kimi Code would start a
hook, with a hook's payload on its stdin; none runs ``kimi``.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import time
from pathlib import Path
from typing import Any

from aisquare.core import agents, selfcli
from aisquare.core.agent_adapters import get_adapter
from aisquare.core.agent_adapters.types import hook_args
from tests import kimi_hook_tap

PROGRAM = selfcli.argv_for([])


def _tapped(log: Path, payload: dict[str, Any], *argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*kimi_hook_tap.command(log, PROGRAM), *argv],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )


def _hook(event: str, turn: int | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"hook_event_name": event, "session_id": "session_1", "cwd": "/w"}
    if turn is not None:
        payload["turn_id"] = turn
    return payload


def _phases(log: Path) -> list[tuple[str, str, int | None]]:
    return [
        (line["phase"], line["hook_event_name"], line.get("turn_id"))
        for line in kimi_hook_tap.read(log)
    ]


def _soon(log: Path, phase: str, seconds: float = 30) -> dict[str, Any] | None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        found = next((line for line in kimi_hook_tap.read(log) if line["phase"] == phase), None)
        if found is not None:
            return found
        time.sleep(0.1)
    return None


def test_a_tapped_hook_command_is_still_rlxs_own(tmp_path: Path) -> None:
    """``connect`` and ``disconnect`` know the kit's hooks for rlx's, as ``install_hooks``
    writes them: ``<tapped> hook <its argv>``."""
    kimi = get_adapter("kimi")
    tapped = shlex.join(kimi_hook_tap.command(tmp_path / "hooks.jsonl", PROGRAM))
    for hook in kimi.capabilities.hooks:
        argv = " ".join(shlex.quote(arg) for arg in hook_args(kimi, hook, tmp_path))
        command = f"{tapped} hook {argv}"
        assert agents._is_aisquare_hook_command(command), command


def test_a_tapped_hook_runs_as_it_was_and_is_written_as_it_begins_and_ends(
    tmp_path: Path,
) -> None:
    log = tmp_path / "hooks.jsonl"

    ran = _tapped(log, {**_hook("Stop", 3), "decision": "approved"}, "--version")
    refused = _tapped(log, _hook("Interrupt", 4), "--no-such-option")

    assert (ran.returncode, ran.stdout.split()[:1]) == (0, ["rlx"]), ran.stderr
    assert refused.returncode == 2, refused.stderr
    assert _phases(log) == [
        ("began", "Stop", 3),
        ("ended", "Stop", 3),
        ("began", "Interrupt", 4),
        ("ended", "Interrupt", 4),
    ]
    lines = kimi_hook_tap.read(log)
    assert [line.get("exit") for line in lines] == [None, 0, None, 2]
    assert lines[0]["decision"] == "approved" and lines[0]["session_id"] == "session_1"


def test_a_held_event_returns_at_once_and_runs_after_its_own_turns_end(tmp_path: Path) -> None:
    log = tmp_path / "hooks.jsonl"
    kimi_hook_tap.hold(log, "PermissionResult", ("Interrupt", "Stop"))

    started = time.monotonic()
    held = _tapped(log, {**_hook("PermissionResult", 5), "decision": "rejected"}, "--version")
    assert held.returncode == 0 and held.stdout == "", held.stderr
    assert time.monotonic() - started < 20, "returned to Kimi Code at once"
    assert _phases(log) == [("held", "PermissionResult", 5)]

    _tapped(log, _hook("Stop", 4), "--version")  # another turn's end
    time.sleep(1)
    assert _soon(log, "released", 0) is None, _phases(log)

    _tapped(log, _hook("Stop", 5), "--version")
    released = _soon(log, "released")
    assert released is not None and released["ended"] is True, _phases(log)
    deadline = time.monotonic() + 30
    while _phases(log)[-1][0] != "ended" and time.monotonic() < deadline:
        time.sleep(0.1)
    kimi_hook_tap.release(log)

    assert _phases(log) == [
        ("held", "PermissionResult", 5),
        ("began", "Stop", 4),
        ("ended", "Stop", 4),
        ("began", "Stop", 5),
        ("ended", "Stop", 5),
        ("released", "PermissionResult", 5),
        ("began", "PermissionResult", 5),
        ("ended", "PermissionResult", 5),
    ]
    copy = [line["pid"] for line in kimi_hook_tap.read(log)][-3:]
    assert len(set(copy)) == 1, "the detached copy runs it"
    assert not Path(f"{log}.hold").exists()


def test_with_no_hold_asked_nothing_is_held(tmp_path: Path) -> None:
    log = tmp_path / "hooks.jsonl"
    kimi_hook_tap.hold(log, "PermissionRequest", ("Stop",))

    _tapped(log, _hook("PermissionResult", 1), "--version")
    kimi_hook_tap.release(log)
    _tapped(log, _hook("PermissionRequest", 1), "--version")

    assert [phase for phase, _event, _turn in _phases(log)] == ["began", "ended"] * 2
