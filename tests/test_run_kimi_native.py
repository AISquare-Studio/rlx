"""CI's Kimi job takes one kind of skip: the end-to-end scenario's step that waits for a pull
request in review, by its own test case and in its own words (#122, the tester's should-fix 2 on
#859). Every other skip still fails ``--no-skips``."""

from __future__ import annotations

import subprocess
import sys
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from tests import run_kimi_native
from tests import test_kimi_native_e2e as scenario
from tests.kimi_waiting import WAITING, WAITING_TEST, waiting_reason
from tests.run_kimi_native import E2E, kept, unnamed_skips, waiting_skips

WAITS = f"{WAITING_TEST}[#119]"
SAID = waiting_reason("#119")


def _case(name: str, skipped: str | None = None, module: str = E2E) -> ET.Element:
    case = ET.Element("testcase", {"classname": module, "name": name})
    if skipped is not None:
        ET.SubElement(case, "skipped", {"type": "pytest.skip", "message": skipped})
    return case


def test_the_skips_taken_are_the_waiting_steps_each_in_its_own_words() -> None:
    assert waiting_skips() == {
        f"{WAITING_TEST}[{pull}]": f"waits for {pull}: {WAITING[pull].step}" for pull in WAITING
    }
    assert set(WAITING) == {"#119"}
    assert callable(getattr(scenario, WAITING_TEST)), "the scenario has the test of that name"


def test_the_runner_reads_them_without_the_scenario() -> None:
    """#1042: an import error of the scenario, read for one constant once its tests had passed,
    turned the job red."""
    code = (
        "import sys; from tests import run_kimi_native as r; assert r.waiting_skips(); "
        "assert not {'tests.test_kimi_native_e2e', 'tests.conftest', 'aisquare'} & set(sys.modules)"
    )
    root = Path(__file__).resolve().parents[1]
    read = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, timeout=60)
    assert read.returncode == 0, read.stderr.decode()


@pytest.mark.parametrize("ends", [pytest.skip, pytest.exit])
def test_a_skip_inside_a_step_is_a_skip_and_a_failure_names_the_step(
    ends: Callable[[str], None],
) -> None:
    run = cast(scenario.Run, SimpleNamespace(panes=lambda: "the panes"))
    own = (pytest.skip.Exception, pytest.exit.Exception)
    with pytest.raises(own, match="not here"), scenario.step(run, "claim"):
        ends("not here")
    failed = pytest.raises(AssertionError, match=r"step 3 of \d+ failed, claim")
    with failed, scenario.step(run, "claim"):
        pytest.fail("it broke")


def test_a_waiting_step_is_taken_and_nothing_else_is() -> None:
    cases = [
        _case("ran"),
        _case(WAITS, SAID),
        _case(f"{WAITING_TEST}[#999]", "waits for #999: a step nobody named"),
        _case("test_another_of_the_scenarios", SAID),
        _case(WAITS, SAID, module="tests.test_kimi_native"),
        _case(WAITS, "waits for #119: other words"),
        _case(f"{WAITING_TEST}[#855]", SAID),
        _case("opt-in", "opt-in native Kimi Code test"),
        _case("unsaid", ""),
    ]

    failing, waiting = unnamed_skips(cases)

    assert waiting == [f"{WAITS}: {SAID}"]
    assert failing == [
        f"{WAITING_TEST}[#999]",
        "test_another_of_the_scenarios",
        WAITS,
        WAITS,
        f"{WAITING_TEST}[#855]",
        "opt-in",
        "unsaid",
    ]


def test_a_kimi_code_that_updated_itself_during_the_run_fails_it_by_both_versions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CI installs one release and checks it before the run; one that installed its own update
    meanwhile would run the rest of the tests on another, in a job named for the first."""
    monkeypatch.setattr(run_kimi_native, "installed_version", lambda: "2.9.0")
    kept("2.9.0")
    monkeypatch.setattr(run_kimi_native, "installed_version", lambda: "2.10.1")
    with pytest.raises(RuntimeError, match=r"Kimi Code 2\.9\.0 became '2\.10\.1' during the run"):
        kept("2.9.0")
