"""Every hook speaks UTF-8 on a cp1252 pipe, as the agent reading it does (#74, hub note #4415).

On native Windows a hook's stdin, stdout and stderr are pipes, and Python opens a pipe in the
ANSI code page (cp1252 in most installs), not in the UTF-8 Claude Code and Codex write and read.
``hook session-start`` printed its context with ``typer.echo``; the team block's ``Every ✓
prints a receipt`` raised ``UnicodeEncodeError``; the hook failed open, and every real Windows
fleet agent started with NO rlx context (found by 0.10.3's Windows parity tests). A prompt in a
script cp1252 lacks was refused on the way in the same way (``Ý`` is ``C3 9D`` in UTF-8, and
``0x9D`` is no cp1252 character).

``PYTHONIOENCODING=cp1252`` gives a child exactly those pipes on every platform, and
``CliRunner(charset="cp1252")`` gives them in process, so these fail on rc 6ea1120e everywhere,
not only on the Windows leg (which runs them over its own pipes too).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli import hook as hook_cli
from aisquare.cli.app import app
from aisquare.core.agent_adapters.claude_code import ClaudeCodeAdapter
from aisquare.core.store import store_session
from aisquare.services import agent_events
from aisquare.services import hooks as hooks_service
from aisquare.services import team as team_service
from tests.projects import add_project

CHECK = "\N{CHECK MARK}"
CONTEXT = f"<rlx> Every {CHECK} prints a receipt \N{BLACK HOURGLASS} waits on #3 → 東京 </rlx>"
"""A reply no cp1252 pipe can carry: the check mark and the hourglass the team block prints."""
PROMPT = f"naïve {CHECK} Ýes 東京"
"""A prompt cp1252 cannot even decode: ``Ý``'s second UTF-8 byte is 0x9D."""
REFUSED = f"{CHECK} refused \N{BLACK HOURGLASS}"
"""What a detached worker's refusal says, on stderr."""

#: Every subcommand of ``aisquare hook``, with the arguments it needs. A subcommand added
#: without a line here fails :func:`test_the_census_is_every_hook_subcommand`.
_ARGS: dict[str, list[str]] = {
    "session-start": [],
    "user-prompt-submit": [],
    "session-end": [],
    "stop": [],
    "stop-failure": [],
    "notification": [],
    "codex": [],
    "event": ["--agent", "claude-code"],
    "hand-over": ["sid"],
    "before-limit": ["sid"],
    "auto-stop": ["sid", "--after", "0", "--token", "t"],
    "compact-check": ["sid", "--cursor", "0", "--token", "t"],
    "wrap-up": ["sid"],
    "one-model": [],
    "held": ["--agent", "claude-code", "--command", "rlx share draft", "--file", "draft.json"],
    "kimi-asks": [],
    "opencode-asks": [],
}
#: The guards, which answer a tool call alone (``core.agent_adapters.kimi_asks``,
#: ``opencode_asks``): a payload with none gets no reply. tests/test_kimi_asks.py and
#: tests/test_opencode_asks.py run them on a cp1252 pipe with a command to refuse.
_GUARDS = {"kimi-asks", "opencode-asks"}
#: The detached workers, by the service each runs: they print nothing on stdout, and a
#: refusal is a line on stderr.
_DETACHED = {
    "hand-over": "hand_over",
    "before-limit": "before_limit_worker",
    "auto-stop": "auto_stop",
    "compact-check": "compact_check",
    "wrap-up": "wrap_up_check",
    "one-model": "one_model_worker",
}


def test_the_census_is_every_hook_subcommand() -> None:
    registered = {command.name for command in hook_cli.app.registered_commands}
    assert registered == set(_ARGS), "a hook subcommand this file does not run on cp1252 pipes"


@pytest.mark.parametrize("command", sorted(_ARGS))
def test_every_hook_subcommand_reads_and_writes_utf8_on_cp1252_pipes(
    command: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In process, each subcommand over cp1252 pipes: the payload's prompt arrives whole, the
    reply reaches stdout whole in UTF-8, a refusal reaches stderr whole, and nothing fails
    open. What each does is stood in for; what is under test is the pipes it prints to."""
    seen: list[dict[str, Any]] = []

    def handle(_adapter: object, payload: dict[str, Any], _home: object, **_: object) -> str:
        seen.append(payload)
        return CONTEXT

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError(REFUSED)

    monkeypatch.setattr(agent_events, "handle", handle)
    monkeypatch.setattr(  # ``held`` asks the adapter itself, and prints its refusal
        ClaudeCodeAdapter,
        "confined_reply",
        lambda self, payload, _commands, *, files: handle(self, payload, files),
    )
    for name in _DETACHED.values():
        monkeypatch.setattr(hooks_service, name, refuse)
    payload = {"session_id": "sid", "cwd": str(tmp_path), "prompt": PROMPT}

    result = CliRunner(charset="cp1252").invoke(
        app,
        ["hook", command, *_ARGS[command]],
        input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
    )

    # Replaced, not raised, so a code page's byte reads as a mismatch, not as this test's error.
    out = result.stdout_bytes.decode("utf-8", errors="replace").replace("\r\n", "\n")
    err = result.stderr_bytes.decode("utf-8", errors="replace")
    assert result.exception is None, err
    assert result.exit_code == 0, err
    if command in _DETACHED:
        assert out == ""
        assert REFUSED in err, err  # the fail-open line itself, whole, and no traceback
    elif command in _GUARDS:
        assert (out, err) == ("", "")
    else:
        assert "rlx:" not in err, err  # not failed open
        assert out == CONTEXT + "\n"
        assert [entry.get("prompt") for entry in seen] == [PROMPT]


# --- for real: a child over cp1252 pipes, as Windows starts a hook --------------------------


def _hook(command: str, payload: dict[str, Any], cwd: Path) -> subprocess.CompletedProcess[bytes]:
    """``python -m aisquare hook <command>`` over real pipes in cp1252, the test's own home and
    role inherited: its bytes in, its bytes out."""
    env = {k: v for k, v in os.environ.items() if k not in {"PYTHONUTF8", "PYTHONIOENCODING"}}
    env["PYTHONIOENCODING"] = "cp1252"
    return subprocess.run(
        [sys.executable, "-P", "-m", "aisquare", "hook", command],
        input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        capture_output=True,
        env=env,
        cwd=cwd,
        timeout=120,
        check=False,
    )


def _spoke(done: subprocess.CompletedProcess[bytes]) -> str:
    """Its stdout as UTF-8, once it exited 0 with nothing on stderr: no fail-open line, no
    traceback."""
    err = done.stderr.decode("utf-8", errors="replace")
    assert done.returncode == 0, err
    assert err == "", err
    return done.stdout.decode("utf-8", errors="replace").replace("\r\n", "\n")


def test_a_cp1252_pipe_gets_the_whole_session_start_context_and_the_turns_delta(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The defect as the hub found it: a team session's start, its block's ``✓`` and all,
    then a turn whose prompt and teammate update are outside cp1252."""
    work = tmp_path / "repo"
    work.mkdir()
    project = add_project(work)
    # A tester: its start pack has the line with the ``✓`` (a coder's no longer does, MS1).
    monkeypatch.setenv("AISQUARE_ROLE", "tester")
    sid = "cp1252-0000-0000-0000-000000000074"
    base = {"cwd": str(work), "session_id": sid}

    context = _spoke(_hook("session-start", {**base, "source": "startup"}, work))

    assert "<aisquare-team>" in context
    assert f"Every {CHECK} prints a receipt (seq N)" in context
    assert context.rstrip("\n").endswith("</aisquare-team>"), "the block reached its end"

    update = f"the cut is done {CHECK} 東京"
    team_service.add_note(update, cwd=work)
    delta = _spoke(_hook("user-prompt-submit", {**base, "prompt": PROMPT}, work))

    assert update in delta
    with store_session() as store:
        assert store.recent_prompts(project.id)[0].text == PROMPT
