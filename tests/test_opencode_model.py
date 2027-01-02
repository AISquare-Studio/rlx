"""What the native opencode suite reads out of a call to its stand-in model."""

from __future__ import annotations

from typing import Any

from tests.opencode_model import Call

ASKED = {"role": "user", "content": "RUN echo hi"}
TOOL: list[dict[str, Any]] = [
    {"role": "assistant", "tool_calls": [{"id": "1"}]},
    {"role": "tool", "content": "hi"},
]
ITS_OWN = {
    "role": "user",
    "content": "<system-update>\nCode Mode catalog updated.\n</system-update>",
}


def test_an_update_of_opencodes_own_is_nobodys_word() -> None:
    """opencode (2.7.0) sends it as a user's, before a tool ran or after."""
    late = Call({"messages": [ASKED, *TOOL, ITS_OWN]})
    assert (late.said, late.results) == (["RUN echo hi"], ["hi"])
    early = Call({"messages": [ASKED, ITS_OWN]})
    assert (early.said, early.results) == (["RUN echo hi"], [])
