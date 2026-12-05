"""A run typed in an agent's tool shell starts without that agent's session (TP2, item 2).

An agent's launch sets its session in the environment (``tests/conftest.py``'s
:data:`~tests.conftest.AGENT_SESSION_ENV_VARS`, from ``core.spawn``'s own lists), and a run of
this suite started from the agent's tool shell inherited it. ``test_agent_tmp``'s launch by hand
then read the session's ``AISQUARE_OUTER_TMPDIR`` as its own outer ``TMPDIR`` and failed, so
every agent's gate ran with ``env -u AISQUARE_OUTER_TMPDIR``. conftest now takes the whole
session out before the first test.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from aisquare.core.spawn import OUTER_TMPDIR_ENV
from tests.conftest import AGENT_SESSION_ENV_VARS

ROOT = Path(__file__).resolve().parents[1]

SEES = (
    "import os, sys\n"
    "print(' '.join(name for name in sys.argv[1:] if name in os.environ) or 'none')\n"
)
"""Run in a child: which of the names it is handed its environment holds."""


def test_the_run_and_a_child_carry_no_agent_s_session() -> None:
    """None of the session's variables is in the run's environment, nor in a child's."""
    child = subprocess.run(
        [sys.executable, "-c", SEES, *AGENT_SESSION_ENV_VARS],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert [name for name in AGENT_SESSION_ENV_VARS if name in os.environ] == []
    assert child.stdout.split() == ["none"], child.stdout + child.stderr


def test_a_session_variable_a_test_sets_itself_reaches_it_and_its_child(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The planted check: the clearing is the run's start, never a test's. A variable a test
    sets on purpose (``monkeypatch.setenv``) is what the test and its child read."""
    for name in AGENT_SESSION_ENV_VARS:
        monkeypatch.setenv(name, f"set-by-the-test-{name.lower()}")
    child = subprocess.run(
        [sys.executable, "-c", SEES, *AGENT_SESSION_ENV_VARS],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert child.stdout.split() == list(AGENT_SESSION_ENV_VARS), child.stdout + child.stderr
    assert os.environ[OUTER_TMPDIR_ENV] == f"set-by-the-test-{OUTER_TMPDIR_ENV.lower()}"


def test_a_run_typed_in_an_agent_s_session_starts_without_it(tmp_path: Path) -> None:
    """This suite's pytest, started with every session variable set as an agent's tool shell
    sets it: the check above passes in that run, and so does ``test_agent_tmp``'s launch by
    hand, which read the session's outer ``TMPDIR`` as its own while it reached the run."""
    session = {name: f"decoy-{name.lower()}" for name in AGENT_SESSION_ENV_VARS}
    session[OUTER_TMPDIR_ENV] = str(tmp_path / "the-agent-s-outer-tmp")
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-p",
            "no:randomly",
            "-n",
            "0",
            "-q",
            "tests/test_the_run_is_no_agent_s_session.py::"
            "test_the_run_and_a_child_carry_no_agent_s_session",
            "tests/test_agent_tmp.py::"
            "test_a_launch_by_hand_runs_its_agent_in_a_private_dir_of_its_own",
        ],
        cwd=ROOT,
        env={**os.environ, **session},
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )

    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-3000:]
    assert " failed" not in run.stdout, run.stdout[-3000:]
