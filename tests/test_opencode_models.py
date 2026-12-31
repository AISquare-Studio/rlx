"""The list of models an opencode account may use: what the plugin keeps of it
(``opencode_plugin/models.js``, run by itself in node), and what rlx reads there."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.agent_adapters import opencode_home, opencode_models
from aisquare.core.agent_adapters.opencode_models import Listed
from aisquare.core.claude_accounts import LoginUnreadable
from tests.opencode_node import in_node, needs_node

GLM = {
    "id": "glm-5.4",
    "providerID": "opencode-go",
    "name": "GLM-5.4",
    "variants": [{"id": "low"}, {"id": "high", "settings": {"effort": "high"}}],
    "experimental": {"defaultVariant": "high"},
}
QWEN = {"id": "qwen/4-max", "providerID": "opencode-go", "name": "Qwen 4 Max", "variants": []}
ID = "opencode-go/glm-5.4"

_RUN = """
const { keepModels } = await import(process.argv[1])
const { rounds, options } = JSON.parse(process.argv[2])
const stop = new AbortController()
let at = 0
const asked = []
const ctx = {
  app: { version: "2.7.0" },
  model: { list: async () => {
    asked.push(at)
    if (rounds[at] === "fails") throw new Error("no answer")
    return { data: rounds[at] }
  } },
  event: { subscribe: async function* () {
    for (; at < rounds.length - 1; ) {
      await new Promise((resolve) => setTimeout(resolve, 400))
      at += 1
      yield { type: "model.updated" }
      yield { type: "model.updated" }
    }
    await new Promise((resolve) => setTimeout(resolve, 400))
  } },
}
await keepModels({ ...options, ctx, signal: stop.signal })
stop.abort()
console.log(JSON.stringify(asked))
"""


def kept(home: Path, *rounds: Any, signed: list[str] | None = None, project: bool = False) -> Any:
    """What the plugin leaves in the account's folder ``home`` when opencode's list is each of
    ``rounds`` in turn; the rounds it asked in are returned."""
    options = {"file": str(home / opencode_models.FILE), "signed": signed or [], "project": project}
    asked = in_node(_RUN, "models.js", {"rounds": rounds, "options": options})
    assert [p.name for p in home.iterdir() if p.name.endswith(".part")] == []
    return asked


def signs(monkeypatch: pytest.MonkeyPatch, *digests: str) -> None:
    monkeypatch.setattr(opencode_models, "signed", lambda home: sorted(digests))


@needs_node
def test_the_list_is_read_as_opencode_said_it(tmp_path: Path) -> None:
    assert opencode_models.listed(tmp_path) == ()
    kept(tmp_path, [GLM, QWEN])
    assert opencode_models.listed(tmp_path) == (
        Listed(ID, "GLM-5.4", ("low", "high"), "high"),
        Listed("opencode-go/qwen/4-max", "Qwen 4 Max"),
    )
    if sys.platform != "win32":  # which has no such bits
        assert (tmp_path / opencode_models.FILE).stat().st_mode & 0o077 == 0


@needs_node
def test_a_change_is_kept_and_asked_for_once(tmp_path: Path) -> None:
    """Two providers that come in together are one question, and a list opencode does not give,
    or an empty one, leaves the last."""
    assert kept(tmp_path, [GLM], [GLM, QWEN], "fails", []) == [0, 1, 2, 3]
    assert [each.name for each in opencode_models.listed(tmp_path)] == ["GLM-5.4", "Qwen 4 Max"]


@needs_node
def test_a_project_with_settings_of_its_own_does_not_speak_for_the_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its settings can add a model or take one away there alone: its list is shown where there
    is no other, says nothing of what the account lacks, and never replaces the account's own."""
    signs(monkeypatch, "a")
    kept(tmp_path, [QWEN], signed=["a"], project=True)
    assert [each.name for each in opencode_models.listed(tmp_path)] == ["Qwen 4 Max"]
    assert not opencode_models.lacks(tmp_path, ID)

    kept(tmp_path, [GLM], signed=["a"])
    kept(tmp_path, [QWEN], signed=["a"], project=True)
    assert [each.id for each in opencode_models.listed(tmp_path)] == [ID]
    kept(tmp_path, [QWEN], signed=["b"], project=True)  # after another sign-in it is all there is
    assert [each.name for each in opencode_models.listed(tmp_path)] == ["Qwen 4 Max"]


@needs_node
def test_an_account_lacks_a_model_only_where_its_own_list_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    signs(monkeypatch, "a")
    assert not opencode_models.lacks(tmp_path, ID), "no list yet"
    kept(tmp_path, [QWEN], signed=["a"])
    assert opencode_models.lacks(tmp_path, ID)
    assert opencode_models.lacks(tmp_path, f"{ID}#high")
    assert not opencode_models.lacks(tmp_path, "opencode-go/qwen/4-max#high")
    signs(monkeypatch, "a", "b")
    assert not opencode_models.lacks(tmp_path, ID), "it signed in to more since"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[]",
        "{",
        '{"v": 2, "models": [{"id": "a/b"}]}',
        '{"v": 1, "models": {"id": "a/b"}}',
        '{"v": 1, "project": false, "signed": ["a"], "models": [7, {"id": 7}, {}]}',
    ],
)
def test_a_file_rlx_cannot_read_says_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    signs(monkeypatch, "a")
    (tmp_path / opencode_models.FILE).write_text(text, encoding="utf-8")
    assert opencode_models.listed(tmp_path) == ()
    assert not opencode_models.lacks(tmp_path, "a/b")


def test_a_name_is_one_plain_line_and_an_effort_one_it_takes(tmp_path: Path) -> None:
    models = [
        {"id": "a/b", "name": "Big\n\x1b[31mred  one", "efforts": ["low", 7], "effort": "max"},
        {"id": "a/c", "name": " \n"},
    ]
    (tmp_path / opencode_models.FILE).write_text(json.dumps({"v": 1, "models": models}))
    assert opencode_models.listed(tmp_path) == (
        Listed("a/b", "Big [31mred one", ("low",)),
        Listed("a/c", "a/c"),
    )


def test_sign_ins_that_cannot_be_read_are_no_sign_ins_to_go_by(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreadable(home: Path) -> tuple[opencode_home.Login, ...]:
        raise LoginUnreadable("busy")

    monkeypatch.setattr(opencode_home, "read_logins", unreadable)
    held = {"v": 1, "project": False, "signed": None, "models": [{"id": "a/b", "name": "B"}]}
    (tmp_path / opencode_models.FILE).write_text(json.dumps(held))
    assert opencode_models.signed(tmp_path) is None
    assert not opencode_models.lacks(tmp_path, "a/c")
