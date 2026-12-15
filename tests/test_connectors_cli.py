"""``rlx connectors list`` asks rlxd (handoff 0.11.0, 2.4 and 7.7).

``rlxd call connectors.list`` is stood in for here, so the suite runs with no rlxd: the
reply it gives, and how it fails. rlxd's own tests (``rlxd/crates/rlxd/tests/
connectors.rs``) run the real one, and check that ``rlx --json connectors list`` prints
exactly its ``data``.
"""

from __future__ import annotations

import json
import locale
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli import connectors as connectors_cli
from aisquare.cli.app import app

runner = CliRunner()

DATA = {
    "connectors": [
        {
            "id": "claude.ai Slack",
            "source": "claude.ai",
            "status": "connected",
            "tools": [
                {"name": "mcp__claude_ai_Slack__slack_search_public", "read_only_hint": None}
            ],
        }
    ],
    "as_of": "2026-11-27T09:00:00.000Z",
    "from": "init",
    "model_turns": 0,
}


@pytest.fixture
def rlxd(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[list[str]]:
    """An rlxd at RLX_RLXD_BIN that answers ``connectors.list`` with :data:`DATA`; the
    command lines it was run with."""
    program = tmp_path / "rlxd"
    program.write_text("")
    monkeypatch.setenv(connectors_cli.RLXD_BIN_ENV, str(program))
    calls: list[list[str]] = []

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        reply = {"schema_version": 1, "ok": True, "data": DATA}
        return subprocess.CompletedProcess(argv, 0, json.dumps(reply), "")

    monkeypatch.setattr(connectors_cli, "run_rlxd", run)
    return calls


@pytest.fixture
def windows_code_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """A process's text read in cp1252, Windows' ANSI code page, whatever this machine's
    locale: ``text=True`` with no encoding reads in ``locale.getencoding()``'s (outside UTF-8
    mode), so on Windows it was cp1252, where rlxd writes UTF-8 (#77)."""
    if sys.flags.utf8_mode:
        pytest.skip("in UTF-8 mode every process's text is read as UTF-8")
    monkeypatch.setattr(locale, "getencoding", lambda: "cp1252")


def _rlxd_writes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    stdout: bytes,
    *,
    code: int = 0,
    stderr: bytes = b"",
) -> None:
    """The real ``run_rlxd``, running a stand-in that writes ``stdout`` and ``stderr`` as they
    are and exits ``code``: a Python one, so that it runs on every OS."""
    monkeypatch.setenv(connectors_cli.RLXD_BIN_ENV, str(tmp_path / "rlxd"))
    writer = (
        "import sys; sys.stdout.buffer.write(bytes.fromhex(sys.argv[1])); "
        "sys.stderr.buffer.write(bytes.fromhex(sys.argv[2])); sys.exit(int(sys.argv[3]))"
    )
    real = connectors_cli.run_rlxd
    stand_in = [sys.executable, "-c", writer, stdout.hex(), stderr.hex(), str(code)]
    monkeypatch.setattr(connectors_cli, "run_rlxd", lambda argv: real(stand_in))


@pytest.mark.usefixtures("windows_code_page")
@pytest.mark.parametrize("name", ["claude.ai Café", "claude.ai Notion ┐"])
def test_a_non_ascii_reply_reads_as_rlxd_wrote_it_in_windows_code_page(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str
) -> None:
    """rlxd writes UTF-8 and serde_json leaves non-ASCII as it is. Read in cp1252, ``é`` was
    ``Ã©``, and ``┐`` (E2 94 90: cp1252 has no 0x90) left ``stdout`` ``None`` on Windows, so
    ``json.loads`` raised a ``TypeError`` (#77)."""
    data: dict[str, Any] = json.loads(json.dumps(DATA))
    data["connectors"][0]["id"] = name
    reply = {"schema_version": 1, "ok": True, "data": data}
    _rlxd_writes(monkeypatch, tmp_path, json.dumps(reply, ensure_ascii=False).encode() + b"\n")

    listed = runner.invoke(app, ["--json", "connectors", "list"])
    shown = runner.invoke(app, ["connectors", "list"])

    assert listed.exit_code == 0, listed.output
    assert json.loads(listed.stdout) == data
    assert shown.exit_code == 0, shown.output
    assert f"{name}  connected  1 tool" in shown.stdout


@pytest.mark.usefixtures("windows_code_page")
def test_a_reply_that_is_not_utf8_is_said_as_rlxd_failed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A reply rlx cannot read as UTF-8 is ``call_rlxd``'s own ``rlxd_failed``, saying so, on
    every OS: not a ``TypeError`` (Windows) or a ``UnicodeDecodeError`` (elsewhere) (#77)."""
    _rlxd_writes(monkeypatch, tmp_path, b'{"schema_version": 1, "ok": true, "data": "\x90"}\n')

    result = runner.invoke(app, ["--json", "connectors", "list"])
    said = runner.invoke(app, ["connectors", "list"])

    assert result.exit_code == 1, result.output
    payload = json.loads(result.stdout)
    assert payload["error"] == "rlxd_failed"
    assert "can't decode byte 0x90" in payload["detail"], payload
    assert said.exit_code == 1
    assert "rlxd's answer to connectors.list is not UTF-8 (byte " in said.stderr, said.output


@pytest.mark.usefixtures("windows_code_page")
def test_rlxds_words_on_stderr_are_read_as_utf8_and_a_bad_byte_is_replaced(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """stderr is only words to pass on: UTF-8 too, and a byte that is not is replaced."""
    said = "rlxd is not running — start it with `rlxd serve`".encode() + b" \x90\n"
    _rlxd_writes(monkeypatch, tmp_path, b"", code=3, stderr=said)

    result = runner.invoke(app, ["--json", "connectors", "list"])

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["error"] == "rlxd_not_running"
    assert payload["detail"] == "rlxd is not running — start it with `rlxd serve` \ufffd"


def test_json_list_prints_rlxds_data_bare_and_exits_0(rlxd: list[list[str]]) -> None:
    result = runner.invoke(app, ["--json", "connectors", "list"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == DATA
    assert rlxd == [[rlxd[0][0], "call", "connectors.list"]]
    assert Path(rlxd[0][0]).is_absolute()


def test_the_human_list_names_each_connector(rlxd: list[list[str]]) -> None:
    result = runner.invoke(app, ["connectors", "list"])
    assert result.exit_code == 0, result.output
    assert "claude.ai Slack  connected  1 tool" in result.stdout


def test_a_refusal_is_rlxds_code(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(connectors_cli.RLXD_BIN_ENV, str(tmp_path / "rlxd"))
    reply = {
        "schema_version": 1,
        "ok": False,
        "error": {"code": "role_not_allowed", "message": "no"},
    }
    monkeypatch.setattr(
        connectors_cli,
        "run_rlxd",
        lambda argv: subprocess.CompletedProcess(argv, 1, json.dumps(reply), ""),
    )
    result = runner.invoke(app, ["--json", "connectors", "list"])
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"] == "role_not_allowed"


def test_rlxd_not_running_says_so(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(connectors_cli.RLXD_BIN_ENV, str(tmp_path / "rlxd"))
    monkeypatch.setattr(
        connectors_cli,
        "run_rlxd",
        lambda argv: subprocess.CompletedProcess(argv, 3, "", "rlxd is not running\n"),
    )
    result = runner.invoke(app, ["--json", "connectors", "list"])
    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["error"] == "rlxd_not_running"
    assert payload["detail"] == "rlxd is not running"


def test_no_rlxd_is_rlxd_not_found(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(connectors_cli, "rlxd_program", lambda: None)
    result = runner.invoke(app, ["--json", "connectors", "list"])
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"] == "rlxd_not_found"


def test_rlxd_is_named_by_an_absolute_path_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(connectors_cli.RLXD_BIN_ENV, str(tmp_path / "rlxd"))
    assert connectors_cli.rlxd_program() == tmp_path / "rlxd"
    monkeypatch.setenv(connectors_cli.RLXD_BIN_ENV, "rlxd")
    assert connectors_cli.rlxd_program() is None


def test_rlxd_beside_rlx_is_found(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv(connectors_cli.RLXD_BIN_ENV, raising=False)
    name = "rlxd.exe" if sys.platform == "win32" else "rlxd"
    (tmp_path / name).write_text("")
    monkeypatch.setattr(sys, "argv", [str(tmp_path / "rlx")])
    assert connectors_cli.rlxd_program() == tmp_path / name


def test_the_group_is_shown_with_only_list() -> None:
    import typer.main

    root: Any = typer.main.get_command(app)
    group: Any = root.commands["connectors"]
    assert not group.hidden
    assert [name for name, command in group.commands.items() if not command.hidden] == ["list"]
