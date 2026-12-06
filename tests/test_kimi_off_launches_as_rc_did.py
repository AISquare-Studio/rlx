"""With Kimi off, every launch path hands its agent what rc/0.10.3's did (decision 146).

Kimi's provider seam (``services.account_provider``) is inert while its switch is off: a
Claude-only home launches as 0.10.3 launched, and a base URL, model or key set by hand in the
shell passes through to Claude Code as 0.10.3 passed it. For each launch path, on a Claude-only
home with the switch unset, in a clean environment and in one carrying Kimi's routing set by
hand, this records what the agent was handed: its argv, the variables the launch added, dropped
or changed, its exit code and what it said. The same file ran on rc/0.10.3 (338eb5455), and what
it recorded there is ``fixtures/kimi_off/launches_rc_338eb5455.json``; here it must match.
Every path runs from a fresh repository with a fixed name (:data:`PROJECT`), never from the
checkout, whose folder's name a launch would say.

The paths: ``rlx launch`` (with no account, a tier, the plain account and a managed one; the
fleet's spawn, restart and resume run ``rlx launch`` in their pane), ``rlx accounts run``, and
persona import's two engines, the manager's headless call and the API's (whose client is a
stand-in that records only whether it was made). And ``accounts add --help``, which off says
nothing of Kimi (#127's reopen B3): word for word, drawn without colour on one console, so a
newer typer's columns or CI's forced terminal draw the same words (round 3). Values are fake:
no key is real.

To record: ``KIMI_OFF_RECORD=<file> pytest tests/test_kimi_off_launches_as_rc_did.py`` on the
tree to record, which writes what it saw there and asserts nothing. Recorded on Linux, and run
there: a path, and which variables a launch on a Mac or on Windows adds, are that platform's on
both trees, so another platform would compare its own words with Linux's.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import types
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.services import persona_import
from tests.test_one_priority_order_across_agents import (  # noqa: F401 - fixture, by name
    _claude,
    machine,
)

_REAL_MANAGER = persona_import.draft_with_manager
_REAL_API = persona_import.draft_with_api
"""The engines themselves, captured before ``conftest.no_real_llm_import`` stands them aside
(as ``tests/test_persona_import.py`` does): here their call is a stand-in, so none runs."""

RECORDED = Path(__file__).parent / "fixtures" / "kimi_off" / "launches_rc_338eb5455.json"
RECORD_ENV = "KIMI_OFF_RECORD"

KIMI_BY_HAND = {
    "ANTHROPIC_BASE_URL": "https://api.kimi.com/coding/",
    "ANTHROPIC_MODEL": "k3.1-pro",
    "ANTHROPIC_SMALL_FAST_MODEL": "k3.1-pro",
    "ANTHROPIC_API_KEY": "sk-kimi-test-by-hand",
    "ANTHROPIC_AUTH_TOKEN": "sk-kimi-test-by-hand",
}
"""Kimi's routing as a shell set up by hand from Kimi's own guide carries it (fake key)."""

ENVIRONMENTS = {"clean": {}, "kimi by hand": KIMI_BY_HAND}

NOT_THE_SEAM = ("AISQUARE_AGENT_TREE", "AISQUARE_MANAGER_DIR")
"""Variables rc/kimi-0.10.3 adds to every agent's launch that are no part of Kimi's seam: the
board-security tree (#821, #847), which #126 takes out on its own. Left out of both sides."""

TEMP_VARS = ("TMPDIR", "TMP", "TEMP", "AISQUARE_OUTER_TMPDIR")
"""The agent's temporary folder (``services.agent_tmp``), which a launch gives it or not by the
length of the machine's temp path, not by anything of Kimi's. Left out, and its line too."""


def _normalised(text: str, roots: list[str]) -> str:
    for root in roots:
        text = text.replace(root, "<tmp>")
    text = text.replace(str(os.getpid()), "<pid>")
    return re.sub(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", "<uuid>", text)


ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
"""A terminal's escape: CI forces a terminal (``GITHUB_ACTIONS``), which styles what is said."""


def _said(output: str, roots: list[str]) -> list[str]:
    """What a command said, line by line, unstyled, its agent-temp line aside
    (:data:`TEMP_VARS`)."""
    return [
        _normalised(line, roots)
        for line in ANSI.sub("", output).splitlines()
        if line.strip() and not line.startswith("agent temp:")
    ]


def _words(output: str) -> list[str]:
    """A help page's words in reading order, as ``tests/test_release_stage._words`` reads one:
    unstyled, without typer 0.29's ``<type>`` labels (a column of their own, which moves where
    the help wraps) or the box. Drawn on :func:`_help_console`, so every typer gives the same."""
    text = re.sub(r"<[A-Za-z_]+>", " ", ANSI.sub("", output))
    return text.translate(str.maketrans("", "", "─│╭╮╰╯")).split()


def _help_console(monkeypatch: pytest.MonkeyPatch) -> None:
    """typer draws ``--help`` on one console on every machine, as ``test_release_stage``'s
    ``help_console`` has it: 100 columns, no colour, no forced terminal, a modern terminal's
    boxes."""
    import typer.rich_utils
    from rich.console import Console

    monkeypatch.setattr(
        typer.rich_utils,
        "_get_rich_console",
        lambda stderr=False: Console(
            width=100,
            color_system=None,
            force_terminal=False,
            legacy_windows=False,
            highlight=False,
            stderr=stderr,
        ),
    )


def _delta(before: dict[str, str], after: dict[str, str], roots: list[str]) -> dict[str, Any]:
    keys = (set(before) | set(after)) - set(NOT_THE_SEAM) - set(TEMP_VARS)
    return {
        "added": {
            k: _normalised(after[k], roots) for k in sorted(keys) if k in after and k not in before
        },
        "dropped": sorted(k for k in keys if k in before and k not in after),
        "changed": {
            k: _normalised(after[k], roots)
            for k in sorted(keys)
            if k in before and k in after and before[k] != after[k]
        },
    }


PROJECT = "project"
"""The folder every path runs in: a repository of its own with a fixed name, so the board a
launch names ("… on the project board…") is the same in any checkout (round 3 recorded the
checkout's own name: ``aisquare-cli`` here, ``rlx`` on CI)."""


def _in_a_project(monkeypatch: pytest.MonkeyPatch, tmp: Path) -> None:
    project = tmp / PROJECT
    project.mkdir()
    subprocess.run(["git", "init", "-q", str(project)], check=True, capture_output=True)
    monkeypatch.chdir(project)


def _observe(
    monkeypatch: pytest.MonkeyPatch, tmp: Path, extra: dict[str, str]
) -> dict[str, dict[str, Any]]:
    """Every path's observation, in ``extra``'s environment, run from :data:`PROJECT`."""
    monkeypatch.delenv("AISQUARE_EXPERIMENTAL_KIMI", raising=False)
    for name, value in extra.items():
        monkeypatch.setenv(name, value)
    _in_a_project(monkeypatch, tmp)
    roots = sorted({str(tmp), str(tmp.resolve())}, key=len, reverse=True)
    seen: dict[str, dict[str, Any]] = {}
    handed: list[tuple[list[str], dict[str, str]]] = []

    def took(_binary: str, argv: list[str], env: dict[str, str]) -> None:
        handed.append((list(argv), dict(env)))

    monkeypatch.setattr(import_module("aisquare.cli.launch"), "_exec", took)
    monkeypatch.setattr(import_module("aisquare.cli.accounts"), "_exec", took)
    managed = _claude("anthropic@example.com")
    runner = CliRunner()
    commands = {
        "launch coder": ["launch", "coder"],
        "launch coder --model opus": ["launch", "coder", "--model", "opus"],
        "launch coder --account 1": ["launch", "coder", "--account", "1"],
        "launch coder --account managed": ["launch", "coder", "--account", str(managed.slot)],
        "accounts run managed": ["accounts", "run", str(managed.slot)],
    }
    for name, command in commands.items():
        handed.clear()
        before = dict(os.environ)
        result = runner.invoke(app, command, env={"COLUMNS": "100"})
        seen[name] = {"exit": result.exit_code, "said": _said(result.output, roots)}
        if handed:
            argv, env = handed[0]
            seen[name]["argv"] = [_normalised(part, roots) for part in argv[1:]]
            seen[name].update(_delta(before, env, roots))
    _help_console(monkeypatch)
    helped = runner.invoke(app, ["accounts", "add", "--help"])
    seen["accounts add --help"] = {"exit": helped.exit_code, "words": _words(helped.output)}
    seen["persona manager engine"] = _manager_engine(monkeypatch, roots)
    seen["persona api engine"] = _api_engine(monkeypatch)
    return seen


class _Started(Exception):
    """Raised by the stand-in ``Popen``: the engine's call was made, nothing ran."""


def _manager_engine(monkeypatch: pytest.MonkeyPatch, roots: list[str]) -> dict[str, Any]:
    calls: list[tuple[list[str], dict[str, str]]] = []
    real = subprocess.Popen

    def popen(argv: list[str], *args: Any, **kwargs: Any) -> Any:
        if not Path(str(argv[0])).name.startswith("claude"):
            return real(argv, *args, **kwargs)  # git, and anything else but the agent
        calls.append((list(argv), dict(kwargs.get("env") or {})))
        raise _Started

    monkeypatch.setattr(subprocess, "Popen", popen)  # the module the engine calls it through
    before = dict(os.environ)
    try:
        _REAL_MANAGER("# a persona\n", condense=False)
    except _Started:
        pass
    except Exception as exc:  # the engine's own refusal: what it said
        return {"refused": _normalised(str(exc), roots)}
    if not calls:
        return {"started": False}
    argv, env = calls[0]
    picked = {k: v for k, v in env.items() if k.startswith(("ANTHROPIC_", "CLAUDE_"))}
    shell = {k: v for k, v in before.items() if k.startswith(("ANTHROPIC_", "CLAUDE_"))}
    return {
        "started": True,
        "argv": [_normalised(part, roots) for part in argv[1:]],
        **_delta(shell, picked, roots),
    }


def _api_engine(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Whether the API engine made its client (a stand-in, which stops it there)."""
    made: list[bool] = []

    class Anthropic:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            made.append(True)
            raise _Started

    sdk = types.ModuleType("anthropic")
    sdk.Anthropic = Anthropic  # type: ignore[attr-defined]
    # Every error class the engine names, none of which _Started is.
    sdk.__getattr__ = lambda name: type(name, (Exception,), {})  # type: ignore[method-assign]
    monkeypatch.setitem(sys.modules, "anthropic", sdk)
    try:
        _REAL_API("# a persona\n", condense=False, model="claude-sonnet-5-5")
    except _Started:
        pass
    except Exception as exc:
        return {"client made": bool(made), "refused": str(exc)}
    return {"client made": bool(made)}


@pytest.mark.skipif(sys.platform != "linux", reason="recorded on Linux (the module says why)")
@pytest.mark.parametrize("environment", sorted(ENVIRONMENTS))
def test_with_kimi_off_every_launch_path_hands_its_agent_what_rc_did(
    machine: Path,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    environment: str,
) -> None:
    seen = _observe(monkeypatch, tmp_path, ENVIRONMENTS[environment])
    record = os.environ.get(RECORD_ENV)
    if record:
        path = Path(record)
        whole = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        whole[environment] = seen
        path.write_text(json.dumps(whole, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        return
    recorded = json.loads(RECORDED.read_text(encoding="utf-8"))[environment]
    assert seen == recorded
