"""The end-to-end Kimi Code scenario's steps that wait for a pull request still in review.

Read by the scenario (``tests/test_kimi_native_e2e.py``), whose test skips for each, and by the
runner (``tests/run_kimi_native.py``), which takes those skips and no other. Apart from both, and
with no imports of rlx: the runner reads one constant after the tests passed, and an import error
of the whole scenario there turned a green job red (#1042)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class Waiting:
    step: str
    landed: Callable[[], bool] | None
    """Whether the pull request is in this checkout (``None``: the scenario sees it land)."""


WAITING: dict[str, Waiting] = {
    "#119": Waiting(
        "the hand-over resumes the same Kimi Code session on the other slot (KB4's carry), "
        "where step 7 sees a fresh brief",
        None,
    ),
}
"""What a pull request still in review adds to the scenario once it lands, by its number."""

WAITING_TEST = "test_a_step_still_in_review_waits_for_its_pull_request"
"""The scenario's test whose skips CI's runner takes (``run_kimi_native.waiting_skips``)."""


def waiting_reason(pull: str) -> str:
    """The skip of the step that waits for ``pull`` (:data:`WAITING`): the one reason
    ``tests/run_kimi_native.py --no-skips`` takes, on that test alone."""
    return f"waits for {pull}: {WAITING[pull].step}"
