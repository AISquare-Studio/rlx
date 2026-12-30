"""The knock-outs of the native Kimi end-to-end scenario (#122, ``tests/test_kimi_native_e2e.py``).

``AISQUARE_KIMI_E2E_KNOCK_OUT=<step>`` names one of :data:`KNOCK_OUTS`: the product piece that
step stands on, broken. The scenario breaks it in its own process, and puts this folder first on
``PYTHONPATH`` (:func:`pythonpath`) so that, as ``sitecustomize``, it is broken in every Python
process its agents start too: their hooks, the hand-over worker, the board commands their model
runs. Without the variable this file breaks nothing; CI never sets it.

Python loads one ``sitecustomize``, the first on its path, and this one stands before the suite's
own (``tests/keychain_guard``: the Keychain guard, the network guard and the children's Keychain
fake). So, as ``sitecustomize``, it runs that one first, by its path (:data:`GUARD`), before it
breaks anything: a knocked-out child is guarded as every child of the suite is
(``tests/test_kimi_e2e_knock_outs.py``).
"""

from __future__ import annotations

import importlib
import os
import runpy
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from types import MappingProxyType
from typing import Any

VARIABLE = "AISQUARE_KIMI_E2E_KNOCK_OUT"
SITE = Path(__file__).resolve().parent
"""This folder: first on the agents' ``PYTHONPATH`` while a knock-out is asked for."""
GUARD = SITE.parent / "keychain_guard" / "sitecustomize.py"
"""The suite's own ``sitecustomize``, which this one stands before: run first, always."""
Set = Callable[[Any, str, Any], None]


def pythonpath(held: str | None) -> str:
    """``PYTHONPATH`` for a knocked-out run's agents: this folder, then what it was (the suite's
    guard folder first in it, ``tests/conftest.py``'s ``keychain_guard``)."""
    return os.pathsep.join(filter(None, (str(SITE), held)))


def _refused(*_args: object, **_kwargs: object) -> Any:
    raise RuntimeError("knocked out (#122)")


def _no(*_args: object, **_kwargs: object) -> Any:
    return None


def _module(name: str) -> Any:
    return importlib.import_module(f"aisquare.{name}")


def _spawn(put: Set) -> None:
    """The owner's ``accounts enable`` records no opt-in: no Kimi Code CLI slot is picked."""
    put(_module("core.agent_adapters.claude_kimi"), "set_auto", lambda *_a, **_k: False)


def _kickoff(put: Set) -> None:
    """The kickoff said typed and never typed: a lost brief."""
    put(_module("services.fleet"), "_type_prompt", lambda *_a, **_k: ("yes", None))


def _claim(put: Set) -> None:
    put(_module("services.team"), "claim_task", _refused)


def _ask(put: Set) -> None:
    """Its ``PermissionRequest`` hook decodes to nothing: no ``attention``, no card."""
    kimi = _module("core.agent_adapters.kimi")
    events = {event: kind for event, kind in kimi.EVENTS.items() if event != "PermissionRequest"}
    put(kimi, "EVENTS", MappingProxyType(events))


def _approve(put: Set) -> None:
    """Remote's ``1`` (Approve once) types ``3``, Kimi Code's Reject."""
    reader = _module("core.agent_adapters.kimi_transcript")
    rejects = tuple(
        reader.AnswerKey(key.label, ("3",)) if key.label == "1" else key
        for key in reader._ANSWERS["permission"]
    )
    put(reader, "_ANSWERS", {**reader._ANSWERS, "permission": rejects})


def _quota(put: Set) -> None:
    """Its ``StopFailure`` names no error: the quota is not read as a usage limit."""
    put(_module("core.agent_adapters.kimi"), "_failure", _no)


def _hand_over(put: Set) -> None:
    """No account to go to: the limited agent is left waiting."""
    put(_module("services.claude_accounts"), "somewhere_to_hand_over", lambda *_a, **_k: False)
    put(_module("services.handoff"), "somewhere_across", lambda *_a, **_k: False)


def _review(put: Set) -> None:
    put(_module("services.team"), "review_task", _refused)


def _seen(put: Set) -> None:
    """Its tokens' cost reads as plain unpriced, not included in the Kimi plan."""
    put(_module("core.pricing"), "included_in_plan", _no)


def _reviewer(put: Set) -> None:
    """A read-only launch marks its environment under a name its hook does not read: the
    reviewer's Write tool is refused by nothing."""
    put(_module("core.agent_adapters.kimi_asks"), "READ_ONLY_ENV", "AISQUARE_KIMI_READ_ONLY_OFF")


KNOCK_OUTS: dict[str, Callable[[Set], None]] = {
    "spawn": _spawn,
    "kickoff": _kickoff,
    "claim": _claim,
    "ask": _ask,
    "approve": _approve,
    "quota": _quota,
    "hand-over": _hand_over,
    "review": _review,
    "seen": _seen,
    "reviewer": _reviewer,
}
"""Each step of the scenario, and the product piece it stands on, broken."""


def knock_out(name: str, put: Set = setattr) -> None:
    KNOCK_OUTS[name](put)


if __name__ == "sitecustomize":
    # The suite's guards first, as the sitecustomize this one stands before would have: a
    # guard that cannot run raises here, and nothing below breaks anything unguarded.
    runpy.run_path(str(GUARD), run_name="rlx_tests_guard_site")
    if (_asked := os.environ.get(VARIABLE)) in KNOCK_OUTS:
        with suppress(ImportError):  # a Python that runs no rlx
            knock_out(_asked)
