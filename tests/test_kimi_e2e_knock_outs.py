"""A knocked-out child of the native Kimi end-to-end scenario is guarded as every child of the
suite is (#122, the tester's should-fix 1 on #859).

``AISQUARE_KIMI_E2E_KNOCK_OUT`` puts ``tests/kimi_e2e_site`` first on the agents'
``PYTHONPATH``; Python loads one ``sitecustomize``, so that one stood before the suite's own
(``tests/keychain_guard``) and a hook, a board command or a hand-over worker ran with no Keychain
guard, no network guard and the real Keychain tool. Its ``sitecustomize`` now runs the suite's
first. Each child here starts with the environment the scenario gives its agents, as they start
(``python -c``, the run's environment); none runs ``kimi``.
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

SITE = Path(__file__).with_name("kimi_e2e_site") / "sitecustomize.py"

_PROBE = """
import json, sys
site = sys.modules.get("sitecustomize")
keychain = sys.modules.get("rlx_keychain_guard")
network = sys.modules.get("rlx_network_guard")
from aisquare.core import claude_accounts
from aisquare.services import team
print(json.dumps({
    "site": getattr(site, "__file__", None),
    "keychain_guard": bool(keychain and keychain.installed()),
    "network_guard": bool(network and network.installed()),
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
    ran = subprocess.run(
        [sys.executable, "-c", _PROBE], env=env, capture_output=True, text=True, timeout=120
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
    assert facts["network_guard"], "rlx_network_guard installed"
    assert facts["keychain_tool"] == str(keychain_fake_for_children.tool), "the children's fake"
    assert facts["claim_knocked_out"] is (knock_out == "claim")


def test_knocked_out_its_guard_chain_a_child_runs_unguarded(
    keychain_fake_for_children: Any, tmp_path: Path
) -> None:
    """The knock-out of the fix: the same site without its first step, as #859 was at 5ae6f7ccc,
    leaves a knocked-out child with no Keychain guard and the real Keychain tool."""
    text = SITE.read_text(encoding="utf-8")
    chain = '    runpy.run_path(str(GUARD), run_name="rlx_tests_guard_site")\n'
    assert text.count(chain) == 1
    unchained = tmp_path / "site" / "sitecustomize.py"
    unchained.parent.mkdir()
    unchained.write_text(text.replace(chain, ""), encoding="utf-8")

    facts = _child(_site(unchained), "claim")

    assert facts["site"] == str(unchained.resolve())
    assert not facts["keychain_guard"]
    assert facts["keychain_tool"] != str(keychain_fake_for_children.tool)
    assert facts["claim_knocked_out"]
