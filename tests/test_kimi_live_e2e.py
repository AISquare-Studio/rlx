"""The fleet on a real Kimi Code-backed Claude Code slot, end to end (task #94, KIMI A3).

Opt-in and live. On a machine whose owner wrote a Kimi Code Console key to
``~/.config/rlx-dev/kimi-code.key`` (:data:`KEY_FILE`, mode 0600):

    AISQUARE_TEST_KIMI=1 pytest -n 0 tests/test_kimi_live_e2e.py

Skipped without either. It spends Kimi Code membership quota: two short prompts, one tool
call and a ``/status``, no more. ``AISQUARE_TEST_KIMI_REGION=global|china`` names the region;
without it the slot's creation finds it, as ``rlx accounts add --kimi`` does.

The round trip is ``tests/test_claude_native_kimi_fleet.py``'s (:func:`round_trip`: spawn,
board join, a tool call, stop, restart on the same session id, ``/status`` naming Kimi's
base URL, tell), with Kimi itself where every Claude leg of CI has the loopback stub. It is
not one of the native modules CI runs (``tests/run_claude_native.py`` fails a module that
skips), so it sits beside them, let run the real ``claude`` and reach Kimi by name
(``tests/conftest.py``'s ``LIVE_PROVIDER_FILES``).

The key is read by path, held in memory only to hand to the slot's creation, and never
printed: what is checked is read from the screen, the transcript and the store, and none of
them holds it (the slot's ``apiKeyHelper`` reads its own 0600 copy).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from tests.test_claude_native_kimi_fleet import LIVE_FIRST, LIVE_TOLD, fleet_kit, round_trip

KEY_FILE = Path("~/.config/rlx-dev/kimi-code.key").expanduser()
"""The owner's dev key, read by path only."""
OPT_IN = "AISQUARE_TEST_KIMI"

pytestmark = pytest.mark.skipif(
    os.environ.get(OPT_IN) != "1" or not KEY_FILE.is_file(),
    reason=f"opt-in live Kimi Code test: {OPT_IN}=1 and {KEY_FILE} (spends Kimi quota)",
)


def test_a_real_kimi_slot_spawns_joins_runs_a_tool_stops_and_resumes_its_session(
    real_agent_binaries: None,
    keychain_fake_for_children: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = KEY_FILE.read_text(encoding="utf-8").strip()
    region = os.environ.get("AISQUARE_TEST_KIMI_REGION")
    with fleet_kit(key, monkeypatch, region) as live:
        assert round_trip(live, LIVE_FIRST, LIVE_TOLD)
