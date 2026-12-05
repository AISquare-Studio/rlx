"""A knocked-out child of the native Kimi end-to-end scenario is guarded as every child of the
suite is (#122, the tester's should-fix 1 on #859).

``AISQUARE_KIMI_E2E_KNOCK_OUT`` puts ``tests/kimi_e2e_site`` first on the agents'
``PYTHONPATH``; Python loads one ``sitecustomize``, so that one stood before the suite's own
(``tests/keychain_guard``) and a hook, a board command or a hand-over worker ran with no Keychain
guard, no network guard and the real Keychain tool. Its ``sitecustomize`` now runs the suite's
first, before any module of rlx is imported (``guard_first``: the import order, as
``sys.modules`` keeps it; the tester's nit on round 2, #31869). Each child here starts with the
environment the scenario gives its agents, as they start (``python -c``, the run's
environment); none runs ``kimi``.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests.conftest import NETWORK_GUARD_MARK

SITE = Path(__file__).with_name("kimi_e2e_site") / "sitecustomize.py"

_PROBE = """
import json, sys
order = list(sys.modules)  # in the order imported, this probe's own imports not yet among them
rlx = [at for at, name in enumerate(order) if name == "aisquare" or name.startswith("aisquare.")]
site = sys.modules.get("sitecustomize")
keychain = sys.modules.get("rlx_keychain_guard")
from aisquare.core import claude_accounts
from aisquare.services import team
print(json.dumps({
    "site": getattr(site, "__file__", None),
    "keychain_guard": bool(keychain and keychain.installed()),
    "guard_first": "rlx_keychain_guard" in order
    and all(order.index("rlx_keychain_guard") < at for at in rlx),
    "rlx_before_the_probe": bool(rlx),
    "network_guard": bool(getattr(sys, NETWORK_GUARD_MARK, False)),
    "keychain_tool": claude_accounts.KEYCHAIN_TOOL,
    "claim_knocked_out": team.claim_task.__name__ == "_refused",
}))
"""


def _site(path: Path = SITE) -> ModuleType:
    spec = importlib.util.spec_from_file_location("kimi_e2e_knock_outs", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _child(site: ModuleType, knock_out: str) -> dict[str, Any]:
    """A Python child started as the scenario's agents start theirs under ``knock_out``: what it
    loaded, and what its Keychain tool is."""
    env = {
        **os.environ,
        site.VARIABLE: knock_out,
        "PYTHONPATH": site.pythonpath(os.environ.get("PYTHONPATH")),
    }
    probe = _PROBE.replace("NETWORK_GUARD_MARK", repr(NETWORK_GUARD_MARK))
    ran = subprocess.run(
        [sys.executable, "-c", probe], env=env, capture_output=True, text=True, timeout=120
    )
    assert ran.returncode == 0, ran.stderr[-2000:]
    facts: dict[str, Any] = json.loads(ran.stdout.strip().splitlines()[-1])
    return facts


@pytest.mark.parametrize("knock_out", list(_site().KNOCK_OUTS))
def test_a_knocked_out_child_loads_the_suites_guards_and_its_keychain_fake(
    keychain_fake_for_children: Any, knock_out: str
) -> None:
    site = _site()
    facts = _child(site, knock_out)

    assert facts["site"] == str(SITE.resolve()), "the knock-outs' sitecustomize"
    assert facts["keychain_guard"], "rlx_keychain_guard installed"
    assert facts["rlx_before_the_probe"], "rlx imported before the probe (the guard's fake)"
    assert facts["guard_first"], "the Keychain guard in before any module of rlx"
    assert facts["network_guard"], "the network guard installed"
    assert facts["keychain_tool"] == str(keychain_fake_for_children.tool), "the children's fake"
    assert facts["claim_knocked_out"] is (knock_out == "claim")


CHAIN = '    runpy.run_path(str(GUARD), run_name="rlx_tests_guard_site")\n'
"""The site's first step: the suite's own ``sitecustomize``, before anything is broken."""


def _site_without_its_order(tmp_path: Path, *, guarded_after: bool) -> Path:
    """The site with its first step dropped, or moved after the knock-out (``guarded_after``), in
    a folder of its own; it still names the suite's guard where it is."""
    text = SITE.read_text(encoding="utf-8")
    assert text.count(CHAIN) == 1
    guard = 'GUARD = SITE.parent / "keychain_guard" / "sitecustomize.py"\n'
    assert text.count(guard) == 1
    text = text.replace(guard, f"GUARD = Path({str(_site().GUARD)!r})\n")
    text = text.replace(CHAIN, "")
    if guarded_after:
        last = "            knock_out(_asked)\n"
        assert text.count(last) == 1
        text = text.replace(last, last + CHAIN)
    broken = tmp_path / "site" / "sitecustomize.py"
    broken.parent.mkdir()
    broken.write_text(text, encoding="utf-8")
    return broken


def test_knocked_out_its_guard_chain_a_child_runs_unguarded(
    keychain_fake_for_children: Any, tmp_path: Path
) -> None:
    """The knock-out of the fix: the same site without its first step, as #859 was at 5ae6f7ccc,
    leaves a knocked-out child with no Keychain guard and the real Keychain tool."""
    unchained = _site_without_its_order(tmp_path, guarded_after=False)

    facts = _child(_site(unchained), "claim")

    assert facts["site"] == str(unchained.resolve())
    assert not facts["keychain_guard"]
    assert facts["keychain_tool"] != str(keychain_fake_for_children.tool)
    assert facts["claim_knocked_out"]


def test_guarded_only_after_its_knock_out_a_child_ran_rlx_unguarded_first(
    keychain_fake_for_children: Any, tmp_path: Path
) -> None:
    """The tester's knock-out of round 2 (#31869): the suite's ``sitecustomize`` run after the
    knock-out, not before. The child ends guarded, with the fake, but rlx's modules were
    imported (and one broken) before the Keychain guard was in: ``guard_first`` says so."""
    late = _site_without_its_order(tmp_path, guarded_after=True)

    facts = _child(_site(late), "claim")

    assert facts["keychain_guard"] and facts["network_guard"]
    assert facts["keychain_tool"] == str(keychain_fake_for_children.tool)
    assert facts["claim_knocked_out"]
    assert not facts["guard_first"], "the guard came in after rlx was imported"
