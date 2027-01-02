"""What rlx's plugin for opencode is told of a command an agent is about to run."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from aisquare.core.agent_adapters import kimi_asks, opencode_asks


@pytest.mark.parametrize(
    ("command", "found"),
    [
        ("git push --force origin main", kimi_asks.FORCE),
        ("git push origin --delete old && ls", kimi_asks.DELETE),
        ("gh pr merge 12 --squash", kimi_asks.MERGE),
        ("opencode api get /session", opencode_asks.OWN),
        ("cd /x && OPENCODE_DB=/y opencode run hello", opencode_asks.OWN),
        ("bash -c 'opencode serve --port 1'", opencode_asks.OWN),
        ("npx opencode-ai@latest service start", opencode_asks.OWN),
        ("/opt/bin/opencode", opencode_asks.OWN),
        ("opencode2 run hi", opencode_asks.OWN),
        ("npx @opencode/cli run hi", opencode_asks.OWN),
        ("npx -y @opencode/cli@2.7.0 run hi", opencode_asks.OWN),
        ("bunx @opencode/cli run hi", opencode_asks.OWN),
        ("npm exec @opencode/cli -- run hi", opencode_asks.OWN),
        ("npx --package=@opencode/cli@latest opencode2 run hi", opencode_asks.OWN),
        ("mise x npm:@opencode/cli -- opencode run hi", opencode_asks.OWN),
        ("npx @opencode/cli-linux-x64 run hi", opencode_asks.OWN),
        ("npx mine@npm:@opencode/cli run hi", opencode_asks.OWN),
        ("rlx accounts run 2", opencode_asks.RUNS),
        ("cd /x && asq --quiet accounts run 1 -- run hi", opencode_asks.RUNS),
        ("bash -c 'relax accounts --quiet run 2'", opencode_asks.RUNS),
        ("/x/bin/python3.12 -P -m aisquare accounts run 1", opencode_asks.RUNS),
        ("uv run rlx accounts run 1", opencode_asks.RUNS),
        (
            "git push -f origin x; opencode run y",
            f"{kimi_asks.FORCE} and {opencode_asks.OWN}",
        ),
    ],
)
def test_what_a_person_is_asked_about(command: str, found: str) -> None:
    answer = opencode_asks.answer(command)
    assert answer["found"] == found
    assert answer["refusal"].startswith(f"Not run. rlx asks a person before {found}, and ")


@pytest.mark.parametrize(
    "command",
    [
        "ls -la",
        "git push origin feature",
        "git commit -m 'opencode api'",
        "grep -rn opencode service",
        "opencode --version",
        "opencode models",
        "npx @opencode/cli --version",
        "npm exec @opencode/cli -- --version",
        "npx -p @opencode/cli opencode models",
        "npm install @opencode/plugin",
        "grep -rn '@opencode/cli' docs",
        "rlx accounts list",
        "rlx note 'how accounts run' --to manager",
        "npm run accounts run",
        "cat rlx accounts run",
        "cat opencode.json",
        "",
    ],
)
def test_ordinary_work_runs_unasked(command: str) -> None:
    assert opencode_asks.answer(command) == {}


def _asked(command: str, *how: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-P", *how],
        input=json.dumps({"command": command}),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        env={**os.environ, **env},
    )


def test_it_runs_before_every_command_so_it_loads_little() -> None:
    probe = (
        "import json, runpy, sys\n"
        "sys.argv = ['aisquare', 'hook', 'opencode-asks']\n"
        "try:\n"
        "    runpy.run_module('aisquare', run_name='__main__')\n"
        "except SystemExit:\n"
        "    pass\n"
        "heavy = {'typer', 'rich', 'pydantic', 'sqlite3', 'aisquare.cli', 'textual'}\n"
        "sys.stderr.write(json.dumps(sorted(heavy & set(sys.modules))))\n"
    )
    ran = _asked("git push -f origin x", "-c", probe)
    assert json.loads(ran.stderr) == [], ran.stderr
    assert json.loads(ran.stdout)["found"] == kimi_asks.FORCE


def test_its_answer_reaches_a_cp1252_pipe_whole() -> None:
    how = ("-m", "aisquare", "hook", "opencode-asks")
    ran = _asked("git push -f origin 東京", *how, PYTHONIOENCODING="cp1252")
    assert ran.returncode == 0, ran.stderr
    assert json.loads(ran.stdout)["found"] == kimi_asks.FORCE
