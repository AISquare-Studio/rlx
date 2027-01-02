"""opencode's stand-in model (``tests/opencode_stub.py``) and what was recorded on it
(``tests/fixtures/opencode/``, by ``tests/capture_opencode.py``), checked without opencode."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from tests import opencode_stub
from tests.opencode_stub import OpencodeStub
from tests.test_claude_native import Stub

RECORDED = Path(__file__).parent / "fixtures" / "opencode" / "2.7.0"
EVENTS = sorted((RECORDED / "events").glob("*.jsonl"))
JOURNALS = sorted((RECORDED / "journals").glob("*/*.jsonl"))
SCREENS = RECORDED.parents[1] / "agent_screens" / "opencode.json"
TOOLS = [{"name": "shell", "input_schema": {"type": "object"}}]


def ask(stub: Stub, prompt: str, *, tools: bool = True) -> tuple[int, Message, str]:
    """The stub's answer to one request of opencode's with ``prompt`` as its newest message."""
    body: dict[str, Any] = {
        "model": opencode_stub.MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "stream": True,
        **({"tools": TOOLS} if tools else {}),
    }
    request = urllib.request.Request(f"{stub.url}/v1/messages", json.dumps(body).encode())
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:
            return answer.status, answer.headers, answer.read().decode()
    except urllib.error.HTTPError as refused:
        with refused:
            return refused.code, refused.headers, refused.read().decode()


def called(streamed: str) -> tuple[str, dict[str, Any]]:
    """The tool call of a streamed answer: its name and its input."""
    said = [json.loads(line[6:]) for line in streamed.splitlines() if line.startswith("data: ")]
    block = next(e["content_block"] for e in said if e["type"] == "content_block_start")
    delta = next(e["delta"] for e in said if e["type"] == "content_block_delta")
    return block["name"], json.loads(delta["partial_json"])


@pytest.mark.parametrize(
    ("directive", "tool", "given"),
    [
        ("[[bash echo hi]]", "shell", {"command": "echo hi", "description": "native fixture"}),
        ("[[write /w/a.txt two words]]", "write", {"path": "/w/a.txt", "content": "two words\n"}),
        (
            "[[agent bash echo hi]]",
            "subagent",
            {
                "description": "native fixture",
                "prompt": "[[bash echo hi]]",
                "agent": "explore",
            },
        ),
        (
            '[[inside echo "hi"]]',
            "execute",
            {"code": 'return await tools.shell({ command: "echo \\"hi\\"" })'},
        ),
        ('[[call read {"path": "a.txt"}]]', "read", {"path": "a.txt"}),
    ],
)
def test_a_directive_calls_the_tool_as_opencode_names_it(
    directive: str, tool: str, given: dict[str, Any]
) -> None:
    with OpencodeStub() as stub:
        status, _, streamed = ask(stub, directive)
        assert status == 200
        assert called(streamed) == (tool, given)
        assert stub.said() == [directive]


def test_a_refusal_says_the_words_and_the_wait_it_was_given() -> None:
    with OpencodeStub() as stub:
        status, headers, body = ask(stub, "[[refuse 429 3600 usage limit reached]]")
        assert (status, headers["retry-after"]) == (429, "3600")
        assert json.loads(body)["error"]["message"] == "usage limit reached"
        status, headers, _ = ask(stub, "[[refuse 401 - Invalid API key]]")
        assert (status, headers["retry-after"]) == (401, None)


def test_the_title_and_the_summary_are_no_turns_of_the_conversation() -> None:
    with OpencodeStub() as stub:
        assert opencode_stub.TITLE in ask(stub, "a first prompt", tools=False)[2]
        wanted = f"Use this format:\n{opencode_stub.SUMMARY_HEADING}\n- [the goal]"
        assert opencode_stub.SUMMARY_HEADING in ask(stub, wanted)[2]
        assert stub.said() == []
        assert len(stub.side) == 2


def test_an_opencode_run_stays_in_its_home_and_asks_no_other_model(tmp_path: Path) -> None:
    with OpencodeStub() as stub:
        config = opencode_stub.settings(stub)
        env = opencode_stub.environment(tmp_path, config)
        folders = [
            env[name] for name in env if name.startswith("XDG_") or name in ("HOME", "TMPDIR")
        ]
        assert len(folders) == 6
        assert all(Path(folder).is_relative_to(tmp_path) for folder in folders)
        assert env["OPENCODE_DISABLE_FREE_MODELS"] == "1"
        assert list(config["providers"]) == [opencode_stub.PROVIDER]
        assert config["providers"][opencode_stub.PROVIDER]["settings"]["baseURL"].startswith(
            stub.url
        )


# --- the recordings -----------------------------------------------------------------------


def test_the_recordings_name_nobodys_machine() -> None:
    private = re.compile(r"/Users/|/private/|/var/folders|/home/(?!dev\b)|asq-oc-|\.local\b(?!/)")
    files = [SCREENS, *EVENTS, *JOURNALS]
    assert len(files) == 14
    for file in files:
        found = private.search(file.read_text(encoding="utf-8"))
        assert found is None, (file.name, found)


def test_every_screen_says_what_it_shows_in_the_size_it_was_drawn_in() -> None:
    recorded = json.loads(SCREENS.read_text(encoding="utf-8"))
    assert recorded["about"].startswith("opencode v2.7.0's screens")
    dialogs, others = recorded["dialogs"], recorded["not_dialogs"]
    whats = [screen["what"] for screen in [*dialogs, *others]]
    assert len(whats) == len(set(whats)) == 58
    for screen in [*dialogs, *others]:
        size = next(
            (s for s in ("80x24", "200x50") if screen["what"].startswith(s)), "120x40"
        ).split("x")
        assert 0 < len(screen["rows"]) <= int(size[1]), screen["what"]
        assert max(map(len, screen["rows"])) <= int(size[0]), screen["what"]
        shown = "\n".join(screen["rows"])
        assert ("interrupt" in shown and "esc" in shown) or not screen.get("working")
        panel = any(keys in shown for keys in ("enter confirm", "enter con", "enter submit"))
        assert panel == (screen in dialogs and "provider" not in screen["what"]), screen["what"]


@pytest.mark.parametrize("file", EVENTS, ids=lambda file: file.stem)
def test_a_sessions_numbered_events_come_once_and_in_order(file: Path) -> None:
    last: dict[str, int] = {}
    for line in file.read_text(encoding="utf-8").splitlines():
        said = json.loads(line)
        number = said["data"].get("durable") if said["kind"] == "event" else None
        if number is not None:
            assert number["seq"] > last.get(number["aggregateID"], -1), said["data"]["type"]
            last[number["aggregateID"]] = number["seq"]
    assert last
