"""Kimi Code's own files are read only where they are regular files (``core.regular_files``), as
rlx's other settings readers are: a pipe or a folder put where one is expected is refused at
once, never waited on, and each reader goes on as it does for a file it cannot read.

Its home's ``config.toml``, ``tui.toml`` and ``mcp.json``, a machine policy file and a session's
wire journal, read by the adapter at launch and resume (``kimi.py``), by the hooks file's
disconnect (``kimi_config.KimiHooksFile.take_back``) and by the ``kimi-asks`` hook
(``kimi_asks.rule_missing`` and its journals).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import agents as agent_core
from aisquare.core import kimi_accounts, regular_files
from aisquare.core.agent_adapters import get_adapter, kimi, kimi_asks
from aisquare.core.agent_adapters.types import LaunchPart, LooserMode, PermissionIntent
from tests.test_regular_files import KINDS, in_time, put_no_file

KIMI = get_adapter("kimi")
SID = "session_0123abcd"


@pytest.fixture(params=KINDS)
def kind(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture
def no_machine_policy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Its machine's policy folder, under this test's: never the real one's."""
    root = tmp_path / "machine"
    monkeypatch.setattr(kimi, "_machine_policy", lambda: root)
    return root


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    found = tmp_path / "kimi-home"
    found.mkdir()
    monkeypatch.setenv(kimi_accounts.HOME_VAR, str(found))
    return found


def _wire(home: Path) -> Path:
    path = home / "sessions" / "wd_repo_000000000000" / SID / "agents" / "main" / "wire.jsonl"
    path.parent.mkdir(parents=True)
    return path


def _refused(answer: object) -> bool:
    """An error that says what it found there: no regular file."""
    return isinstance(answer, OSError) and regular_files.NOT_REGULAR in str(answer)


def _looser(home: Path) -> object:
    assert KIMI.home_mode is not None
    args = KIMI.permission_args(PermissionIntent.parse("workspace:ask"), "coder").args
    return KIMI.home_mode.looser(home, args)


def _pin(home: Path) -> object:
    assert KIMI.home_mode is not None
    return KIMI.home_mode.pin(home)


def _layer(settings: dict[str, Any], env: dict[str, str] | None = None) -> Callable[[Path], object]:
    return lambda home: KIMI.settings_layer(
        settings, home / "unused", home=home, env=env or {}, cwd=home
    )


def _noted(part: object) -> bool:
    """A launch part that goes on, with a note of the file it left as it was."""
    notes = getattr(part, "notes", ())
    return any(regular_files.NOT_REGULAR in note for note in notes)


#: Each reader: the file it reads, what is asked of it, and how it goes on when that is no file.
READERS: dict[str, tuple[Callable[[Path], Path], Callable[[Path], object], Callable[..., bool]]] = {
    "launch: the session's mode on a resume (its wire journal)": (
        _wire,
        lambda home: kimi.session_mode(home, SID),
        lambda answer: answer is None,
    ),
    "launch: the home's mode, looser or not (config.toml)": (
        lambda home: home / kimi.CONFIG,
        _looser,
        lambda answer: (
            isinstance(answer, LooserMode) and answer.setting.startswith(f"{kimi.MODE_KEY}, unread")
        ),
    ),
    "launch: the mode pinned to ask (config.toml)": (
        lambda home: home / kimi.CONFIG,
        _pin,
        _refused,
    ),
    "launch: the default model (config.toml)": (
        lambda home: home / kimi.CONFIG,
        lambda home: KIMI.default_model(home),
        lambda answer: answer is None,
    ),
    "launch: rlx's hook brought up to date (config.toml)": (
        lambda home: home / kimi.CONFIG,
        _layer({}),
        lambda answer: isinstance(answer, LaunchPart),  # no hook it can read: none to update
    ),
    "launch: a read-only agent's hook (config.toml)": (
        lambda home: home / kimi.CONFIG,
        _layer({}, {kimi_asks.READ_ONLY_ENV: "1"}),
        lambda answer: isinstance(answer, ValueError) and "is not started read-only" in str(answer),
    ),
    "launch: the settings it starts with (tui.toml)": (
        lambda home: home / kimi.TUI,
        _layer({kimi.TUI: dict(kimi.TUI_DEFAULTS)}),
        _noted,
    ),
    "launch: the MCP servers it starts with (mcp.json)": (
        lambda home: home / kimi.MCP,
        _layer({kimi.MCP: {"aisquare": {"command": "rlx", "args": ["mcp"]}}}),
        _noted,
    ),
    "the hook: its ask rule (config.toml)": (
        lambda home: home / "config.toml",
        kimi_asks.rule_missing,
        lambda answer: isinstance(answer, str) and regular_files.NOT_REGULAR in answer,
    ),
    "the hook: a session's journal": (
        lambda home: home / "agent" / "wire.jsonl",
        lambda home: kimi_asks._journal_modes(home / "agent"),
        lambda answer: answer == {"agent": kimi_asks.UNREADABLE},
    ),
}


@pytest.mark.parametrize("reader", list(READERS.values()), ids=list(READERS))
def test_each_reader_refuses_what_is_no_file_at_once_and_goes_on(
    home: Path,
    no_machine_policy: Path,
    kind: str,
    reader: tuple[Callable[[Path], Path], Callable[[Path], object], Callable[..., bool]],
) -> None:
    where, ask, goes_on = reader
    path = where(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    put_no_file(path, kind)

    try:
        answer: object = in_time(lambda: ask(home), path)
    except (OSError, ValueError) as exc:
        answer = exc

    assert goes_on(answer), answer
    assert path.exists() and not path.is_file()  # left as it was


def test_the_machine_policy_file_that_is_no_file_reads_as_none(
    no_machine_policy: Path,
    kind: str,
) -> None:
    no_machine_policy.mkdir()
    path = no_machine_policy / "config.toml"
    put_no_file(path, kind)
    assert in_time(lambda: kimi._machine_file(path), path) == {}


def test_disconnect_leaves_a_launch_file_that_is_no_file_and_takes_its_hooks_out(
    home: Path, kind: str
) -> None:
    """``rlx agents disconnect kimi``: the hooks file's take-back of a launch's settings reads
    ``tui.toml`` beside ``config.toml``; where that is no file it is left, and the rest goes on."""
    assert agent_core.install_hooks("kimi", home)
    tui = home / kimi.TUI
    put_no_file(tui, kind)

    argv = ["agents", "disconnect", "kimi", "--config-dir", str(home)]
    gone = in_time(lambda: CliRunner().invoke(app, argv), tui)

    assert gone.exit_code == 0, gone.output
    config = home / kimi.CONFIG
    assert not config.exists() or "kimi-asks" not in config.read_text(encoding="utf-8")
    assert tui.exists() and not tui.is_file()


def test_removing_the_hooks_of_a_config_that_is_no_file_is_refused_at_once(
    home: Path, kind: str
) -> None:
    config = home / kimi.CONFIG
    put_no_file(config, kind)
    with pytest.raises(agent_core.AgentSettingsError, match="is not a regular file"):
        in_time(lambda: agent_core.remove_hooks("kimi", home), config)
    assert config.exists() and not config.is_file()
