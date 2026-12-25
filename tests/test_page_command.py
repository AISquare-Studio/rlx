"""``rlx page``: the page as data, and what the switch takes away."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli import page as page_cli
from aisquare.cli.app import app
from aisquare.core import experimental, paths
from aisquare.services import pages
from tests.page_sources import Scripted, feed, item


@pytest.fixture(autouse=True)
def on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(experimental.PAGE_ENV, "1")


def write(text: str, name: str = "my-page") -> None:
    path = paths.pages_dir() / f"{name}.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def asked(runner: CliRunner, *args: str, code: int = 0) -> dict[str, Any]:
    result = runner.invoke(app, ["page", *args, "--json"])
    assert result.exit_code == code, result.output
    found = json.loads(result.stdout)
    assert isinstance(found, dict)
    return found


def test_the_page_its_boxes_and_their_rows_are_one_object(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = Scripted(
        [feed("asks"), feed("github", "error", why="unreachable", minutes=3)],
        [item("asks:1", "Pick [/x]"), item("github:1", minutes=50)],
    )
    source.raises[("github",)] = "locked"
    monkeypatch.setattr(page_cli, "page_source", lambda: source)
    write('name = "Mine"\n[box.a]\nfeeds = ["asks"]\n[box.b]\nfeeds = ["github"]\n')
    found = asked(runner)
    assert (found["id"], found["name"], found["columns"]) == ("my-page", "Mine", [["a", "b"]])
    assert found["sample"] is False
    first, second = found["boxes"]
    assert [row["title"] for row in first["rows"]] == ["Pick [/x]"]
    assert first["read"] == "ok" and first["rows"][0]["old"] is False
    assert second["read"] == "stopped" and "locked" in second["said"][0]
    assert found["last_line"]["item"]["id"] == "github:1"
    assert [f["state"] for f in found["feeds"]] == ["ok", "error"]


def test_a_page_not_made_yet_is_empty_and_says_what_is_open(runner: CliRunner) -> None:
    found = asked(runner)
    assert found["boxes"] == [] and found["sample"] is True
    assert found["last_line"]["said"].startswith("Also open for you")
    assert not paths.pages_dir().exists(), "reading a page makes nothing"


def test_a_wrong_file_is_refused_with_its_line(runner: CliRunner) -> None:
    write('[box.a]\nfeeds = ["askz"]\n')
    found = asked(runner, code=1)
    assert found["error"] == "page_refused" and '"askz" is no feed' in found["detail"]
    assert found["detail"].startswith("line 2: ")


@pytest.mark.parametrize("name", ["../config", "a/b", "gone"])
def test_a_name_that_is_no_page_is_refused(runner: CliRunner, name: str) -> None:
    assert asked(runner, name, code=1)["error"] == "page_unknown"


def test_the_page_prints_as_words_too(runner: CliRunner) -> None:
    write(pages.dump(pages.add_box(pages.Page(), pages.waits_for_me())))
    result = runner.invoke(app, ["page"])
    assert result.exit_code == 0, result.output
    assert "sample rows, not your feeds yet" in result.output
    assert "What waits for me" in result.output
    assert "Which port should the preview use? · ask" in result.output
    assert "Nothing hidden, read at" in result.output


def test_off_the_command_refuses_and_names_the_switch(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(experimental.PAGE_ENV, "0")
    found = asked(runner, code=2)
    assert found["error"] == "page_off" and "experimental.page true" in found["hint"]


def test_off_nothing_of_the_page_is_loaded_with_the_project_view() -> None:
    said = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, aisquare.cli.ui.views.project as p; p.ProjectView._page_tab(); "
            "print([m for m in sys.modules if m.endswith(('views.page', 'page_read'))])",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
        env={**os.environ, experimental.PAGE_ENV: "0"},
    )
    assert said.stdout.strip() == "[]"
