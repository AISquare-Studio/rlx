"""CI's Kimi job takes one kind of skip: the end-to-end scenario's step that waits for a pull
request in review, by its own test case and in its own words (#122, the tester's should-fix 2 on
#859). Every other skip still fails ``--no-skips``."""

from __future__ import annotations

import xml.etree.ElementTree as ET

from tests.run_kimi_native import E2E, unnamed_skips, waiting_skips
from tests.test_kimi_native_e2e import WAITING, WAITING_TEST, waiting_reason

WAITS = f"{WAITING_TEST}[#117]"
SAID = waiting_reason("#117")


def _case(name: str, skipped: str | None = None, module: str = E2E) -> ET.Element:
    case = ET.Element("testcase", {"classname": module, "name": name})
    if skipped is not None:
        ET.SubElement(case, "skipped", {"type": "pytest.skip", "message": skipped})
    return case


def test_the_skips_taken_are_the_waiting_steps_each_in_its_own_words() -> None:
    assert waiting_skips() == {
        f"{WAITING_TEST}[{pull}]": f"waits for {pull}: {WAITING[pull].step}" for pull in WAITING
    }
    assert set(WAITING) == {"#117", "#855", "#119"}


def test_a_waiting_step_is_taken_and_nothing_else_is() -> None:
    cases = [
        _case("ran"),
        _case(WAITS, SAID),
        _case(f"{WAITING_TEST}[#999]", "waits for #999: a step nobody named"),
        _case("test_another_of_the_scenarios", SAID),
        _case(WAITS, SAID, module="tests.test_kimi_native"),
        _case(WAITS, "waits for #117: other words"),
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
