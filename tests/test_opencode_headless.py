"""One answer of opencode's without a window (``core.agent_adapters.opencode_headless``): the line
``persona import --engine manager`` runs, and what its output is read as."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.agent_adapters import get_adapter, opencode_headless, opencode_launch
from aisquare.core.agent_adapters.opencode_trust import OFF_ENV

RECORDED = Path(__file__).parent / "fixtures" / "opencode" / "2.7.0" / "exports" / "run.jsonl"
SHAPE = '{"type": "object", "properties": {"name": {"type": "string"}}}'


def _finished(
    tmp_path: Path, model: str | None = None
) -> tuple[list[str], dict[str, str], dict[str, Any]]:
    schema, home = tmp_path / "shape.json", tmp_path / "account"
    schema.write_text(SHAPE, encoding="utf-8")
    adapter = get_adapter("opencode")
    call = adapter.headless_call(schema, tmp_path / "out", model, home=home, cwd=tmp_path)
    assert call is not None
    env: dict[str, str] = {}
    line = adapter.launch_line(["/bin/opencode", *call], env, home=home).argv
    return line, env, json.loads(env[opencode_launch.CONTENT_VAR])


def test_it_runs_on_its_own_and_is_in_no_list_of_the_persons(tmp_path: Path) -> None:
    line, env, _ = _finished(tmp_path)
    assert line[:4] == ["/bin/opencode", "run", "--standalone", "--archived"]
    assert opencode_headless.SCHEMA_FLAG not in line, "rlx's own flag stays with rlx"
    assert env["OPENCODE_DB"] == str(tmp_path / "account" / "opencode.db")
    assert env[OFF_ENV] == "1", "the folder it runs in says nothing to it"


def test_it_is_offered_no_tool_no_server_and_no_plugin_but_the_one_that_clears_up(
    tmp_path: Path,
) -> None:
    home = tmp_path / "account"
    home.mkdir()
    theirs = {"type": "local", "command": ["/opt/theirs"]}
    held = {"mcp": {"servers": {"theirs": theirs}}, "plugins": ["their-plugin"]}
    (home / "opencode.json").write_text(json.dumps(held), encoding="utf-8")
    line, _, settings = _finished(tmp_path)
    nothing = [{"action": "*", "resource": "*", "effect": "deny"}]
    ran = line[line.index("--agent") + 1]
    assert settings["permissions"] == settings["agents"][ran]["permissions"] == nothing
    assert settings["mcp"]["servers"] == {
        name: opencode_launch.NO_SERVER for name in ("theirs", opencode_launch.SERVER)
    }
    (plugin,) = settings["plugins"]
    assert plugin["options"] == {"once": True}
    assert (Path(plugin["package"]) / "once.js").is_file()


def test_the_shape_of_the_answer_is_in_its_instructions(tmp_path: Path) -> None:
    _, _, settings = _finished(tmp_path)
    assert SHAPE in settings["agents"][opencode_headless.ANSWERER]["system"]


def test_the_model_is_the_one_asked_for_or_opencodes_own(tmp_path: Path) -> None:
    line, _, _ = _finished(tmp_path, "acme/big")
    assert line[line.index("--model") + 1] == "acme/big"
    assert "--model" not in _finished(tmp_path)[0]


def test_a_shape_that_cannot_be_read_is_refused_before_anything_starts(tmp_path: Path) -> None:
    call = opencode_headless.call(tmp_path / "gone.json", None)
    with pytest.raises(ValueError, match="schema cannot be read"):
        opencode_headless.finish(["/bin/opencode", *call], {}, home=tmp_path / "account")
    assert not (tmp_path / "account").exists()


def _said(*texts: str) -> str:
    events = [{"type": "text", "part": {"id": f"prt_{n}", "text": t}} for n, t in enumerate(texts)]
    return "\n".join(json.dumps(event) for event in events)


@pytest.mark.parametrize(
    "stdout",
    [
        _said('{"name": "a"}'),
        _said('```json\n{"name": "a"}\n```\n'),
        _said('```\n{"name": "a"}\n```'),
        _said('{"name":', ' "a"}'),
        "Update available\n" + _said('{"name": "a"}') + "\n[1, 2]\n",
    ],
    ids=["bare", "fenced", "fenced without a language", "in two parts", "among other lines"],
)
def test_the_answer_is_the_json_the_model_wrote(stdout: str) -> None:
    assert opencode_headless.answer(stdout) == {"name": "a"}


def test_words_that_are_no_json_and_a_turn_that_failed_are_no_answer() -> None:
    recorded = RECORDED.read_text(encoding="utf-8")
    assert "native fixture heard you" in recorded
    assert opencode_headless.answer(recorded) is None
    failed = json.dumps({"type": "error", "error": {"name": "ProviderError"}})
    assert opencode_headless.answer(_said('{"name": "a"}') + "\n" + failed) is None
    assert opencode_headless.answer("") is None
