"""CI's Kimi job takes one kind of skip: a step of the end-to-end scenario whose pull request is in
review, named (#122). Every other skip still fails ``--no-skips``."""

from __future__ import annotations

import xml.etree.ElementTree as ET

from tests.run_kimi_native import WAITS, unnamed_skips


def _case(name: str, skipped: str | None = None) -> ET.Element:
    case = ET.Element("testcase", {"name": name})
    if skipped is not None:
        ET.SubElement(case, "skipped", {"type": "pytest.skip", "message": skipped})
    return case


def test_a_step_that_waits_for_its_pull_request_is_the_one_skip_taken() -> None:
    cases = [
        _case("ran"),
        _case("waits[#119]", f"{WAITS}119: the hand-over resumes the session"),
        _case("opt-in", "opt-in native Kimi Code test"),
        _case("unsaid", ""),
        _case("names none", "waits for review"),
    ]

    failing, waiting = unnamed_skips(cases)

    assert failing == ["opt-in", "unsaid", "names none"]
    assert waiting == ["waits[#119]: waits for #119: the hand-over resumes the session"]
