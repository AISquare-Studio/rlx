"""Shared fixtures: isolated home directory, fresh runtime state, CLI runner.

Also the session-start check that this run is judging THIS tree — see
``_foreign_package_reason``. It lives here rather than in a test file because a
test only runs when it is selected, and the invocation that gets this wrong is
the narrow one nobody selects it with.
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import hashlib
import os
import shlex
import shutil
import sqlite3
import sys
import sysconfig
import tempfile
import time
import urllib.error
from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as metadata_version
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import urlsplit

import pytest
from typer.testing import CliRunner

import aisquare
from aisquare.core import agents as agent_core
from aisquare.core import code_index, experimental, insights, instance_scan, login_session, program
from aisquare.core.paths import HOME_ENV_VAR
from aisquare.core.spawn import (
    LAUNCH_PID_ENV,
    MARKER_ENV_VARS,
    OUTER_TMPDIR_ENV,
    TEAM_ENV_VARS,
    agent_identity_env_vars,
)
from aisquare.core.state import reset_state
from aisquare.models import ProjectInfo
from aisquare.services import ci_client, explainability_ops, store_broker
from aisquare.services import hooks as hooks_service
from aisquare.services import project as project_service
from tests import private_fleets, shards
from tests.keychain_guard import rlx_keychain_guard, rlx_network_guard
from tests.usage_stats_support import Machine, pin_hook_clock

KIMI_SWITCH_ENV = "AISQUARE_TEST_EXPERIMENTAL_KIMI"
"""``0`` runs the suite with native Kimi Code OFF, the state rlx ships in: a sweep of what
stands without it (``AISQUARE_TEST_EXPERIMENTAL_KIMI=0 pytest …``; the Kimi Code suites then
fail, as they ask for the agent). Unset, the suite runs with it on."""
KIMI_SWITCH = "0" if os.environ.get(KIMI_SWITCH_ENV, "").strip() == "0" else "1"

# The suite runs with native Kimi Code ON (`kimi_on`). In the process's own environment too:
# the Kimi suites ask the registry for its adapter as they are collected (`get_adapter` at a
# module's top), before any fixture runs, and a child a test starts inherits it.
os.environ[experimental.KIMI_ENV] = KIMI_SWITCH
# And with native opencode OFF, as it ships: its own suites turn it on. Said here, as an unset
# switch is asked of the config, and this import would read the home the shell names.
os.environ[experimental.OPENCODE.env] = "0"

SRC = Path(__file__).resolve().parents[1] / "src"


def _foreign_package_reason(module_file: str | Path | None, src: Path) -> str | None:
    """Why this run is not judging `src`, or None when it is.

    With the src layout, a pytest from a sibling interpreter resolves
    ``aisquare`` out of that interpreter's site-packages, so the suite grades a
    stale snapshot while appearing to grade the checkout. Both directions of
    that lie have now cost this project time: a false RED on 2026-08-07, when
    tests for new code failed against an old install; and a false GREEN, when a
    run against an installed copy passed and was reported as a gate.

    Measured on 2026-08-17 at 8fafdd4, in a fresh worktree with no ``.venv``:
    `PATH=$PWD/.venv/bin:$PATH` expands to a directory that does not exist, so
    PATH falls through to the pyenv shim. The FULL suite still fails loudly —
    17 collection errors, and `tests/test_packaging.py` asserts this same
    property — but `pytest tests/test_config.py` reported **5 passed** against
    the stale package, because that file does not select the guard. A subset run
    is what everyone types while iterating, so that is the hole this closes.

    ``module_file`` is ``aisquare.__file__``, which is ``None`` when the package
    resolved as a PEP 420 NAMESPACE package rather than a real one. @9bbc8ed7
    spotted that `Path(None)` raises, which in a session-start hook means pytest
    dies with a raw TypeError traceback — the least explanatory failure in the
    repo, produced by the one function whose whole job is to explain a failure.
    They could not construct a route to it; it is constructible, and the route is
    worth knowing. PEP 420 only forms a namespace package when NO regular
    ``aisquare/__init__.py`` exists anywhere on ``sys.path``, so an editable
    checkout can never reach it — the real package always wins, verified by
    putting a bare ``aisquare/`` directory FIRST on the path and watching
    ``__file__`` still resolve to ``src``. It takes no real package on the path
    at all, plus a namespace tree supplying the two modules this file imports at
    module level. Reproduced under ``python -S`` with exactly that: ``__file__``
    is None, these imports succeed, and the hook raises.
    """
    if module_file is None:
        return (
            "aisquare has no __file__, which means it resolved as a namespace "
            "package rather than a real one: there is no aisquare/__init__.py "
            f"anywhere on sys.path, and something is supplying its submodules.\n"
            f"This run cannot be grading {src}. Install the checkout — "
            'python3 -m venv .venv && ./.venv/bin/python -m pip install -e ".[dev]" '
            "— and check sys.path for a stray directory named aisquare."
        )
    resolved = Path(module_file).resolve()
    if resolved.is_relative_to(src):
        return None
    return (
        f"aisquare imported from {resolved}, not from {src}.\n"
        "This run would grade an installed copy rather than this checkout, so "
        "both a pass and a failure would be meaningless.\n"
        "Fix: create the venv and install into it — python3 -m venv .venv && "
        './.venv/bin/python -m pip install -e ".[dev]" — then run '
        "PATH=$PWD/.venv/bin:$PATH make check.\n"
        "Note that PATH=$PWD/.venv/bin:$PATH is NOT enough on its own: if "
        ".venv does not exist yet, that prefix is a non-existent directory and "
        "PATH falls through to whatever python comes next."
    )


def pytest_sessionstart(session: pytest.Session) -> None:
    """Refuse to grade the wrong tree, before a single test runs.

    The raw ``__file__`` is handed over unresolved on purpose: it can be None,
    and the checker is where that is handled and tested. Resolving here would put
    the one unguarded conversion outside everything that tests it.
    """
    reason = _foreign_package_reason(aisquare.__file__, SRC)
    if reason is not None:
        pytest.exit(reason, returncode=4)
    if _TEMP_PROBLEM is not None:
        pytest.exit(_TEMP_PROBLEM, returncode=4)
    # Here, not in a fixture: under xdist the controller runs no fixture, and makes the
    # basetemp in its own pytest_sessionstart, which is trylast (reviewer #3783).
    named = session.config.getoption("basetemp", None)
    if named is not None and inside(named, _DEVELOPERS_HOME):
        pytest.exit(
            f"--basetemp {named} is inside your home ({_DEVELOPERS_HOME}): no test's folder "
            "may be, or a markerless one resolves to the home as a project (#54). Name one "
            "outside it.",
            returncode=4,
        )
    # Once per run, in the process that starts it: an xdist worker's siblings are alive,
    # so a sweep there would find nothing more, only race the others for it.
    if not hasattr(session.config, "workerinput"):
        private_fleets.sweep_orphans()


def _sdk_installed() -> bool:
    """Whether the SDK distribution is present in THIS interpreter."""
    try:
        metadata_version("aisquare")
    except PackageNotFoundError:
        return False
    return True


_SDK_AT_START = _sdk_installed()


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Refuse to end a run that installed something into its own interpreter.

    ``sessionstart`` proves the run is grading this tree. Nothing proved it was
    still grading it at the end, and it was not: ``doctor --fix --yes`` used to
    reach ``pip install aisquare[explainability]``, three tests invoke that
    command, and the SDK shares this package's import name. The install landed
    in site-packages, which precedes the editable ``src`` on ``sys.path``, so
    from that moment every subprocess got a CLI with no ``aisquare.cli`` — 15
    failures, none of them in the test that caused it, and the venv stayed
    broken after pytest exited.

    Checked at the END rather than per-test because the mechanism is not
    specific to pip or to that command: anything that writes a distribution
    into ``sys.executable``'s environment invalidates the whole run, and the
    honest report is "these results do not describe this tree" rather than one
    unlucky test's traceback. Stated as a warning plus a non-zero status: the
    per-test failures are already loud, and this is the sentence that explains
    them.
    """
    # An xdist worker notes what it saw outside every test's home in its own process,
    # and only the controller prints the summary: hand it over (pytest_testnodedown).
    workeroutput = getattr(session.config, "workeroutput", None)
    if workeroutput is not None:
        workeroutput["outside_a_test"] = dict(_OUTSIDE_A_TEST)
    if _sdk_installed() and not _SDK_AT_START:
        session.exitstatus = max(exitstatus, 1)
        print(
            "\nFATAL: this run installed the 'aisquare' distribution into "
            f"{sys.executable}.\n"
            "It shares this package's import name, so every result after the "
            "install graded a shadowed CLI, and this environment is now broken "
            "for ordinary use.\n"
            "Recover with: pip uninstall aisquare\n"
            "Then find the caller — a test reaching a real install rather than "
            "a patched one."
        )


#: Every variable this package reads off the AMBIENT environment, cleared before
#: each test so the suite grades this tree rather than the shell that started it.
#: A module constant rather than an inline tuple because
#: ``tests/test_conftest_is_hermetic.py`` compares it against the product's own
#: lists — the four routing names below were missing for exactly as long as there
#: was nothing to compare against. The per-role families, which no list of names
#: can cover, are :data:`AMBIENT_ENV_PREFIXES` below.
AMBIENT_ENV_VARS = (
    # rlx's home by its own name (#30), which wins over the AISQUARE_HOME each test names:
    # a developer's RLX_HOME left set would put every test's files in their own home.
    "RLX_HOME",
    # Textual's start theme, which asq's restore ranks between a saved pick and rlx
    # (`cli.ui.theme.restore_theme`): left set, the tests of the default would start in
    # the developer's theme.
    "TEXTUAL_THEME",
    # Agent detection honours CLAUDE_CONFIG_DIR, and a developer running the
    # suite from inside a Claude session must never have tests write hooks into
    # their real config directory. In the tuple rather than on its own
    # `delenv` line so this really is the single answer to "what does the suite
    # clear" — the guards below read only this name, so a variable cleared
    # elsewhere would be reported as uncleared and send the reader to the wrong
    # file.
    "CLAUDE_CONFIG_DIR",
    # Its sibling: the two are what a Claude account IS for a launch
    # (`core.claude_accounts.LAUNCH_VARS`). A launch on the default account
    # restores the shell's own, and a sign-in window carries this process's
    # (`services.claude_accounts.carry_environment`), so a developer with a
    # second login exported would see its directory in both. The account tests
    # cleared it locally; this makes it the suite's answer rather than theirs.
    "CLAUDE_CODE_TMPDIR",
    # Where the plugin's launcher keeps uv's answers (`lifecycle.plugin_answers`) and
    # uv its cache (`install_route`). Left set, a test of `uninstall --purge` would
    # plan, and delete, the developer's own answers file.
    "XDG_CACHE_HOME",
    # The build the plugin's launcher runs in place of the pinned release. Left set by a
    # developer checking a wheel, the launcher tests would run their wheel where the
    # pinned release is expected.
    "AISQUARE_PLUGIN_FROM",
    # The copies of the shell's own two a launch onto a managed slot keeps
    # (`core.claude_accounts.PLAIN_VARS`). `plain_environment` reads them
    # whenever CLAUDE_CONFIG_DIR names a managed slot, which the account tests
    # set up, so a suite run from a fleet pane on one of the developer's slots
    # resolved slot 1 to THEIR directory: four tests went red, and the
    # hand-over test read that directory's login (review of #205, seventh
    # round).
    "AISQUARE_PLAIN_CLAUDE_CONFIG_DIR",
    "AISQUARE_PLAIN_CLAUDE_CODE_TMPDIR",
    # Codex's CLAUDE_CONFIG_DIR, and the coding-agent family a launch or an operator
    # chose (`services.agent_launch`): a suite run from inside a Codex session, or a
    # fleet pane, would otherwise detect, connect and launch THEIR agent.
    "CODEX_HOME",
    # Kimi Code's, and what it sets in its tools' shells: a suite run from a Kimi Code
    # session would otherwise read and write the developer's own home.
    "KIMI_CODE_HOME",
    "KIMI_CODE_SESSION_ID",
    "KIMI_CODE_WORKSPACE_ID",
    "AISQUARE_CODING_AGENT",
    "AISQUARE_LAUNCH_AGENT",
    "AISQUARE_LAUNCH_ID",
    "AISQUARE_LAUNCH_PID",
    # The tree an agent's launch names it (`core.spawn.AGENT_TREE_ENV`, #103): a suite run
    # from an agent's tool shell would read every `--detail-file` of a test only there.
    "AISQUARE_AGENT_TREE",
    # And a manager's own state folder beside it (`core.spawn.MANAGER_DIR_ENV`, #104).
    "AISQUARE_MANAGER_DIR",
    # Claude Code's override of the directory its macOS Keychain item is keyed on
    # (`core.claude_accounts.keychain_service`), which it hands to the teammates it
    # spawns: a suite run from one of those would name every account's item after it.
    "CLAUDE_SECURESTORAGE_CONFIG_DIR",
    # Claude Code hands it to the MCP servers it starts, and to every shell a session runs.
    # Nothing reads it any more (#48's naming went with option A), but a suite run from
    # inside Claude Code should still see the same environment as one run from a terminal.
    "CLAUDE_CODE_SESSION_ID",
    # Claude Code's own pid, given to its hooks and to every shell a session runs: the pid
    # `mcp_host.register` records at SessionStart. A suite run from inside Claude Code would
    # register the real Claude Code process as the host of every test session, and the
    # tests that hand `register` a pid of their own would not be the only ones to.
    "CLAUDE_PID",
    "AISQUARE_TEAM",
    "AISQUARE_ROLE",
    # Exported by `launch --persona`; a fleet agent running the suite has one.
    "AISQUARE_PERSONA",
    # Exported on every fleet window since P1 WS-2 (#279): a reviewer running the suite
    # reads the board as `none`, and every delta test read nothing.
    "AISQUARE_BOARD_CONTEXT",
    # The agent's own temporary directory's key and the TMPDIR its launch inherited, the
    # last two variables of a fleet window's seat (`spawn.TEAM_ENV_VARS`, `OUTER_TMPDIR_ENV`).
    # Left set, `test_agent_tmp`'s launch by hand took the session's outer TMPDIR for its
    # own (#8068). `AGENT_SESSION_ENV_VARS` below already takes both out of the run when
    # conftest loads, for every child too; here they are cleared per test as well, so this
    # tuple stays the one answer the guards read (TP2, #8132).
    "AISQUARE_TMP_KEY",
    "AISQUARE_OUTER_TMPDIR",
    # Read off the ambient env by `services/mcp_server.py` to attribute remote
    # calls — same family as the two above, and missed for the same reason.
    "AISQUARE_SERVE_CLIENT",
    "AISQUARE_SERVE_ROLE",
    # `aisquare serve`'s --port and --close-after, read through typer's
    # `envvar=` rather than `os.environ`, so a sweep for the latter misses them.
    # Measured: AISQUARE_SERVE_PORT=1 in the shell fails test_serve.py's
    # show-token tests, which print the port a client should dial.
    "AISQUARE_SERVE_PORT",
    "AISQUARE_SERVE_CLOSE_AFTER",
    # `aisquare remote serve`'s --port (`status` and `regenerate-password` read it
    # too, for their link), --auto-off and --public-url, the same typer `envvar=`
    # kind; the last is also the static domain the TUI's ngrok serves on
    # (`services.ngrok_tunnel.NGROK_URL_ENV`), which an operator with a reserved
    # domain keeps exported. Measured: AISQUARE_REMOTE_AUTO_OFF=1 and
    # AISQUARE_REMOTE_NGROK_URL set in the shell fail test_remote_server.py's
    # serve test, which asserts the hour of auto-off and no public URL.
    "AISQUARE_REMOTE_PORT",
    "AISQUARE_REMOTE_AUTO_OFF",
    "AISQUARE_REMOTE_NGROK_URL",
    # The token Remote's bundled ngrok signs in with first (`services.ngrok_sdk`). Left
    # set by a developer who uses ngrok, a test that starts a tunnel had it to sign in with.
    "NGROK_AUTHTOKEN",
    "AISQUARE_TEAM_HUB",
    "AISQUARE_TEAM_DELTA",
    "AISQUARE_TEAM_LEASE_MIN",
    "AISQUARE_DB_BUSY_MS",
    "AISQUARE_HARNESS_PROBE",
    "AISQUARE_EFFORT",
    "AISQUARE_EFFORT_PLANNER",
    "AISQUARE_EFFORT_CODER",
    "AISQUARE_EFFORT_RUNNER",
    "AISQUARE_EFFORT_VALIDATOR",
    "CLAUDE_EFFORT",
    # A fleet agent's identity, and the process behind it. Both are ambient
    # for a developer running the suite from inside a fleet pane or from
    # inside Claude Code (which exports CLAUDE_PID to every subprocess) —
    # left set, every session start would resolve THEIR row and THEIR pid.
    "AISQUARE_FLEET_AGENT",
    "CLAUDE_PID",
    # The marks an agent leaves on the processes it starts (Claude Code's on every one,
    # Codex's on its tools' shells): with either set, `core.prompt_origin` reads this
    # process as an agent's, and `aisquare board` prints the agents' block, not a
    # person's board (B1 #14). CI has neither; a suite run inside an agent had both.
    "CLAUDECODE",
    "CODEX_THREAD_ID",
    "AISQUARE_MODEL_PLANNER",
    "AISQUARE_MODEL_CODER",
    "AISQUARE_MODEL_RUNNER",
    "AISQUARE_MODEL_VALIDATOR",
    # The executable every role launches on unless something more specific
    # names one (`core.harness.resolve_binary`). Left set, `launch` and
    # `fleet spawn` resolve the developer's wrapper instead of the default —
    # measured: test_role_profile.py's launch tests fail with it exported.
    "AISQUARE_AGENT_BIN",
    "ANTHROPIC_MODEL",
    "CLAUDE_CODE_SUBAGENT_MODEL",
    "ANTHROPIC_DEFAULT_FABLE_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    # An operator's shell has these sourced from their explainability env
    # file; leaving them set would resolve THEIR gateway and key inside the
    # suite, so "this target is unconfigured" would pass or fail depending
    # on whose terminal ran it.
    "AISQUARE_EXPLAINABILITY_TARGET",
    "EXPLAINABILITY_GATEWAY_URL",
    "EXPLAINABILITY_API_KEY",
    # The same file's inbox path: `_init_sdk` keeps an operator's instead of
    # pinning one under the isolated home. Its AISQUARE_AGENT_NAME and
    # EXPLAINABILITY_AGENTS are not here because this package never reads them
    # — only the SDK does, and the checkout the suite grades cannot have the
    # SDK installed beside it (`services.explainability.EDITABLE_INSTALL_HINT`).
    "EXPLAINABILITY_INBOX_PATH",
    # The escape hatch that keeps `--session-id` out of the agent's argv. An
    # operator who turned pinning off would fail every test asserting a pinned
    # launch — measured on test_role_profile.py's
    # test_an_unbound_role_still_gets_its_id_pinned.
    "AISQUARE_PIN_SESSION_ID",
    # The routing half, and the half that was missing. Two mechanisms read these
    # and both do the right thing on finding them set, which is what made the
    # omission invisible: `core.harness.interfering_env` REPORTS them, and
    # `wire_session` STANDS DOWN — "already set — not overriding your routing,
    # launching untraced". So a test asserting an unpinned model or a traced
    # launch passed in CI and failed for anyone whose shell had them.
    #
    # EVERY Claude Code session exports ANTHROPIC_BASE_URL — that is, the
    # machine of anyone who develops this with an agent. Measured here: the four
    # tests named in tests/test_conftest_is_hermetic.py fail with these set and
    # pass with them unset, on one tree, one commit, one machine.
    "ANTHROPIC_BASE_URL",  # both mechanisms
    "ANTHROPIC_CUSTOM_HEADERS",  # wire_session
    "CLAUDE_CODE_USE_BEDROCK",  # interfering_env
    "CLAUDE_CODE_USE_VERTEX",  # interfering_env
    # The MARKER half of a tracing identity (core.spawn.MARKER_ENV_VARS).
    # `core.insights.run_key` files every insight under AISQUARE_PIPELINE_ID
    # when it is set, so a suite run from inside a traced session grades
    # whoever launched it. This is the likeliest name of all to be set for the
    # audience above: a traced `aisquare launch` / `team spawn` exports it into
    # every child, and the fleet's tmux server hands its environment to every
    # window it opens.
    "AISQUARE_PIPELINE_ID",
    "AISQUARE_TRACE_AGENT_NAME",
    # The third. `MARKER_ENV_VARS` "went from two names to three once, and the
    # copies that were prose rather than reads had to be chased down one at a
    # time" — its own words. This tuple was one of those copies, and the guard
    # below is what made it a read: it named this variable on merging main
    # without anyone going looking.
    "AISQUARE_RUN_TRACE_ID",
    # A sign-in token in the operator's shell would make every test run as them.
    "AISQUARE_TOKEN",
    # What `core.browser.open_url` launches. Its `is_headless` also reads CI,
    # DISPLAY and WAYLAND_DISPLAY, and those stay out on purpose: it answers
    # "headless" whenever stdout is not a terminal, and under CliRunner or
    # pytest's capture it never is, so no command a test runs can reach a browser
    # whatever they say — the tests of the detection itself pass an environ.
    # Clearing CI would cost something: pytest reads it while it explains a
    # failing assert, and it is why CI's log shows the whole diff rather than a
    # truncated one.
    "BROWSER",
    # `core.browser.REMOTE_MARKERS`, which `is_headless` reads as well. They are
    # cleared for the clipboard (`core.clipboard.session_is_remote`): a suite run
    # over SSH or in a Codespace would see every native-clipboard test's copy as
    # remote, and skip the tool it asserts was run.
    "SSH_CONNECTION",
    "SSH_TTY",
    "CODESPACES",
    # The CI test bed's switches. An operator who has them exported would
    # otherwise run the suite's hooks against THEIR endpoint, with THEIR
    # token — measured once: four real POSTs to a listener during a green
    # run. Off is the state every test starts from; tests opt in. The
    # staging override is cleared with them: left set, it would turn every
    # direct_api descriptor a test serves into one that delivers.
    "AISQUARE_CI",
    "AISQUARE_CI_URL",
    "AISQUARE_CI_KEY",
    "AISQUARE_CI_RUN",
    "AISQUARE_CI_DELIVERY_OVERRIDE",
    # Read off the ambient env, and none of them fails the suite TODAY — swept
    # out of `src/` rather than waited for, because the docstring above claims
    # completeness and two guards now read this tuple, so a claim that is only
    # nearly true is worse than one that is checked.
    "XDG_CONFIG_HOME",  # diagnostics: resolves the developer's real gh config dir
    "GH_CONFIG_DIR",  # same
    "GH_TOKEN",  # diagnostics: "gh is not authenticated" by whose shell
    "GITHUB_TOKEN",  # same
    "EDITOR",  # core.editor: a seam that escapes its patch launches the real one
    "VISUAL",  # same
    "TERM",  # rendering assertions vary by terminal
    # What a copy's toast says becomes of an OSC 52 (`core.clipboard.osc52_terminal`):
    # the tests that ask it, with the real classifier back, would read the terminal
    # that ran the suite — Terminal.app's "did not reach the clipboard", or kitty's
    # "copied" where an unnamed terminal's hedge is asserted. TMUX and TERM, which it
    # reads too, are above.
    "TERM_PROGRAM",
    "LC_TERMINAL",
    "KITTY_WINDOW_ID",
    "WT_SESSION",
    "STY",
    "TMUX_TMPDIR",  # core.tmux socket path
    "TMUX",  # services.fleet: shutdown's "inside the fleet's own server" guard
    # How a terminal renders. Read by the libraries rather than by `src/`, which
    # is why the sweep above missed them: every rich Console reads them when it
    # is built — `core.console` builds one per call, typer one per help or error
    # panel — and textual's App reads NO_COLOR. Measured on 0941fd0 in the
    # gate's clean env: COLUMNS=40 fails 11 tests (panels and tables wrap at 40
    # and split the sentences they assert), NO_COLOR=1 fails two in
    # test_terminal_pane.py (the pane renders monochrome). The rest fail nothing
    # today (measured) and are the same Console's height, colour and terminal
    # switches; COLORTERM is TERM's partner in choosing a colour system. typer
    # reads FORCE_COLOR, PY_COLORS and GITHUB_ACTIONS once, at import, before
    # any fixture can clear them — which is why `tests/rendered.py` strips
    # styling at the assert site.
    "COLUMNS",
    "LINES",
    "NO_COLOR",
    "FORCE_COLOR",
    "COLORTERM",
    "TTY_COMPATIBLE",
    "TTY_INTERACTIVE",
)

#: The per-role FAMILIES the harness reads — ``<PREFIX><ROLE>`` for whatever role
#: it is asked about (``core.harness._bin_env_var``, ``role_model_override``,
#: ``role_effort_override``). A team profile can bind a role no list knows, and
#: ``code-reviewer`` reads ``AISQUARE_BIN_CODE_REVIEWER``, so no tuple of names
#: can be complete: ``isolated_home`` clears every ambient name under these. The
#: MODEL and EFFORT names spelled out above predate this and cover four of
#: ``cli.launch.ROLES``' eight roles; tester, reviewer, manager and ui-tester
#: were read and not cleared.
AMBIENT_ENV_PREFIXES = ("AISQUARE_BIN_", "AISQUARE_MODEL_", "AISQUARE_EFFORT_")

#: An agent's session, as rlx's own code names it (TP2, item 2): the seat a fleet window is
#: given (``TEAM_ENV_VARS``: its board, role, persona and temporary directory's key), its
#: launch (``MARKER_ENV_VARS`` and the launch's pid), the ``TMPDIR`` that launch inherited
#: (``OUTER_TMPDIR_ENV``), each agent's process identity (``agent_identity_env_vars``:
#: ``CLAUDECODE``, ``CODEX_THREAD_ID``, …), a sandboxed launch's broker (its directory and
#: nonce, "in the agent's environment and so its tools' shells") and the deployment a window
#: is given (``AISQUARE_EXPLAINABILITY_TARGET``, blank for none). A run typed in an agent's
#: tool shell inherited them. ``isolated_home`` clears most only while a test runs, keeps the
#: temporary directory's as it found them, and no session fixture or child gets its clearing:
#: ``test_agent_tmp``'s launch by hand read the session's ``AISQUARE_OUTER_TMPDIR`` as its
#: own outer ``TMPDIR``. The run is no agent's session, so they leave its environment before
#: its first test, for it and every child. A test that needs one sets it, and its own wins.
#: Not here, each on purpose: the home a window is given (the run names its own, and the
#: guard refuses the shell's: :data:`SHELL_HOME`), the experimental switches (a person's
#: choice, which their own fixtures clear), and what is never in an agent's shell (the
#: ``AISQUARE_BROKERED_*`` of a command a broker runs, the launch's settings layer).
AGENT_SESSION_ENV_VARS = tuple(
    dict.fromkeys(
        (
            *TEAM_ENV_VARS,
            *MARKER_ENV_VARS,
            LAUNCH_PID_ENV,
            OUTER_TMPDIR_ENV,
            *agent_identity_env_vars(),
            store_broker.DIR_ENV,
            store_broker.NONCE_ENV,
            explainability_ops.TARGET_ENV_VAR,
        )
    )
)
for _name in AGENT_SESSION_ENV_VARS:
    os.environ.pop(_name, None)

#: The Keychain guard's directory (``tests/keychain_guard``): first on every child's
#: ``PYTHONPATH``, so its ``sitecustomize`` installs the guard there (:func:`keychain_guard`).
KEYCHAIN_GUARD_DIR = str(Path(__file__).resolve().parent / "keychain_guard")
#: What the suite's ``.pth`` runs in a ``python -E`` child, to install the network guard there
#: (:func:`network_guard`; ``tests/keychain_guard/rlx_network_guard.py``).
NETWORK_GUARD_BOOT = str(Path(KEYCHAIN_GUARD_DIR) / "network_guard_boot.py")

#: The rlx home the shell named, if it named one. The run never uses it: it names its own for
#: wherever no test's own home is in force (:func:`home_outside_a_test`), and the guard refuses
#: this one (:data:`_GUARDED`).
SHELL_HOME: str | None = os.environ.get("RLX_HOME") or os.environ.get(HOME_ENV_VAR) or None

#: The developer's home directory as the run found it, and which project markers
#: (``core.workspace.ROOT_MARKERS``) it held already: one that appears in it during the
#: run is named in the summary (:func:`pytest_terminal_summary`).
_DEVELOPERS_HOME = Path.home()
_DEVELOPERS_USERPROFILE = os.environ.get("USERPROFILE")

#: A folder outside the developer's home the run may take for its temp root (#54 round 2).
TEMP_ROOT_VAR = "RLX_TESTS_TEMP"


def inside(path: str | os.PathLike[str], home: str | os.PathLike[str]) -> bool:
    """Whether ``path`` is ``home`` or under it, both resolved, with case folded where the
    platform folds it (macOS, Windows)."""
    try:
        one, top = (os.path.normcase(os.path.realpath(p)) for p in (path, home))
    except (OSError, ValueError):
        return False
    if sys.platform == "darwin":
        one, top = one.casefold(), top.casefold()
    return one == top or one.startswith(top.rstrip(os.sep) + os.sep)


def temp_candidates(environ: Mapping[str, str]) -> list[str]:
    """Where the run's temp root may go, in order: :data:`TEMP_ROOT_VAR`, the developer's
    pick; then ``/tmp`` and ``/var/tmp`` on POSIX, or on Windows the system drive's
    ``\\rlx-tests`` and CI's ``RUNNER_TEMP``."""
    found = [environ.get(TEMP_ROOT_VAR, "")]
    if os.name == "nt":
        drive = environ.get("SystemDrive", "C:")
        found += [os.path.join(drive + os.sep, "rlx-tests"), environ.get("RUNNER_TEMP", "")]
    else:
        found += ["/tmp", "/var/tmp"]
    return [candidate for candidate in found if candidate]


def temp_root_outside(home: Path, current: str, candidates: Sequence[str]) -> str | None:
    """The temp root for a run whose temp dir is ``current``: ``current`` itself when it lies
    outside ``home``, else the first of ``candidates`` outside it that can be made and written;
    ``None`` when none can."""
    if not inside(current, home):
        return current
    for candidate in candidates:
        if inside(candidate, home):
            continue
        try:
            os.makedirs(candidate, exist_ok=True)
        except OSError:
            continue
        if os.access(candidate, os.W_OK):
            return candidate
    return None


def temp_problem(home: Path, current: str) -> str:
    """Why the run refuses to start when its temp dir is in the home and none outside it can be
    had: what the developer can do about it."""
    return (
        f"The run's temp dir, {current}, is inside your home ({home}), and no folder outside it "
        f"could be made for the run. Inside the home, a test's markerless folder resolves to "
        f"the home itself as a project (core.workspace walks up past the test's own HOME), so "
        f"the suite refuses to run there (#54). Set {TEMP_ROOT_VAR} to a folder outside your "
        f"home, such as C:\\rlx-tests or /tmp/rlx-tests."
    )


#: The temp dir the run found (``PYTEST_DEBUG_TEMPROOT`` wins in pytest, as here), and the one
#: it takes: the same unless that was inside the developer's home, which it never may be
#: (#54 round 2, reviewer #3717). In the home (Windows' ``%TEMP%`` always; a POSIX
#: ``TMPDIR`` under ``~/.rlx``, as #57 gives agents) a test's markerless folder walked up past
#: the test's own ``HOME`` to the real one, and ``core.workspace`` took the real home, with
#: its dotfiles ``.git``, for the project. Moved before pytest makes its basetemp, and told
#: to every child.
_SYSTEM_TEMP = os.environ.get("PYTEST_DEBUG_TEMPROOT") or tempfile.gettempdir()
_TEMP_ROOT = temp_root_outside(_DEVELOPERS_HOME, _SYSTEM_TEMP, temp_candidates(os.environ))
_TEMP_PROBLEM = None if _TEMP_ROOT is not None else temp_problem(_DEVELOPERS_HOME, _SYSTEM_TEMP)
if _TEMP_ROOT is not None and _TEMP_ROOT != _SYSTEM_TEMP:
    for _name in ("TMPDIR", "TEMP", "TMP"):
        os.environ[_name] = _TEMP_ROOT
    os.environ.pop("PYTEST_DEBUG_TEMPROOT", None)
    tempfile.tempdir = _TEMP_ROOT
#: git never looks in the developer's home, or above it, for a repository: a git a test (or
#: its child) runs where it finds none of its own stops below the home, whose dotfiles
#: ``.git`` would otherwise be the answer.
_SHELLS_CEILING = filter(None, os.environ.get("GIT_CEILING_DIRECTORIES", "").split(os.pathsep))
GIT_CEILING = os.pathsep.join(dict.fromkeys([str(_DEVELOPERS_HOME), *_SHELLS_CEILING]))
os.environ["GIT_CEILING_DIRECTORIES"] = GIT_CEILING

#: Where the native suites' homes go: a folder outside every agent sandbox's temporary roots
#: (``/tmp``, ``$TMPDIR``). ``RLX_TESTS_NATIVE_HOMES`` names one; CI's ``RUNNER_TEMP`` is one.
#: Under the run's temp root, a real Codex's launch is refused, rightly: the hooks' interpreter
#: (a system Python, not a venv) loads ``$HOME``'s user site, which that sandbox could write
#: (``store_broker.install_inside``; #646's run 46097597808, every Codex native job).
NATIVE_HOMES = os.environ.get("RLX_TESTS_NATIVE_HOMES") or os.environ.get("RUNNER_TEMP") or None

#: What the suite's guard refuses to let any test or child open, list or change (#54): the real
#: home's ``.claude*``, ``.codex*``, ``.aisquare`` and ``.rlx``, and the Claude Code, Codex and
#: rlx directories the shell named, as the run found them. Every test's ``HOME`` is its own
#: (:func:`isolated_user_home`), so nothing should look there; the guard proves nothing does.
_GUARDED = rlx_keychain_guard.guarded_paths(_DEVELOPERS_HOME, os.environ)
#: The run's own roots, never refused even inside a guarded directory, and where a stand-in
#: ``claude`` or ``codex`` may live: the temp dir (every ``tmp_path``), ``/tmp`` (the private
#: tmux folders, ``tests/private_fleets.py``, where ``no_real_fleet`` puts its stand-ins) and
#: this checkout.
_RUN_ROOTS = [tempfile.gettempdir(), "/tmp", str(SRC.parent)]
if NATIVE_HOMES is not None:
    _RUN_ROOTS.append(os.path.join(NATIVE_HOMES, "rlx-native-homes"))
rlx_keychain_guard.configure(_GUARDED, _RUN_ROOTS, real_home=_DEVELOPERS_HOME)
rlx_keychain_guard.install()

#: The variables that name a user's home: ``HOME``, and on Windows ``USERPROFILE``, which is
#: the one ``Path.home()`` reads there.
USER_HOME_VARS = ("HOME", "USERPROFILE") if os.name == "nt" else ("HOME",)
#: The test files that exist to run the real ``claude``, ``codex``, ``kimi`` and ``opencode``
#: (the native suites, as ``tests/run_claude_native.py``, ``run_codex_native.py``,
#: ``run_kimi_native.py`` and ``run_opencode_native.py`` select them).
NATIVE_SUITES = (
    "test_claude_native",
    "test_codex_native",
    "test_kimi_native",
    "test_opencode_native",
)
#: The one test file that may ask for :func:`real_home`: the opt-in real-account e2e.
REAL_HOME_FILES = frozenset({"test_cross_account_e2e.py"})
#: The opt-in live tests on another model provider's account, which run the real ``claude``
#: against that provider beside the native suites, not among them: a native module that skips
#: fails CI (``tests/run_claude_native.py``), and these skip without their key. Each by name.
LIVE_PROVIDER_FILES = frozenset({"test_kimi_live_e2e.py", "test_kimi_release_smoke.py"})
#: The test files whose tests, and their children, may reach the network (#80), each by its
#: exact name: the native suites, which drive the real Claude Code and Codex, and the opt-in
#: real-account e2e. A new file is added here on purpose, never let in by a prefix (reviewer
#: #5256, minor 4). Every other test reaches no host but this machine (:func:`no_real_network`).
NETWORK_FILES = frozenset(
    {
        "test_claude_native.py",
        "test_claude_native_accounts.py",
        "test_claude_native_fleet.py",
        "test_claude_native_kimi_fleet.py",
        "test_claude_native_transcript.py",
        "test_codex_native.py",
        "test_codex_native_295_296.py",
        "test_codex_native_fleet_captain.py",
        "test_codex_native_sharing.py",
        "test_codex_native_spawn_args.py",
        *REAL_HOME_FILES,
        *LIVE_PROVIDER_FILES,
    }
)


def network_allowed(file_name: str) -> bool:
    """Whether the tests of ``file_name`` may reach the network (:data:`NETWORK_FILES`)."""
    return file_name in NETWORK_FILES


def _may_ask(request: pytest.FixtureRequest, fixture: str, allowed: bool) -> None:
    """Fail the asking test, at setup, unless its file is on ``fixture``'s allow-list: enforced
    here, by the file's name, not by reading the source (reviewer #3717, minor 1)."""
    if allowed:
        return
    who = ", ".join(sorted(REAL_HOME_FILES))
    if fixture != "real_home":
        live = ", ".join(sorted(LIVE_PROVIDER_FILES))
        native = "the native suites' files (test_claude_native*, test_codex_native*)"
        who = f"{native}, {live} and {who}"
    pytest.fail(
        f"{request.node.nodeid} may not ask for {fixture}: only {who} may (tests/conftest.py)",
        pytrace=False,
    )


_ROOT_MARKERS = (".git", ".hg", ".aisquare")
_MARKERS_AT_START = frozenset(m for m in _ROOT_MARKERS if (_DEVELOPERS_HOME / m).exists())
_RUN_HOME: list[Path] = []
_OUTSIDE_A_TEST: dict[str, str] = {}
"""What appeared outside every test's own home, and the test that had just ended."""


@pytest.fixture(scope="session", autouse=True)
def _home_of_the_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The user's home wherever no test's own is in force: a directory of the run's, never the
    developer's (#54). Named to sort first among the session's autouse fixtures (pytest takes
    them alphabetically), so none of them sees the real home.

    ``HOME`` (and ``USERPROFILE`` on Windows) is the run's, and the Claude Code and Codex
    directories the shell named are cleared: a module-scoped fixture, or a thread a test left
    running, finds no signed-in account, so it never asks the Keychain for one. What the run's
    children are told to guard (:data:`_GUARDED`) and where its own roots are goes into the
    environment for the guard's ``sitecustomize``. Left as is at the end, as
    :func:`home_outside_a_test` leaves its home, for what still runs at the interpreter's exit.
    """
    basetemp = tmp_path_factory.getbasetemp()  # never in the home (pytest_sessionstart)
    home = tmp_path_factory.mktemp("user-home-outside-a-test", numbered=False)
    for name in USER_HOME_VARS:
        os.environ[name] = str(home)
    for name in rlx_keychain_guard.REAL_DIR_VARS:
        if name not in (HOME_ENV_VAR,):  # the rlx home is home_outside_a_test's to name
            os.environ.pop(name, None)
    run_roots = [*_RUN_ROOTS, str(basetemp)]
    rlx_keychain_guard.configure(_GUARDED, run_roots, real_home=_DEVELOPERS_HOME)
    os.environ[rlx_keychain_guard.REAL_HOME_VAR] = str(_DEVELOPERS_HOME)
    os.environ[rlx_keychain_guard.GUARDED_VAR] = os.pathsep.join(_GUARDED)
    os.environ[rlx_keychain_guard.ALLOWED_VAR] = os.pathsep.join(run_roots)
    os.environ.pop(rlx_keychain_guard.AGENTS_VAR, None)
    return home


@pytest.fixture(scope="session", autouse=True)
def home_outside_a_test(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The home ``aisquare_home()`` names wherever no test's own home is in force.

    ``isolated_home`` names a home for each test, and its ``monkeypatch`` takes it away
    again at teardown, but what a test started can outlive it: the needs watcher's scan
    runs on past its lifespan's five-second join, and the R panel's writer thread runs
    the writes still queued on it. Between two tests ``AISQUARE_HOME`` was unset, so
    what they read and wrote then went to ``~/.aisquare``: the developer's own home, and
    on Windows ``%USERPROFILE%``, which holds ``%TEMP%`` and so every ``tmp_path``. Once
    anything of theirs landed there with no ``config.toml``, ``context.db`` or
    ``agents.json`` beside it (a ``remote-needs.json``, a ``state.json``), the marker
    walk took it for a project's ``.aisquare``, and every markerless directory of every
    later test resolved to the user's home as its project root: 49 failures and errors
    on the windows-latest leg of #243, in tests that never started a Remote.

    So the run names a home of its own, in its own temp tree beside the tests' and above
    none of them, for module-scoped fixtures and for what outlives a test. Left set at
    the end on purpose: the panel's writer thread is joined at the interpreter's exit,
    and what it still had to write lands here, not in the developer's home.

    A home the shell named is NOT kept, and ``RLX_HOME``, which wins over this, is cleared
    (:func:`_home_of_the_run`). Run from a fleet pane, that home is the fleet's live one, and
    what a test left running wrote into it (#54). It is guarded instead (:data:`_GUARDED`):
    on CI's two ambient legs (py3.11 and py3.13), which name a configured home, a fixture or
    module that still reads it, by a path taken at import, is refused and named, which is
    the leak those legs exist to catch.
    """
    home = tmp_path_factory.mktemp("home-outside-a-test", numbered=False)
    os.environ[HOME_ENV_VAR] = str(home)
    _RUN_HOME.append(home)
    return home


def pytest_runtest_logfinish(nodeid: str, location: tuple[str, int | None, str]) -> None:
    """Note what appeared outside every test's own home by the time ``nodeid`` ended."""
    appeared: list[Path] = []
    for home in _RUN_HOME:
        with contextlib.suppress(OSError):  # a run home something removed holds nothing
            appeared += home.iterdir()
    appeared += [
        _DEVELOPERS_HOME / name
        for name in _ROOT_MARKERS
        if name not in _MARKERS_AT_START and (_DEVELOPERS_HOME / name).exists()
    ]
    for path in appeared:
        _OUTSIDE_A_TEST.setdefault(str(path), nodeid)


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node: object, error: object) -> None:
    """Take in what an xdist worker saw outside every test's home (its sessionfinish)."""
    seen = getattr(node, "workeroutput", {}).get("outside_a_test", {})
    for path, nodeid in seen.items():
        _OUTSIDE_A_TEST.setdefault(path, nodeid)


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    """Say what a test left running wrote outside its own home, and after which test.

    Said, not failed: when it lands depends on how fast the machine is, and in the
    run's own home it does no harm. A project marker new in the developer's home does:
    every markerless ``tmp_path`` below it resolves to that home from then on, and the
    failures that follow are in other tests, so this names the test it came after.
    """
    if not _OUTSIDE_A_TEST:
        return
    terminalreporter.section("written outside every test's own home")
    for path, nodeid in _OUTSIDE_A_TEST.items():
        terminalreporter.write_line(f"{path}  (there when {nodeid} ended)")


@pytest.fixture(autouse=True)
def isolated_user_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> Path:
    """Every test's ``HOME`` (and ``USERPROFILE`` on Windows) is a directory of its own (#54).

    :func:`isolated_home` moves rlx's home and :func:`isolated_agent_home` the product's
    ``_home`` in this process, but a child read the real ``HOME``: the developer's
    ``~/.claude.json`` named a signed-in account, and the child asked the Keychain for its
    login (#52's nine tests). These are environment variables, so every child gets them,
    ``python -E`` children too (``-E`` drops only ``PYTHON*``). Beside ``tmp_path``, not in
    it, so a test that lists ``tmp_path`` finds only its own files, and above no test's
    directory. Both are in the run's temp root, which is never inside the real home
    (:data:`_TEMP_ROOT`): ``core.workspace`` walks up past a test's ``HOME``, so from inside the
    real home a markerless folder resolved to the real home as a project (reviewer #3717). A
    test file of the native suites may run the real ``claude`` and ``codex``
    (:func:`real_agent_binaries`), and its home is outside every sandbox's temporary roots
    (:data:`NATIVE_HOMES`).
    """
    home = tmp_path.with_name(tmp_path.name + "-home")
    if request.node.path.name.startswith(NATIVE_SUITES):
        request.getfixturevalue("real_agent_binaries")
        home = _native_home(tmp_path, request) or home
    home.mkdir(exist_ok=True)
    for name in USER_HOME_VARS:
        monkeypatch.setenv(name, str(home))
    return home


def _native_home(tmp_path: Path, request: pytest.FixtureRequest) -> Path | None:
    """A native suite test's own home under :data:`NATIVE_HOMES`, removed after it; ``None``
    with no such folder named (the native suites run on CI, which has one)."""
    if NATIVE_HOMES is None:
        return None
    root = Path(NATIVE_HOMES) / "rlx-native-homes"
    root.mkdir(parents=True, exist_ok=True)
    home = Path(tempfile.mkdtemp(prefix=f"{tmp_path.name}-", dir=root))
    request.addfinalizer(lambda: shutil.rmtree(home, ignore_errors=True))
    return home


@pytest.fixture
def real_agent_binaries(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> Iterator[None]:
    """A real ``claude`` or ``codex`` may run in this test and its children. Only for the
    native suites (:data:`NATIVE_SUITES`, given it by :func:`isolated_user_home`) and the
    opt-in real-account e2e (:data:`REAL_HOME_FILES`): a test in any other file that asks for
    it fails at setup. Everywhere else the guard refuses one, wherever it resolves outside the
    run's own roots (``tests/keychain_guard/rlx_keychain_guard.py``)."""
    name = request.node.path.name
    _may_ask(
        request,
        "real_agent_binaries",
        name.startswith(NATIVE_SUITES) or name in REAL_HOME_FILES or name in LIVE_PROVIDER_FILES,
    )
    monkeypatch.setenv(rlx_keychain_guard.AGENTS_VAR, "1")
    before, _ = rlx_keychain_guard.lift(agents=True)
    yield
    rlx_keychain_guard.lift(agents=before)


#: The agent no test finds on PATH unless it asks for :func:`real_kimi` (decision 107). rlx
#: offers Kimi Code where ``kimi`` is installed (``core.claude_accounts.offered_agents``,
#: decision 103), so a developer's own ``kimi`` changed what dozens of tests saw: each now runs
#: as CI does, where none is installed. A stand-in a test puts on PATH itself is still found.
HIDDEN_AGENT = "kimi"
#: The test files that may ask for :func:`real_kimi`, by their names' start: the native Kimi
#: Code suite, which drives the real ``kimi``.
REAL_KIMI_SUITES = ("test_kimi_native",)
_KIMI_FREE: dict[str, str] = {}


def _hides(name: str) -> bool:
    """Whether a directory entry is :data:`HIDDEN_AGENT` under any spelling a lookup takes."""
    return os.path.splitext(name)[0].lower() == HIDDEN_AGENT


def _shadow(entry: str, shadow: Path) -> bool:
    """``shadow``, made once: a link to every entry of the directory ``entry`` but the hidden
    agent's, so ``node`` and the rest beside it resolve as before. On Windows a ``.cmd`` or
    ``.bat`` one is a forwarder, not a link: npm's shims find their package from where they
    are run (``%~dp0``). Whether it could be made: a link this machine refuses (Windows
    without the right to make one) leaves no shadow."""
    if shadow.is_dir():
        return True
    building = shadow.with_name(shadow.name + ".part")
    shutil.rmtree(building, ignore_errors=True)
    building.mkdir(parents=True)
    try:
        for name in os.listdir(entry):
            if _hides(name):
                continue
            target = os.path.join(entry, name)
            if sys.platform == "win32" and os.path.splitext(name)[1].lower() in (".cmd", ".bat"):
                (building / name).write_text(f'@"{target}" %*\r\n', encoding="utf-8")
            else:
                os.symlink(target, building / name)
    except OSError:
        shutil.rmtree(building, ignore_errors=True)
        return False
    building.rename(shadow)
    return True


def kimi_free_path(path: str, shadows: Path) -> str:
    """``path`` with every directory in which :data:`HIDDEN_AGENT` is found replaced by its
    shadow under ``shadows`` (:func:`_shadow`), or left out where none can be made; every
    other directory as it was, in its place."""
    kept: list[str] = []
    for entry in path.split(os.pathsep):
        if not entry or not os.path.isdir(entry) or shutil.which(HIDDEN_AGENT, path=entry) is None:
            kept.append(entry)
            continue
        shadow = shadows / hashlib.sha256(os.path.abspath(entry).encode()).hexdigest()[:16]
        if _shadow(entry, shadow):
            kept.append(str(shadow))
    return os.pathsep.join(kept)


@pytest.fixture(autouse=True)
def no_real_kimi(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """Decision 107: no test finds a ``kimi`` the machine has, on PATH or by any lookup its
    children make, but one that asks for :func:`real_kimi`, so a developer with Kimi Code
    installed gets what CI gets. Cheap where there is none: the PATH is looked through once a
    session."""
    if "real_kimi" in request.fixturenames:
        return
    path = os.environ.get("PATH", "")
    if path not in _KIMI_FREE:
        _KIMI_FREE[path] = kimi_free_path(path, tmp_path_factory.getbasetemp() / "kimi-free-path")
    if _KIMI_FREE[path] != path:
        monkeypatch.setenv("PATH", _KIMI_FREE[path])


def may_ask_for_real_kimi(file_name: str) -> bool:
    """Whether a test in ``file_name`` may ask for :func:`real_kimi`: the native Kimi suite's
    alone (:data:`REAL_KIMI_SUITES`)."""
    return file_name.startswith(REAL_KIMI_SUITES)


@pytest.fixture
def real_kimi(request: pytest.FixtureRequest) -> None:
    """The ``kimi`` the session found on PATH, left there for this test and its children
    (:func:`no_real_kimi` steps aside): the native Kimi suite's opt-in. A test in any other
    file that asks for it fails at setup."""
    if not may_ask_for_real_kimi(request.node.path.name):
        pytest.fail(
            f"{request.node.nodeid} may not ask for real_kimi: only the native Kimi suite "
            f"({', '.join(f'{name}*' for name in REAL_KIMI_SUITES)}) may (tests/conftest.py, "
            "decision 107)",
            pytrace=False,
        )


@pytest.fixture
def real_home(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Iterator[Path]:
    """The developer's real home, for the one test that must use it: the opt-in real-account
    e2e (``tests/test_cross_account_e2e.py``, marked ``e2e`` and skipped unless two signed-in
    config dirs are named). ``HOME`` is put back, and the guard lets this test and its
    children open what it refuses everywhere else. A test in any other file that asks for it
    fails at setup (:data:`REAL_HOME_FILES`)."""
    _may_ask(request, "real_home", request.node.path.name in REAL_HOME_FILES)
    for name, real in (("HOME", str(_DEVELOPERS_HOME)), ("USERPROFILE", _DEVELOPERS_USERPROFILE)):
        if name in USER_HOME_VARS and real is not None:
            monkeypatch.setenv(name, real)
    monkeypatch.delenv(rlx_keychain_guard.GUARDED_VAR, raising=False)
    monkeypatch.delenv(rlx_keychain_guard.REAL_HOME_VAR, raising=False)
    _, before = rlx_keychain_guard.lift(home=True)
    yield _DEVELOPERS_HOME
    rlx_keychain_guard.lift(home=before)


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point AISQUARE_HOME at a temp dir so tests never touch ``~/.aisquare``.

    Everything else it clears is :data:`AMBIENT_ENV_VARS` and every name under
    :data:`AMBIENT_ENV_PREFIXES`, which together are the single answer to "what
    does the suite clear" — including ``CLAUDE_CONFIG_DIR``, which used to be
    cleared on a line of its own here.
    """
    home = tmp_path / "aisquare-home"
    monkeypatch.setenv(HOME_ENV_VAR, str(home))
    # Read from the ambient env; cleared so the suite is hermetic (a developer's own
    # settings must not change what tests build/assert), each test opting in
    # explicitly instead.
    for knob in AMBIENT_ENV_VARS:
        monkeypatch.delenv(knob, raising=False)
    for knob in [name for name in os.environ if name.startswith(AMBIENT_ENV_PREFIXES)]:
        monkeypatch.delenv(knob)
    # The command sweeps invoke `login` with no arguments. Without this it would
    # resolve config.toml's default and contact the REAL API from inside the test
    # suite. A loopback port nothing listens on refuses instantly, so the command
    # exits through its `unreachable` message and never leaves the machine. Tests
    # that exercise sign-in point --api-url at their own stub server.
    monkeypatch.setenv("AISQUARE_API_URL", "http://127.0.0.1:9")
    # Usage sharing is forced off for the whole suite: nothing a test does may send a body to
    # the real server (or ask the TUI's consent question in tests that never meant to). The
    # tests of sharing take it off with the ``sharing_allowed`` fixture and give it a fake
    # transport; DO_NOT_TRACK and CI are cleared there too, as GitHub's runners set CI.
    monkeypatch.setenv("AISQUARE_NO_TELEMETRY", "1")
    # The experiment settings are read once per process (ci_client._settings is
    # lru_cached, like core.insights._config), so a cached read from the previous
    # test's HOME would outlive the home it came from. So is the insights config,
    # and a test that never turned shipping on passed only after one that had, in the
    # same process: green in a whole run, red alone or in a CI shard without it.
    ci_client.reset_cache()
    insights.reset_cache()
    # Cached once per process (core.agents.current_install), and tests change what it
    # reads: the interpreter (sys.executable) and the distribution's RECORD on sys.path.
    agent_core.current_install.cache_clear()
    # A launch run in-process points THIS process at its agent's own temporary directory
    # (`agent_tmp.prepare`, #57), as the real launcher does before it execs: each variable
    # and tempfile's cached answer go back to what they were after every test.
    for var in ("TMPDIR", "TEMP", "TMP", OUTER_TMPDIR_ENV):
        if var in os.environ:
            monkeypatch.setenv(var, os.environ[var])
        else:
            monkeypatch.setenv(var, "")
            monkeypatch.delenv(var)
    monkeypatch.setattr(tempfile, "tempdir", tempfile.tempdir)
    return home


@pytest.fixture(autouse=True)
def no_look_at_the_machines_processes(monkeypatch: pytest.MonkeyPatch) -> None:
    """The instance gate lists this user's processes for an asq older than the registry
    (``core.instance_scan``, #21). Under the suite that would be the developer's own asq, or
    a sibling worktree's, and a test of ``run_ui`` would pass or refuse by what else runs on
    the machine. So ``ps`` says nothing here, as where it is missing; the scan's own tests
    hand it a listing of their own."""
    monkeypatch.setattr(instance_scan, "_ps", lambda: "")


@pytest.fixture(autouse=True)
def no_tidy_of_the_machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """``rlx tidy`` (``services.tidy``, #58) never reads this machine's per-user temp directory
    nor its process table under the suite: the system temp it would free stale locks in is a
    folder of the test's own, and no process runs (tester #3507: a guard that ran a real
    ``rlx tidy`` scanned the real temp dir, where a free lock older than a day would have gone).
    Its own tests hand it command lines of their own; the home is the sandbox's already. The
    folder is named, not made: a test that reads what its ``tmp_path`` holds sees nothing new,
    and a folder that is not there holds no lock.

    Nor does a watcher's tick run tidy's periodic job (#59), nor start its thread: a test that
    ticks a watcher over a sandbox fleet of ended agents would have that fleet tidied under it.
    The job's own tests put it back (``tests/test_tidy_tick.py``).

    Nor is this machine's free space read (OA6's limit, ``tidy._volume_free``): what a row
    said would hang on the disk the suite ran on. No volume answers, so the automatic limit is
    unknown; a test that wants one sets the free space (``tests/test_tidy_size_limit.py``)."""
    from aisquare.services import tidy

    def no_free_space(path: Path) -> tuple[int, int]:
        raise OSError(f"the suite reads no free space of this machine's disks: {path}")

    system = tmp_path / "system-temp"
    monkeypatch.setattr(tidy, "_volume_free", no_free_space)
    monkeypatch.setattr(tidy, "_system_temp_dirs", lambda: [system])
    monkeypatch.setattr(tidy, "_command_lines", lambda: [])
    monkeypatch.setattr(tidy, "pass_due", lambda at, *, last_attempt=None: False)
    monkeypatch.setattr(tidy, "periodic_pass", lambda now=None, *, last_attempt=None: None)
    return system


_uid = private_fleets.uid


#: Where tmux keeps the OWNER's sockets — read once, at import, before any fixture
#: clears ``TMUX_TMPDIR`` (``isolated_home`` does, for every test). ``tmux -L asq``
#: resolves to ``<dir>/tmux-<uid>/asq``: the owner's live fleet, when the dir is
#: theirs. The default ``/tmp`` is always theirs too.
_OWNER_TMUX_DIRS: frozenset[Path] = frozenset(
    Path(base).resolve() / f"tmux-{_uid()}"
    for base in {os.environ.get("TMUX_TMPDIR") or "/tmp", "/tmp"}
) if sys.platform != "win32" else frozenset()  # fmt: skip


def _tmux_target(argv: Sequence[str], uid: int) -> Path | None:
    """The socket a tmux argv reaches, resolved the way tmux resolves it; ``None`` for
    ``tmux -V``, which asks the binary and reaches no server."""
    args = list(argv)
    if args[1:] == ["-V"]:
        return None
    if "-S" in args:
        return Path(args[args.index("-S") + 1])
    name = args[args.index("-L") + 1] if "-L" in args else "default"
    base = os.environ.get("TMUX_TMPDIR") or "/tmp"
    return Path(base) / f"tmux-{uid}" / name


class RealFleetGuard:
    """What :func:`no_real_fleet` refused — read by the tests of the guard itself.

    A plain class, not a dataclass: ``tests/test_gate_import_guard.py`` loads this file
    by path without registering it in ``sys.modules``, where ``@dataclass`` looks."""

    def __init__(self, private: Path, uid: int, tmux: str | None = None) -> None:
        self.private = private
        self.uid = uid
        self.tmux = tmux
        """The tmux binary, found at setup: a test may patch ``sys.platform`` to ``win32``
        for its body (test_windows_contention.py), and ``shutil.which`` follows it."""
        self.reached: list[tuple[str, ...]] = []
        self.launched = private / "claude-launched.log"

    def launches(self) -> list[str]:
        return self.launched.read_text().splitlines() if self.launched.exists() else []

    def forgive(self) -> None:
        """A test that escaped ON PURPOSE, to prove the guard, clears the record."""
        self.reached.clear()
        self.launched.unlink(missing_ok=True)

    def verdict(self) -> str | None:
        """Why the test fails, or ``None``: what reached the owner's server, what launched."""
        if self.reached:
            return f"a test addressed the owner's tmux server: {self.reached[:3]}"
        launched = self.launches()
        if launched:
            return f"a test launched claude (the suite's stand-in refused it): {launched[:3]}"
        return None


_PRIVATE_FLEETS: list[Path] = []
"""Every private TMUX_TMPDIR a test made — swept again when the session ends."""


@pytest.fixture(scope="session", autouse=True)
def _pilot_aims_at_what_is_laid_out() -> Iterator[None]:
    """Every ``Pilot`` mouse event waits for the screen to be laid out before it aims, as the
    owner's click comes once the screen shows the change (``tests.ui_workers.aim``; #107)."""
    from tests.ui_workers import aiming_at_what_is_laid_out

    with aiming_at_what_is_laid_out():
        yield


ARMED_HELD_FOR = 600.0
"""Seconds an inline confirm stays armed in a test: longer than any test runs."""


@pytest.fixture(scope="session", autouse=True)
def _confirms_wait_for_their_second_press() -> Iterator[float]:
    """An armed confirm (``cli.ui.confirm_button``: Reset all, a binding's Clear, Remove from
    fleet, Take over, attaching a persona) waits :data:`ARMED_HELD_FOR` seconds for its second
    press, not ``ARMED_FOR``'s 3. Yields the product's own ``ARMED_FOR``, read before the hold
    (:func:`product_armed_for`).

    Tests arm one, settle, then read the question or press again. On a loaded runner a settle
    can outlast 3 s of wall time, the timer disarms the button first, and the second press
    only arms it again: a binding's Clear wrote nothing (release PR #926, Linux py3.12, a 35 s
    call). What these tests check is the question and its answer, not the clock, so the clock
    waits for them. The window itself is ``tests/test_confirm_button.py``'s: the product's
    value is one a person can press twice in, and the disarm timer is set to ``ARMED_FOR``
    as it stands; its disarm test sets its own short time."""
    from aisquare.cli.ui import confirm_button

    armed_for = confirm_button.ARMED_FOR
    confirm_button.ARMED_FOR = ARMED_HELD_FOR
    try:
        yield armed_for
    finally:
        confirm_button.ARMED_FOR = armed_for


@pytest.fixture
def product_armed_for(_confirms_wait_for_their_second_press: float) -> float:
    """``confirm_button.ARMED_FOR`` as the product sets it, not the suite's hold."""
    return _confirms_wait_for_their_second_press


@pytest.fixture(scope="session", autouse=True)
def _sweep_private_fleets() -> Iterator[None]:
    """End every private tmux server and remove every private folder the tests left.

    ``no_real_fleet`` cleans up after each test, but its teardown runs while that
    test's monkeypatches still stand: a test that patches ``os.unlink`` (test_atomic)
    or ``subprocess.run`` quietly breaks the per-test cleanup, and 14 folders were
    left in ``/tmp`` after one full run. Here, at the session's end, nothing is patched.
    """
    yield
    tmux = shutil.which("tmux")
    for folder in _PRIVATE_FLEETS:
        if folder.exists():
            private_fleets.end_private_servers(folder, _uid(), tmux)
            shutil.rmtree(folder, ignore_errors=True)


@pytest.fixture(autouse=True)
def no_real_fleet(isolated_home: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[RealFleetGuard]:
    """No test may reach the owner's tmux server or launch the real ``claude`` (board 13220).

    A T3 test once spawned a REAL captain onto the owner's main fleet socket: the
    fleet's default socket is ``asq``, ``isolated_home`` clears ``TMUX_TMPDIR``, so a
    spawn that went all the way to tmux resolved ``/tmp/tmux-<uid>/asq`` — the owner's
    live server — and its window exec'd the real ``claude`` (pid 85381, parked at the
    trust dialog). ``AISQUARE_HOME`` alone isolated nothing of that. So, for every test:

    - **a private ``TMUX_TMPDIR``** (short, under ``/tmp``: a unix socket's path is
      capped near 100 bytes). Every ``-L <name>`` a test reaches — the fleet's ``asq``
      included — resolves to a server of the test's own, and teardown kills whatever
      server was left there, with every process in it.
    - **the tmux seam refuses the owner's servers**: an argv that still resolves under
      the owner's socket folder (a test that deletes ``TMUX_TMPDIR``, an ``-S`` path)
      is answered as a failure without running, and the test FAILS at teardown with
      the argv — refused and said, never passed through. Tests that swap the seam for
      a fake (``no_real_tmux``, the fleet suite's ``FakeTmux``) replace this with
      something that reaches no server at all.
    - **a stand-in ``claude`` first on PATH**: a window this test's server opens
      inherits the PATH, so an agent launched there runs the stand-in, which records
      its argv and exits 97; the test FAILS at teardown with that argv. A test that
      wants an agent brings its own stand-in ahead of this one (the captain's live
      round trip does).
    """
    if sys.platform == "win32":  # no tmux, no /bin/sh: nothing to reach or to launch
        yield RealFleetGuard(Path(tempfile.gettempdir()), 0)
        return
    from aisquare.core import tmux as tmux_core
    from aisquare.core.tmux import Completed

    private = private_fleets.private_folder()
    _PRIVATE_FLEETS.append(private)
    # Read once, now: a test may remove os.getuid, or patch sys.platform, to stand for
    # Windows (test_tmux.py, test_windows_contention.py) — and teardown runs under it.
    guard = RealFleetGuard(private, _uid(), shutil.which("tmux"))
    monkeypatch.setenv("TMUX_TMPDIR", str(private))
    standin = private / "bin"
    standin.mkdir()
    claude = standin / "claude"
    claude.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$*\" >> {shlex.quote(str(guard.launched))}\n"
        "echo 'a test launched claude: refused (tests/conftest.py no_real_fleet)' >&2\n"
        "exit 97\n",
        encoding="utf-8",
    )
    claude.chmod(0o755)
    monkeypatch.setenv("PATH", f"{standin}{os.pathsep}{os.environ.get('PATH', '')}")
    real_runner = tmux_core._tmux

    def guarded(
        argv: Sequence[str], stdin: bytes | None, *, timeout: float | None = None
    ) -> Completed:
        target = _tmux_target(argv, guard.uid)
        if target is not None and target.parent.resolve() in _OWNER_TMUX_DIRS:
            guard.reached.append(tuple(argv))
            return Completed(1, "", "refused: a test addressed the owner's tmux server\n")
        return real_runner(argv, stdin, timeout=timeout)

    monkeypatch.setattr(tmux_core, "_tmux", guarded)
    try:
        yield guard
        verdict = guard.verdict()
    finally:
        # A first pass, under the test's own monkeypatches, which are still standing: a
        # spy on os.open that refuses rmtree's dir_fd (test_state_file, on CI's 3.12)
        # raised TypeError here and ERRORED the test. Whatever this pass cannot do, the
        # session's sweep does, with nothing patched.
        with contextlib.suppress(Exception):
            private_fleets.end_private_servers(private, guard.uid, guard.tmux)
            shutil.rmtree(private, ignore_errors=True)
    if verdict is not None:
        pytest.fail(verdict)


@pytest.fixture
def project_capture(monkeypatch: pytest.MonkeyPatch) -> None:
    """``[projects] capture`` on: every directory a hooked session runs in gets a row, as
    0.8.0 did (#139), for the tests written against that. Off is the default. Patched, not
    written to config.toml, which a test's own ``save_config(AppConfig(...))`` replaces."""
    from aisquare.services import project as project_service

    monkeypatch.setattr(project_service, "capture_on", lambda: True)


@pytest.fixture(autouse=True)
def no_real_ngrok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_user_home: Path
) -> None:
    """No test reaches ngrok's service, or reads the developer's own ngrok config (#34).

    - **the bundled ngrok is a stand-in** (``tests/fake_ngrok_sdk``) that refuses every
      sign-in: Remote's tunnel, and Settings' token check, are the SDK's, in this process. A
      test that wants a tunnel puts its own stand-in in ``sys.modules["ngrok"]``.
    - **ngrok's own configs are the test's**: ``~/.config/ngrok/ngrok.yml`` (or macOS's, or
      ``%LocalAppData%``'s) and ``~/.ngrok2/ngrok.yml`` hold the developer's authtoken, and a
      tunnel's start reads them. Asked for with the developer's home, or the one the suite
      gave the test (:func:`isolated_user_home`), in force, they are looked for in a folder of
      the test's, and never in the real ``%LocalAppData%``; a test that names a home of its
      own (``HOME``, or ``home=``) gets that one's, as ever.
    """
    from aisquare.services import ngrok_sdk, ngrok_tunnel
    from tests.fake_ngrok_sdk import Script, fake_sdk

    monkeypatch.setitem(sys.modules, "ngrok", fake_sdk(Script(refuse="ERR_NGROK_TEST")))
    stand_in = tmp_path / "ngrok-home"
    unnamed = (_DEVELOPERS_HOME, isolated_user_home)
    real_config, real_ngrok2 = ngrok_tunnel.ngrok_default_config, ngrok_sdk.ngrok2_config

    def config(
        *,
        platform: str = sys.platform,
        environ: Mapping[str, str] = os.environ,
        home: Path | None = None,
    ) -> Path:
        if home is None and Path.home() in unnamed:
            home = stand_in
            environ = {k: v for k, v in environ.items() if k not in ("LOCALAPPDATA",)}
        return real_config(platform=platform, environ=environ, home=home)

    def ngrok2() -> Path:
        return stand_in / ".ngrok2" / "ngrok.yml" if Path.home() in unnamed else real_ngrok2()

    monkeypatch.setattr(ngrok_tunnel, "ngrok_default_config", config)
    monkeypatch.setattr(ngrok_sdk, "ngrok2_config", ngrok2)


@pytest.fixture(autouse=True)
def at_the_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test runs as a login at the machine, never an SSH login: on a Mac reached over SSH,
    a fleet spawn refuses to start a tmux server (#20), and the suite run there would refuse
    every spawn that starts one. A test of that refusal patches it back."""
    monkeypatch.setattr(login_session, "remote_session", lambda: False)


@pytest.fixture(autouse=True)
def hints_print_rlx(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Every hint a test reads starts its command with ``rlx`` (``core.program.word``),
    whatever the runner's PATH holds: whether ``rlx`` on PATH is this install's own is a
    fact of the machine, not of the test. ``tests/test_program_name.py`` tests that choice
    itself with the real :func:`program.ours_on_path`, and a test of the fallback patches
    ``ours_on_path`` back."""
    program.word.cache_clear()
    monkeypatch.setattr(program, "ours_on_path", lambda name: True)
    monkeypatch.delenv(program.IN_APP_ENV, raising=False)
    yield
    program.word.cache_clear()
    program.leave_app()  # an app a test left up, or one that crashed, is not the next test's


@pytest.fixture(autouse=True)
def fresh_state() -> Iterator[None]:
    """Reset the global runtime state around every test."""
    reset_state()
    yield
    reset_state()


_PRIVATE_UI_ROOTS: list[Path] = []
"""Every private ui socket root a test made — removed again when the session ends."""


@pytest.fixture(scope="session", autouse=True)
def _sweep_private_ui_roots() -> Iterator[None]:
    """Remove every private ui socket root at the session's end, where nothing is patched
    (``private_ui_socket_root``'s own removal runs under the test's patches)."""
    yield
    for folder in _PRIVATE_UI_ROOTS:
        shutil.rmtree(folder, ignore_errors=True)


@pytest.fixture(autouse=True)
def private_ui_socket_root(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A long home's ui socket folder is made in a folder of this test's own.

    ``asq`` binds its ui receiver on mount (``cli/ui/receiver.py``), so every test
    that drives the shell binds one at ``captain_state.ui_socket_path``. The
    isolated home fits a unix socket's path on this suite's usual machines, but
    not everywhere — a macOS ``$TMPDIR``, a long user name — and a home that does
    not fit puts the socket in ``/tmp/aisquare-<uid>``, the machine's shared
    folder, which no test may touch. So the short root is moved under a private
    ``mkdtemp`` for the test's life: made on first use only, removed after.

    The real root is still asked and mapped beneath the private one, not replaced,
    so the test of where the short path lives (it must not follow the environment,
    tests/test_captain_state.py) still sees the product's own answer move: measured,
    a ``_short_root`` that followed ``XDG_RUNTIME_DIR`` still fails it under this fixture.

    Off on Windows: there are no unix sockets there, so nothing binds or dials, and the
    temp dir it would map beneath is already long — #223's Windows leg failed T1's
    short-path test at 133 bytes against the 100 cap under this mapping.
    """
    if sys.platform == "win32":
        yield
        return
    from aisquare.services.captain import state as captain_state

    real = captain_state._short_root
    made: list[Path] = []

    def private() -> Path:
        if not made:
            made.append(private_fleets.private_folder())
            _PRIVATE_UI_ROOTS.append(made[0])
        root = real()
        return made[0] / root.relative_to(root.anchor)

    monkeypatch.setattr(captain_state, "_short_root", private)
    yield
    for folder in made:
        # Under the test's own patches (see no_real_fleet): a spied ``os.open`` that refuses
        # rmtree's ``dir_fd`` raises TypeError, and a patched ``os`` call an OSError. Neither
        # may error the test; ``_sweep_private_ui_roots`` removes what is left.
        with contextlib.suppress(OSError, TypeError):
            shutil.rmtree(folder, ignore_errors=True)


@pytest.fixture(autouse=True)
def fresh_file_checks() -> Iterator[None]:
    """Forget what connect's checks said of each file (``services.agents._SAID``): a file a
    test rewrites at the same size within one tick of the file system's clock reads as
    unchanged, and no test may inherit another's answer."""
    from aisquare.services import agents as agents_service

    agents_service._SAID.clear()
    yield
    agents_service._SAID.clear()


@pytest.fixture(autouse=True)
def isolated_agent_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point agent detection, launch and the Claude accounts at a temp home so tests never
    read ``~/.claude*`` or ``~/.codex``.

    ``core.agents._home`` is the indirection its own docstring offers for this.
    Without it the claude-code doctor row read the developer's REAL
    ``~/.claude/settings.json`` — and since #84 it also globs ``~/.claude*`` for
    sibling installs and grades the binary each one's hooks name. A doctor row
    that depends on how the author's own machine is hooked is the ambient leak
    ``.github/workflows/ci.yml``'s two ambient legs exist to catch; green there
    and red on a hooked laptop, or the reverse. Tests that want Claude Code
    detected build the tree under their own fixture (``fake_home`` in
    test_agents.py) and re-point ``_home`` at it, which overrides this.

    ``core.claude_accounts._home`` is the same indirection for slot 1, the
    plain ``claude``: its ``~/.claude`` and ``~/.claude.json``. Left alone, a
    developer's signed-in login was slot 1 in every test, and ``doctor --live``'s
    headroom row and the Accounts page sent that login's OAuth token to
    Anthropic's usage endpoint from inside the suite: ten requests from seven
    tests whenever that token was live (final review of #203, tests-ci TC1),
    and a wait on the request's timeout where the network is firewalled. The suite
    already keeps ``accounts usage`` out of its command sweeps for that reason
    (``tests/test_no_traceback_on_a_damaged_store.py``). CI could not see it:
    the runners have no login in ``~``.
    """
    home = tmp_path / "agent-home"
    monkeypatch.setattr("aisquare.core.agents._home", lambda: home)
    monkeypatch.setattr("aisquare.core.claude_accounts._home", lambda: home)
    return home


CLAUDE_ACCOUNTS_NOW = datetime(2026, 9, 9, 12, 0, tzinfo=UTC)
"""The clock :func:`fake_home` stops the Claude accounts code at.

Tests that write credentials against it import it (``NOW`` in
test_claude_accounts.py), so a token they mint and the clock that grades it agree.
"""


@pytest.fixture(autouse=True)
def no_background_shipper(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test starts the REAL detached ``aisquare metrics ship``.

    Any command a test runs through the CLI starts one when sharing is on and a shipment is due
    (``core.sharing.start_background_ship`` from the root callback); a real one is a process that
    outlives the test, minds the test's home and, under load, mints an identity mid-test (a test
    of "no identity yet" failed once in the full run, never alone). A test of the spawn itself
    replaces ``_spawn`` with its own recorder. The same for the daily active ping's detached
    ``aisquare metrics ping`` (``services.active_ping``), which is on unless turned off."""
    from aisquare.core import sharing
    from aisquare.services import active_ping

    monkeypatch.setattr(sharing, "_spawn", lambda: None)
    monkeypatch.setattr(active_ping, "_spawn", lambda: None)


@pytest.fixture(autouse=True)
def no_real_service(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """No test starts a REAL detached ``rlx service run`` unless it asks for :func:`real_service`.

    One outlives the test that started it (ppid 1), minds that test's home and holds its Remote
    port: ``tests/test_stubs.py`` running ``service start`` with no arguments left real services
    running after pytest (#32's tester, #1743). The one place a service is started,
    ``service_host._spawn_service``, refuses here, as :class:`ServiceError` says it."""
    if "real_service" in request.fixturenames:
        return
    from aisquare.services import service_host

    def refuse(command: Any, out: Any) -> Any:
        raise service_host.ServiceError(
            "a test may not start a real rlx service (tests/conftest.py::no_real_service); "
            "one that must asks for the real_service fixture"
        )

    monkeypatch.setattr(service_host, "_spawn_service", refuse)


class InProcessMover:
    """The home's mover as the suite runs it: ``rlx upgrade`` starts it detached
    (``lifecycle._spawn_mover``); here its ``move-home`` runs in this process, at once, on the
    CLI's own app, its output written where the detached one writes it. A real one would be
    another process, outside every monkeypatch: the real Keychain, the real tmux, the real
    service (0.10.2.1)."""

    def __init__(self, real: Any) -> None:
        self.argvs: list[list[str]] = []
        self.real = real
        """The real ``lifecycle._spawn_mover``, for a test that reads how it starts one, its
        ``subprocess.Popen`` replaced."""
        self.__wrapped__ = real
        """What ``inspect`` reads for its source: a guard reading each spawn seam's source
        (``tests/test_spawn_seams.py``) reads the real one's."""

    def __call__(self, argv: Any, out: Any) -> Any:
        from typer.testing import CliRunner

        from aisquare.cli.app import app
        from aisquare.core.state import get_state, set_state

        self.argvs.append([str(arg) for arg in argv])
        words = [str(arg) for arg in argv]
        args = words[words.index("--json") :]
        outer = get_state()
        try:
            done = CliRunner().invoke(app, args)
        finally:
            set_state(outer)
        out.write(done.output.encode("utf-8"))
        out.flush()
        return _Ended(done.exit_code)


class _Ended:
    """A process that has ended, as :class:`InProcessMover` hands it back."""

    def __init__(self, code: int) -> None:
        self.returncode = code

    def poll(self) -> int:
        return self.returncode


@pytest.fixture(autouse=True)
def no_real_mover(monkeypatch: pytest.MonkeyPatch) -> InProcessMover:
    """No test starts a REAL detached mover of the home (``lifecycle._spawn_mover``): it runs in
    this process instead (:class:`InProcessMover`), whose argv lists a test reads by asking for
    this fixture."""
    from aisquare.services import lifecycle

    mover = InProcessMover(lifecycle._spawn_mover)
    monkeypatch.setattr(lifecycle, "_spawn_mover", mover)
    return mover


@pytest.fixture(autouse=True)
def no_real_star(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No test asks the real ``gh`` about GitHub, stars anything, or opens a browser for the
    star engine (ST1, ``services.star``): its ``gh`` seam and its page opener refuse, and a test
    that reached either fails at its end, whatever the engine made of the refusal (it never
    raises, so a refusal alone would pass unseen). A test of the engine puts its own stand-ins
    in their place, a recorder for the opener and a scripted ``gh``."""
    from aisquare.services import star

    reached: list[str] = []

    def refuse_gh(args: Sequence[str]) -> NoReturn:
        reached.append(f"gh {' '.join(args)}")
        raise RuntimeError("a test may not run the real gh (tests/conftest.py::no_real_star)")

    def refuse_page(url: str) -> NoReturn:
        reached.append(f"open {url}")
        raise RuntimeError("a test may not open a browser (tests/conftest.py::no_real_star)")

    monkeypatch.setattr(star, "_gh", refuse_gh)
    monkeypatch.setattr(star, "_open_url", refuse_page)
    yield
    assert not reached, f"the star engine reached past its stand-ins: {reached}"


@pytest.fixture(autouse=True)
def no_release_notes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No release has notes in a test but the ones it ships itself (WN1, ``services.whats_new``):
    writing a release's notes changes no other test. ``tests/test_whats_new.py`` checks the
    package's own files."""
    from aisquare.services import whats_new

    monkeypatch.setattr(whats_new, "FOLDER", tmp_path / "no-release-notes")


@pytest.fixture(autouse=True)
def no_real_tray(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No test starts a REAL tray (#34): no ``rlx service tray`` child, no terminal, no
    detached ``rlx service`` command, no ``NSStatusItem`` and no session-bus item. The service
    finds the ``tray`` extra missing (so a running test service wants no tray), and each of
    the tray's spawn seams and its backend refuse. A test of the tray itself stubs what it
    drives and asks for :func:`tray_seams` to keep the real functions. Finding the person's
    terminal app (#94) runs none of the OS's tools either: a test gives it a fake system. Nor
    does a test read this machine's desktop (SV3): logind's folder and the X servers' sockets
    are the test's own, empty."""
    from aisquare.core import terminal_app
    from aisquare.services import service_tray

    def refuse_to_ask(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError(
            "a test may not ask the OS for its terminal app (tests/conftest.py::no_real_tray)"
        )

    monkeypatch.setattr(terminal_app, "_ask", refuse_to_ask)
    monkeypatch.setattr(service_tray, "LOGIND_USERS", tmp_path / "desktop" / "logind-users")
    monkeypatch.setattr(service_tray, "X11_SOCKETS", tmp_path / "desktop" / "X11-unix")
    if "tray_seams" in request.fixturenames:
        return
    from aisquare.services import tray

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError(
            "a test may not start a real tray, terminal or rlx command "
            "(tests/conftest.py::no_real_tray)"
        )

    monkeypatch.setattr(service_tray, "_has_module", lambda _name: False)
    monkeypatch.setattr(service_tray, "_detached", refuse)
    monkeypatch.setattr(tray, "_spawn_terminal", refuse)
    monkeypatch.setattr(tray, "_spawn_rlx", refuse)
    monkeypatch.setattr(tray, "backend_for", refuse)


@pytest.fixture(autouse=True)
def no_real_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test looks up a real name, asks for a real route or flushes this machine's DNS cache
    (NR1, ``core.netcheck``): the system resolver and the route test answer "not found" and "no
    route", so the network check reads ``offline`` unless a test hands it its own stand-ins,
    and the flush's one seam refuses. A test of the flush passes ``run=``; never ``osascript``,
    ``dscacheutil``, ``killall`` or ``ipconfig`` for real. No proxy applies, whatever this
    machine's own settings say: a test of one hands the check its own (``proxy=``, or this
    seam)."""
    from aisquare.core import netcheck

    def not_found(host: str) -> list[tuple[int, str]]:
        raise OSError(f"a test may not look up {host} (tests/conftest.py::no_real_dns)")

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("a test may not flush the DNS cache (tests/conftest.py::no_real_dns)")

    monkeypatch.setattr(netcheck, "_system_lookup", not_found)
    monkeypatch.setattr(netcheck, "_system_route", lambda _family, _address: False)
    monkeypatch.setattr(netcheck, "_run_flush", refuse)
    monkeypatch.setattr(netcheck, "_proxy_for", lambda _host, _environ=None: None)


@pytest.fixture
def tray_seams() -> None:
    """Keep the tray's real seams and backend lookup for this test, which stubs them itself
    (``no_real_tray``)."""


@pytest.fixture(autouse=True)
def machine_wide_uninstall(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """``rlx uninstall`` in every test is the default home's, machine-wide, as it was before RB3
    of 0.10.2: each test runs in a home ``AISQUARE_HOME`` names, whose uninstall would
    otherwise keep to its own items (``lifecycle._named_home_run``). A test of that asks for
    :func:`named_uninstall`."""
    if "named_uninstall" in request.fixturenames:
        return
    from aisquare.services import lifecycle

    monkeypatch.setattr(lifecycle, "_named_home_run", lambda: False)


@pytest.fixture
def named_uninstall() -> None:
    """This test's ``rlx uninstall`` is its named home's, kept to that home's own items unless
    ``--all`` (``machine_wide_uninstall``)."""


@pytest.fixture
def real_service(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Any]]:
    """Real ``rlx service run`` processes for this test: each one it starts is listed, and one
    still running at its end is killed and FAILS the test, so none outlives it."""
    from aisquare.services import service_host

    started: list[Any] = []
    spawn = service_host._spawn_service

    def recorded(command: Any, out: Any) -> Any:
        child = spawn(command, out)
        started.append(child)
        return child

    monkeypatch.setattr(service_host, "_spawn_service", recorded)
    yield started
    left = [child for child in started if child.poll() is None]
    for child in left:
        child.terminate()
        try:
            child.wait(timeout=5)
        except Exception:
            child.kill()
    assert not left, f"the test left rlx services running: pids {[c.pid for c in left]}"


class LoginOs:
    """The OS's login tools as a test sees them (``service_login._service_manager``): every call
    kept in :attr:`calls`, each answered by the last :meth:`reply` its words start with, else
    exit 0 with nothing said."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self._replies: list[tuple[tuple[str, ...], int, str]] = []

    def reply(self, *words: str, code: int = 0, said: str = "") -> None:
        self._replies.insert(0, (words, code, said))

    def run(self, argv: Any) -> Any:
        """``service_login._service_manager``'s stand-in: a method, so the seam guard can read
        its source (``tests/test_spawn_seams.py``)."""
        from aisquare.services.service_login import OsReply

        call = tuple(str(word) for word in argv)
        self.calls.append(call)
        for words, code, said in self._replies:
            if call[: len(words)] == words:
                return OsReply(code, said)
        return OsReply(0, "")

    def changes(self) -> list[tuple[str, ...]]:
        """The calls that change something: every one but the reads."""
        reads = {("launchctl", "print"), ("launchctl", "print-disabled")}
        return [
            call
            for call in self.calls
            if call[:2] not in reads and "is-enabled" not in call and "show-user" not in call
        ]


@pytest.fixture(autouse=True)
def no_real_login_item(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> LoginOs:
    """No test runs the real ``launchctl``, ``systemctl`` or ``loginctl``, or writes the real
    ``~/Library/LaunchAgents`` or ``~/.config/systemd/user`` (#33's boundary): the suite does not
    scope HOME. Each test has its own folders for them, an installed ``rlx`` to name and to run
    as (the suite runs from a checkout, which a login item refuses, and which asq's start and
    the Doctor take for no install, ``service_login.not_an_install``), and macOS's way (launchd,
    uid 501) on every OS, so a test reads the same everywhere; a test of Linux's sets
    ``service_login._platform``. Asked for by name, this is the recorder of the calls."""
    from aisquare.services import service_login

    login_os = LoginOs()
    folder = tmp_path / "os-login"
    monkeypatch.setattr(service_login, "_service_manager", login_os.run)
    monkeypatch.setattr(service_login, "launch_agents_dir", lambda: folder / "LaunchAgents")
    monkeypatch.setattr(service_login, "systemd_user_dir", lambda: folder / "systemd" / "user")
    monkeypatch.setattr(service_login, "entry_point", lambda: folder / "bin" / "rlx")
    monkeypatch.setattr(service_login, "not_an_install", lambda: None)
    monkeypatch.setattr(service_login, "_platform", lambda: "darwin")
    monkeypatch.setattr(service_login, "_uid", lambda: 501)
    return login_os


class AppEntryOs:
    """The app entry's OS tools as a test sees them (``services.app_entry._run_tool``): each
    call recorded, none run, each answered ``ok``."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.ok = True

    def run(self, argv: Sequence[str], seconds: float = 0.0) -> bool:
        self.calls.append(list(argv))
        return self.ok


@pytest.fixture(autouse=True)
def no_real_app_entry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AppEntryOs:
    """No test writes the real ``~/.local/share/applications``, ``~/.local/share/icons`` or
    ``~/Applications`` (AE1), or runs ``update-desktop-database``, ``kbuildsycoca*`` or
    ``lsregister``: the suite does not scope HOME. Each test has its own folders for them, and
    asked for by name, this is the recorder of the tools' calls."""
    from aisquare.services import app_entry

    tools = AppEntryOs()
    folder = tmp_path / "os-apps"
    monkeypatch.setattr(app_entry, "_run_tool", tools.run)
    monkeypatch.setattr(app_entry, "data_home", lambda environ=None: folder / "share")
    monkeypatch.setattr(app_entry, "applications_dir", lambda: folder / "Applications")
    return tools


@pytest.fixture
def sharing_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Usage sharing may be turned on: none of the three things that force it off is set
    (``core.sharing.forced_off_reason``). The suite forces it off for every test otherwise."""
    for name in ("AISQUARE_NO_TELEMETRY", "DO_NOT_TRACK", "CI"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def machine(tmp_path: Path, fake_home: Path, monkeypatch: pytest.MonkeyPatch) -> Machine:
    """A machine with Claude Code accounts, repositories and transcripts to build
    (``tests/usage_stats_support.py``). Its repositories are repositories: the scratch
    directories the usage stats count as one "temporary directories" are none here, the
    suite's own living in a temporary directory. The Stop hook's clock is pinned to the stats
    tests' ``NOW``: stamped by the wall clock, its turns fell out of the range they read."""
    from aisquare.services import usage_stats

    monkeypatch.setattr(usage_stats, "_ephemeral_roots", lambda: ())
    pin_hook_clock(monkeypatch)  # a hook's turn is stamped NOW, not whenever the suite runs
    return Machine(root=tmp_path, home=fake_home)


@pytest.fixture
def fake_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home of our own: the default slot's files land here, never in the developer's.

    For every file that writes Claude Code's files or the accounts registry. It
    lived in test_claude_accounts.py and the others imported it from there,
    which coupled test modules (review of #258). test_agents.py keeps a
    narrower ``fake_home`` of its own, which takes precedence there.
    """
    from aisquare.core import claude_accounts as core
    from aisquare.services import claude_accounts as service

    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    monkeypatch.setattr(core, "_home", lambda: home)
    monkeypatch.setattr("aisquare.core.agents._home", lambda: home)
    monkeypatch.setattr(core, "keychain_platform", lambda: False)
    # The clock the production code reads is the clock the fixtures write
    # credentials against: tokens here expire at NOW + 7 h, and a command that
    # asked the wall clock would find them expired the same evening.
    monkeypatch.setattr(core, "_now", lambda: CLAUDE_ACCOUNTS_NOW)
    monkeypatch.setattr(service, "_now", lambda: CLAUDE_ACCOUNTS_NOW)
    return home


@pytest.fixture(autouse=True)
def no_token_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    """No usage read in the suite starts a real ``claude`` to refresh a stale token: there is
    no Claude Code to run it with, so an expired or rejected token answers as it did before
    the quiet refresh existed, and nothing is claimed for it. The runner itself is stubbed
    too. ``tests/test_usage_token_refresh.py`` puts a fake Claude Code in their place."""
    from aisquare.services import claude_accounts as service

    monkeypatch.setattr(service, "_token_refresh_command", lambda _agent: None)
    monkeypatch.setattr(service, "_run_token_refresh", lambda _account, _command: False)


#: The detached start of an index build (#285), as written, for the tests of it:
#: ``no_detached_code_index_build`` replaces it for every other test.
REAL_START_CODE_INDEX = hooks_service.start_code_index


@pytest.fixture(autouse=True)
def no_detached_code_index_build(monkeypatch: pytest.MonkeyPatch) -> None:
    """No ``init`` or ``project onboard`` in the suite starts a detached ``aisquare code
    index``: it would run in a session of its own that outlives the test. A test that wants
    an index builds one (``code_service.build_index``)."""
    monkeypatch.setattr(hooks_service, "start_code_index", lambda _project, *, full=False: None)


#: The session-start refresh of the symbol index (#285), as written, for the tests of it:
#: ``no_detached_code_refresh`` replaces it for every other test.
REAL_REFRESH_CODE_INDEX = hooks_service._refresh_code_index


@pytest.fixture(autouse=True)
def no_detached_code_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    """No session start in the suite starts a detached ``aisquare code index`` (#285).

    ``init`` and ``project onboard`` build an index now, so every later session-start
    hook would start one, in a session of its own that outlives the test.
    """
    monkeypatch.setattr(hooks_service, "_refresh_code_index", lambda _project: None)


REAL_ENSURE_CODE_INDEX = project_service._ensure_code_index


@pytest.fixture(autouse=True)
def no_index_of_this_checkout(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """``init`` and ``project onboard`` build a symbol index only under pytest's temp dirs.

    A test that runs either where it stands onboards this repository, and a full index of
    it per test (a fresh home each time, so never incremental) took rc/p2's CI from ~20 to
    60-90 minutes. Elsewhere the onboard reports no index, as with ``[code] enabled`` off.
    """
    base = tmp_path_factory.getbasetemp().resolve()

    def ensure(project: ProjectInfo, *, refresh: bool) -> str | None:
        if not project.root.resolve().is_relative_to(base):
            return None
        return REAL_ENSURE_CODE_INDEX(project, refresh=refresh)

    monkeypatch.setattr(project_service, "_ensure_code_index", ensure)


#: The file list of a build, as written, for the tests of it: ``no_files_of_this_checkout``
#: replaces it for every test.
REAL_LISTED_FILES = code_index.listed_files


@pytest.fixture(autouse=True)
def no_files_of_this_checkout(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """A code index build lists no files outside pytest's temp dirs (#61).

    ``no_index_of_this_checkout`` keeps ``init`` and ``onboard`` from indexing this
    repository, but ``code index``, and the first ``code`` query of a project with no
    index, build one wherever the test stands: the sweeps that run every command did, a
    fresh 102 MB ``code/index.db`` of this checkout per test, 112 MB of temp each (41 GB
    across a Mac's kept basetemps). The build still runs end to end here (its schema, its
    lock, its report) over no files; a repo under the temp dirs is indexed as written.
    """
    base = tmp_path_factory.getbasetemp().resolve()

    def listed(root: Path, ignore: Sequence[str] = ()) -> list[str]:
        if not Path(root).resolve().is_relative_to(base):
            return []
        return REAL_LISTED_FILES(root, ignore)

    monkeypatch.setattr(code_index, "listed_files", listed)


#: How big a code index a test may build (#61): a test's fixture repo makes kilobytes.
CODE_INDEX_BOUND_MB = 20.0
REAL_BUILD_CODE_INDEX = code_index.build


def index_megabytes(project_id: str) -> float:
    """``project_id``'s code index on disk, with SQLite's WAL and shared-memory files."""
    database = code_index.index_path(project_id)
    files = database.parent.glob(f"{database.name}*")
    return sum(path.stat().st_size for path in files if path.is_file()) / 1e6


@pytest.fixture(autouse=True)
def small_code_index(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every code index a test builds stays under :data:`CODE_INDEX_BOUND_MB`, or the test
    fails naming the root it indexed (#61): the guard on what ``no_files_of_this_checkout``
    keeps out, and on anything else that would fill a basetemp the same way."""

    def build(project_id: str, root: Path, *args: Any, **kwargs: Any) -> Any:
        report = REAL_BUILD_CODE_INDEX(project_id, root, *args, **kwargs)
        size = index_megabytes(project_id)
        if size > CODE_INDEX_BOUND_MB:
            pytest.fail(
                f"this test built a {size:.0f} MB code index of {root} (the bound is "
                f"{CODE_INDEX_BOUND_MB:.0f} MB): index a small fixture repo under tmp_path "
                "(tests/conftest.py::no_files_of_this_checkout, #61)"
            )
        return report

    monkeypatch.setattr(code_index, "build", build)


@pytest.fixture(autouse=True)
def roomy_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every spawn in the suite sees plenty of memory, whatever the runner has (#283).

    ``min_free_mb`` is on by default, so a CI runner short of 2 GB would otherwise refuse
    the spawn a test is about. A test of admission sets its own headroom; the probes'
    own tests call ``linux_headroom`` / ``darwin_headroom`` with their fixtures. A child the
    run starts reads the same headroom (``tests/keychain_guard/rlx_machine_readings.py``, TP2).
    """
    from aisquare.core import memory

    monkeypatch.setattr(
        memory, "headroom", lambda: memory.Headroom(65_536, 131_072, "normal", None, "test")
    )


@pytest.fixture(autouse=True)
def calm_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every spawn in the suite sees an idle machine, whatever the runner's load is.

    Auto admission (``max_agents_per_project = "auto"``, the default) holds a spawn into a
    project at ``busy_floor`` while the machine reads busy, and a loaded CI runner or a
    laptop running a fleet would hold the third agent a test spawns. A test of auto
    admission sets its own readings; the probes' own tests call ``darwin_thermal`` /
    ``psi_some_avg60`` with their fixtures. A child the run starts reads the same
    (``tests/keychain_guard/rlx_machine_readings.py``, TP2).
    """
    from aisquare.core import load

    monkeypatch.setattr(load, "cpu_load", lambda: load.CpuLoad(0.5, 8, None))
    monkeypatch.setattr(load, "thermal", lambda: load.Thermal(0, "test"))


@pytest.fixture(autouse=True)
def unread_file_events(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test reads macOS's file-event service here (#92), asks macOS to restart it, or lists
    this machine's processes to say what an agent left running (FS1).

    The Doctor's ``file events`` row, a busy hold's reason and the watcher's line read
    fseventsd's size with ``top``; here it reads as nothing, so no row, no naming, no line,
    whatever the runner's fseventsd holds. Their own tests set a stand-in sample. A child the
    run starts reads nothing either: the guard's ``sitecustomize`` puts the same stand-ins in
    the child (``tests/keychain_guard/rlx_machine_readings.py``, TP2), and a test gives a
    child a sample with ``RLX_TESTS_FILE_EVENTS``. *Free it* would put a password dialog on
    the person's screen, so a test that reaches it without its own stand-in fails.
    """
    from aisquare.core import file_events
    from aisquare.services import file_events as file_events_service
    from aisquare.services import leftovers, power_saver

    def never_asked() -> tuple[int, str]:
        pytest.fail("this test would have asked macOS to restart its file-event service")

    monkeypatch.setattr(file_events, "_sample", lambda: None)
    monkeypatch.setattr(file_events_service, "_last_said", None)
    monkeypatch.setattr(power_saver, "_file_events_read", None)
    monkeypatch.setattr(file_events_service, "_ask_macos", never_asked)
    monkeypatch.setattr(leftovers, "_listing", lambda: None)


@pytest.fixture(autouse=True)
def no_detached_root_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    """No in-process test starts the detached worker that posts a Run's root (#129 e).

    It runs in a session of its own and outlives the test, retrying a gateway the test
    has already shut down. A test of the worker patches ``_start_root_worker`` itself; a
    test of a traced launch patches ``_post_run_root``. Reaching this is a test that did
    neither, and it fails loudly rather than leave a process behind.
    """
    from aisquare.services import explainability

    def refuse(argv: list[str], key: bytes) -> None:
        raise AssertionError(
            "a test started a detached root worker: patch explainability._post_run_root "
            f"or _start_root_worker ({' '.join(argv[-5:])})"
        )

    monkeypatch.setattr(explainability, "_start_root_worker", refuse)


@pytest.fixture(scope="session", autouse=True)
def keychain_guard(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """No process of the run, the tests' own or a child they start, can run the real macOS
    Keychain tool (#52; ``tests/keychain_guard/rlx_keychain_guard.py``).

    A scratch home doesn't scope the Keychain. ``test_persona_import``'s Ctrl-C test ran the
    real ``security find-generic-password -s "Claude Code-credentials"`` in the ``aisquare``
    child it starts, which :func:`no_real_keychain` (this process only) never reached. So
    the guard's audit hook goes into this process, and its directory goes first on
    ``PYTHONPATH``: every Python child that inherits the run's environment loads its
    ``sitecustomize``, and the hook with it. Each refusal is a line in the returned log,
    which :func:`no_real_keychain` reads after each test.
    """
    log = tmp_path_factory.mktemp("keychain-guard", numbered=False) / "refusals.jsonl"
    log.touch()
    rlx_keychain_guard.install()
    before = {name: os.environ.get(name) for name in ("PYTHONPATH", rlx_keychain_guard.LOG_VAR)}
    paths = [KEYCHAIN_GUARD_DIR, *filter(None, (before["PYTHONPATH"] or "").split(os.pathsep))]
    os.environ["PYTHONPATH"] = os.pathsep.join(paths)
    os.environ[rlx_keychain_guard.LOG_VAR] = str(log)
    yield log
    for name, value in before.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


rlx_network_guard.install()  # in this process from its first test on (#80)

#: What a child's probe reads on ``sys`` to say the network guard is in it
#: (``rlx_network_guard.installed()``) without importing the guard: only this file and the
#: guard's own may name it (``test_no_test_reaches_the_network``). A test hands it to its probe as
#: a value (``tests/test_kimi_e2e_knock_outs.py``).
NETWORK_GUARD_MARK = rlx_network_guard.INSTALLED_MARK

#: Names the venv a scratch run made for itself, by its prefix (``sys.prefix``): the suite's
#: ``.pth`` may go in there, as on CI (:func:`run_owns_the_venv`).
OWN_VENV_VAR = "RLX_TESTS_OWN_VENV"


def network_guard_pth() -> Path:
    """Where the suite's ``.pth`` goes: this interpreter's ``site-packages``, which every child
    started with ``sys.executable`` reads, under ``-E`` and ``-I`` too."""
    return Path(sysconfig.get_paths()["purelib"]) / rlx_network_guard.PTH_NAME


def run_owns_the_venv(
    environ: Mapping[str, str] | None = None, prefix: str | os.PathLike[str] | None = None
) -> bool:
    """Whether this run owns the interpreter's ``site-packages`` (``prefix``, ``sys.prefix`` by
    default) and may put the ``.pth`` there. Never the project's own ``.venv``, which a
    developer's commands run from (#3690), whatever the environment says. Otherwise: a runner
    GitHub hosts, whose interpreter exists for this job alone (``GITHUB_ACTIONS`` with
    ``RUNNER_ENVIRONMENT=github-hosted``, and not ``act``, which sets both on a developer's
    machine), or the venv :data:`OWN_VENV_VAR` names by its prefix, one a scratch run made
    (reviewer #5290, minor 4)."""
    environ = os.environ if environ is None else environ
    here = Path(sys.prefix if prefix is None else prefix)
    with contextlib.suppress(OSError):
        if here.resolve() == (SRC.parent / ".venv").resolve():
            return False
    if (
        environ.get("GITHUB_ACTIONS") == "true"
        and environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
        and not environ.get("ACT")
    ):
        return True
    named = environ.get(OWN_VENV_VAR)
    if not named:
        return False
    with contextlib.suppress(OSError):
        return Path(named).resolve() == here.resolve()
    return False


#: How long a worker Windows refuses the ``.pth`` goes on trying, in seconds, and how often. What
#: refuses it, a rename or a read, is over in microseconds (``paths.despite_windows_contention``),
#: so only a run that is about to fail ever waits this long.
_PTH_REFUSED_FOR = 10.0
_PTH_TRIED_EVERY = 0.05


def _place_network_guard_pth() -> None:
    """Put the ``.pth`` in a run-owned venv, whole, once (runs in parallel may each write it); in
    any other, take away one an older run left. It runs the bootstrap at its literal path
    (:data:`NETWORK_GUARD_BOOT`), and only while :data:`rlx_network_guard.BOOT_VAR` is ``1``.

    Windows refuses a rename over a file another process has open, and every interpreter that
    starts opens each ``.pth`` in ``site-packages``: xdist's workers placing it at once, or a
    sibling's child starting, refused a worker's replace with ``WinError 5`` and errored every
    test of a Windows shard in setup (1654 errors, #6644, #6671). For the width of a sibling's
    rename it refuses the read too, so a refused worker that looked once saw no line and failed
    all the same (2240 errors, WG1). It looks again and tries again for
    :data:`_PTH_REFUSED_FOR`, and goes on once the ``.pth`` holds the line, its own or a
    sibling's, whole. Missing or holding anything else by then, it still fails the run. Its
    staged copy goes whatever happened, on any error too."""
    pth = network_guard_pth()
    if not run_owns_the_venv():
        with contextlib.suppress(FileNotFoundError):
            pth.unlink()
        return
    line = rlx_network_guard.pth_line(NETWORK_GUARD_BOOT)
    if _pth_holds(pth, line):
        return
    temporary = pth.with_name(f".{pth.name}.{os.getpid()}")
    try:
        temporary.write_text(line, encoding="utf-8")
        until = time.monotonic() + _PTH_REFUSED_FOR
        while not _pth_holds(pth, line):  # never over a sibling's: one worker's is enough
            try:
                os.replace(temporary, pth)
                break
            except PermissionError:
                if time.monotonic() >= until:
                    raise
            time.sleep(_PTH_TRIED_EVERY)
    finally:
        with contextlib.suppress(OSError):  # renamed away when the replace worked
            temporary.unlink()


def _pth_holds(pth: Path, line: str) -> bool:
    """Whether ``pth`` reads back as exactly ``line``: one that cannot be read does not."""
    with contextlib.suppress(OSError):
        return pth.read_text(encoding="utf-8") == line
    return False


#: How far this process has read the network guard's log: every line after it was written
#: outside a test's window until a test (:func:`no_real_network`) or the session's end reads it.
_NETWORK_READ_TO = [0]
#: What was refused outside every test's window, for the session's end to fail on.
_NETWORK_OUTSIDE: list[dict[str, Any]] = []


@pytest.fixture(scope="session", autouse=True)
def network_guard(tmp_path_factory: pytest.TempPathFactory, keychain_guard: Path) -> Iterator[Path]:
    """No process of the run, the tests' own or a child they start, reaches a host but this
    machine (#80; ``tests/keychain_guard/rlx_network_guard.py``).

    ``test_with_the_registry_unreadable_a_limit_still_reaches_the_worker_that_says_why`` sent
    made-up tokens to ``api.anthropic.com``'s usage API in every run since f2d33811 (tester
    #5112). The guard is in this process; the Keychain guard's ``sitecustomize``, first on
    ``PYTHONPATH`` (:func:`keychain_guard`), puts it in every child; and in a run-owned venv
    (:func:`run_owns_the_venv`) a ``python -E`` child, which skips ``PYTHONPATH``, gets it from
    the ``.pth``. Each refusal is a line in the returned log: :func:`no_real_network` reads a
    test's own, and the session's end fails on any outside every test's window (a session or
    module fixture's, or a child that outlived its test; reviewer #5256, minor 5).
    """
    log = tmp_path_factory.mktemp("network-guard", numbered=False) / "refusals.jsonl"
    log.touch()
    rlx_network_guard.install()
    _place_network_guard_pth()
    names = (
        rlx_network_guard.LOG_VAR,
        rlx_network_guard.BOOT_VAR,
        rlx_network_guard.OPEN_VAR,
        rlx_network_guard.PROXY_PORT_OPEN_VAR,
    )
    before = {name: os.environ.get(name) for name in names}
    os.environ[rlx_network_guard.LOG_VAR] = str(log)
    os.environ[rlx_network_guard.BOOT_VAR] = "1"
    os.environ.pop(rlx_network_guard.OPEN_VAR, None)
    os.environ.pop(rlx_network_guard.PROXY_PORT_OPEN_VAR, None)
    _NETWORK_READ_TO[0] = 0
    yield log
    late, _NETWORK_READ_TO[0] = rlx_network_guard.read_log(log, _NETWORK_READ_TO[0])
    _NETWORK_OUTSIDE.extend(late)
    for name, value in before.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value
    if _NETWORK_OUTSIDE:
        refused = list(_NETWORK_OUTSIDE)
        _NETWORK_OUTSIDE.clear()
        pytest.fail(rlx_network_guard.outside(refused), pytrace=False)


@pytest.fixture(autouse=True)
def no_real_network(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest, network_guard: Path
) -> Iterator[None]:
    """Reach no host but this machine, here or in a child (:func:`network_guard`): a test that
    tries fails at teardown, named, with each host it tried. A test of :data:`NETWORK_FILES` is
    let through, and its children with it. What was refused since the last test's window ended
    is kept for the session's end, which fails on it."""
    if network_allowed(request.node.path.name):
        monkeypatch.setenv(rlx_network_guard.OPEN_VAR, "1")
    else:
        monkeypatch.delenv(rlx_network_guard.OPEN_VAR, raising=False)
    between, start = rlx_network_guard.read_log(network_guard, _NETWORK_READ_TO[0])
    _NETWORK_OUTSIDE.extend(between)
    yield
    refusals, _NETWORK_READ_TO[0] = rlx_network_guard.read_log(network_guard, start)
    if refusals:
        pytest.fail(rlx_network_guard.failure(request.node.nodeid, refusals), pytrace=False)


PROXY_PORT_MARK = "proxy_port"
"""The marker of a test that serves its own stand-in on the explainability proxy's port
(``rlx_network_guard.PROXY_PORT``): :func:`no_real_proxy` and the guard's port rule are lifted
for it."""


def proxy_port_url(url: object) -> bool:
    """Whether ``url`` (a string or a ``urllib`` request) is the explainability proxy's port on
    this machine (``rlx_network_guard.PROXY_PORT`` on a loopback address or ``localhost``)."""
    full = getattr(url, "full_url", url)
    if not isinstance(full, str):
        return False
    try:
        parts = urlsplit(full)
        port = parts.port
    except ValueError:
        return False
    return port == rlx_network_guard.PROXY_PORT and rlx_network_guard.local(parts.hostname)


WSAECONNREFUSED = 10061
"""Windows' code for a refused connect, which its sockets raise as ``[WinError 10061]``."""


def refused_as_on_ci() -> urllib.error.URLError:
    """What ``urlopen`` raises for a port of this machine nothing listens on, as on a CI runner
    with no proxy: the connection refused, in this platform's socket's own words (on Windows,
    the system's message as CPython words it: its trailing spaces and full stops dropped)."""
    if sys.platform == "win32":
        words = ctypes.FormatError(WSAECONNREFUSED).rstrip("".join(map(chr, range(33))) + ".")
        reason = ConnectionRefusedError(errno.ECONNREFUSED, words, None, WSAECONNREFUSED)
    else:
        reason = ConnectionRefusedError(errno.ECONNREFUSED, os.strerror(errno.ECONNREFUSED))
    return urllib.error.URLError(reason)


@pytest.fixture(autouse=True)
def no_real_proxy(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    """No test reads the explainability proxy on this machine (CI9).

    ``explainability.proxy_url`` ships as ``http://127.0.0.1:9090``, and a developer who runs
    the proxy has it there: every health read a run made, by ``probe_proxy`` from the doctor's
    lane and ``explainability`` commands, read that REAL proxy, so their tests passed or failed
    by what ran on the machine. ``probe_proxy``'s one way out (``services.explainability.urlopen``)
    answers for that port as a CI runner does, where nothing listens: connection refused, and no
    socket. Any other URL is read for real: a stand-in on an ephemeral port
    (``tests/proxy_stub.py``) is the way to test a healthy proxy. Anything else that reaches the
    port, here or in a child, the network guard refuses and fails by name
    (``rlx_network_guard.PROXY_PORT``). A test marked ``proxy_port`` gets neither."""
    if request.node.get_closest_marker(PROXY_PORT_MARK) is not None:
        monkeypatch.setenv(rlx_network_guard.PROXY_PORT_OPEN_VAR, "1")
        return
    monkeypatch.delenv(rlx_network_guard.PROXY_PORT_OPEN_VAR, raising=False)
    from aisquare.services import explainability as explainability_service

    real = vars(explainability_service)["urlopen"]  # core.tls's, as the module binds it

    def urlopen(url: Any, *, timeout: float) -> Any:
        if proxy_port_url(url):
            raise refused_as_on_ci()
        return real(url, timeout=timeout)

    monkeypatch.setattr(explainability_service, "urlopen", urlopen)


@pytest.fixture
def keychain_fake_for_children(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The suite's fake ``security`` (``tests/test_claude_keychain.py``'s ``FakeKeychain``,
    no items) for every Python child this test starts with the run's environment: the
    guard's ``sitecustomize`` points the child's ``claude_accounts.KEYCHAIN_TOOL`` at it.
    For a test whose ``aisquare`` child picks an account, which on a Mac reads the
    Keychain: without it the guard refuses the real tool and fails the test (#52)."""
    from tests.test_claude_keychain import FakeKeychain

    fake = FakeKeychain(tmp_path / "keychain-for-children")
    monkeypatch.setenv(rlx_keychain_guard.FAKE_VAR, str(fake.tool))
    return fake


@pytest.fixture(autouse=True)
def no_real_keychain(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest, keychain_guard: Path
) -> Iterator[None]:
    """Never read the macOS Keychain of the machine the suite runs on.

    The credentials are read from the files the tests write, on every platform; a test of
    the Keychain turns it on itself, with a fake ``security`` (tests/test_claude_keychain.py),
    and a test whose child process reads it hands that child the fake through
    ``RLX_TESTS_KEYCHAIN_TOOL``. Run on a Mac, the plain account's item is the developer's
    own login. ``KEYCHAIN_TOOL`` points at the guard's sentinel, which the guard refuses
    like the real tool: a test that reaches either, here or in a child, fails at teardown,
    named, with what it ran (:func:`keychain_guard`).
    """
    from aisquare.core import claude_accounts as core

    monkeypatch.setattr(core, "keychain_platform", lambda: False)
    monkeypatch.setattr(core, "KEYCHAIN_TOOL", rlx_keychain_guard.SENTINEL)
    core.forget_keychain_reads()
    start = keychain_guard.stat().st_size
    yield
    core.forget_keychain_reads()
    refusals, _ = rlx_keychain_guard.read_log(keychain_guard, start)
    if refusals:
        pytest.fail(rlx_keychain_guard.failure(request.node.nodeid, refusals), pytrace=False)


@pytest.fixture(autouse=True)
def no_native_clipboard(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never write the clipboard of the machine the suite runs on.

    On a local session every copy in the TUI also runs the platform's clipboard tool
    (``core.clipboard.local_writer``): ``pbcopy`` on a Mac, ``wl-copy`` on a Wayland
    desktop. Left to it, the pane tests would overwrite the developer's clipboard
    hundreds of times, and each copy's toast would wait on a real process. Here a copy
    carries OSC 52 alone, to a terminal known to take it (``osc52_terminal``), so its
    toast is the caller's own "copied …" that the gesture tests assert, raised at once
    (``cached_writer`` says no tool, so nothing waits on the clipboard thread). The
    tests of the native route and of the other terminals put the real functions back,
    beside a fake tool on PATH (tests/fake_clipboard.py). ``native_writer`` is the search
    inside tmux, where only the remote question is asked again at each copy.
    """
    from aisquare.core import clipboard

    clipboard.forget_writer()
    monkeypatch.setattr(clipboard, "local_writer", lambda: None)
    monkeypatch.setattr(clipboard, "native_writer", lambda: None)
    # The next tools after the first, and the user's tmux (``tmux load-buffer -w``): never
    # the machine's own, here. The tests of those routes put their own in (R13, #146).
    monkeypatch.setattr(clipboard, "fallback_writers", lambda first, **_: ())
    monkeypatch.setattr(clipboard, "relay_writer", lambda: None)
    monkeypatch.setattr(clipboard, "cached_writer", lambda: None)
    monkeypatch.setattr(clipboard, "osc52_terminal", lambda env: "accepts")


PYPI_CLOSED = "PyPI is not asked from the test suite"
"""What :func:`no_pypi` answers for every PyPI lookup a test did not supply its own for."""


@pytest.fixture(autouse=True)
def no_pypi(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, object]]:
    """Never ask PyPI from a test; answer as an offline machine does.

    ``install_route.fetch_latest`` is the one request to PyPI in the package: ``aisquare
    upgrade`` and asq's daily release check (``services.updates``) both ask it. Every
    ``FleetApp`` a test builds runs that check, and only the route kept it offline: a
    checkout is never checked, and the suite runs editable. From a non-editable install
    (``pip install .``, a uv tool, a packager's run) the UI tests asked PyPI twenty
    times in two files, and waited out a timeout each where the network is firewalled
    (review of #301, M1). The answer is the one an offline machine gets, which every
    caller already takes as "no answer". Tests of the lookup and the upgrade put their own
    over this one (``tests/installer_seams.py``, ``machine`` in test_lifecycle_upgrade.py)
    or call the real function they took at import. Each ask is kept, for a probe.
    """
    from aisquare.services import install_route

    asked: list[dict[str, object]] = []

    def offline(timeout: float = 0.0, **kwargs: object) -> install_route.LatestRelease:
        asked.append(dict(kwargs))
        return install_route.LatestRelease(None, PYPI_CLOSED)

    monkeypatch.setattr(install_route, "fetch_latest", offline)
    return asked


TLS_CLOSED = "the suite makes no TLS handshake off this machine"
"""What :func:`no_tls_probe` answers for a handshake to any host but this machine's own."""

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


@pytest.fixture(autouse=True)
def no_tls_probe(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Never shake hands with a real host from a test; answer as a refused connection does.

    ``core.tls.handshake`` is ``doctor --live``'s ``tls`` row (#403): a verified handshake to
    api.anthropic.com. Every test that ran ``doctor --live`` sent a TCP connect and a TLS
    ClientHello there, eight of them, and waited out the 10 s timeout where a firewall drops
    rather than refuses (REVIEW-403, MAJOR-1). Refused, the row warns "could not reach", as
    an offline machine's does. A handshake to this machine (a test's own TLS server) runs
    for real; a test of the row puts its own stand-in over this one. Each refused host is
    kept, for a probe.
    """
    from aisquare.core import tls

    real = tls.handshake
    refused: list[str] = []

    def handshake(host: str, *, port: int = 443, timeout: float = 10.0) -> None:
        if host in _LOOPBACK_HOSTS:
            real(host, port=port, timeout=timeout)
            return
        refused.append(host)
        raise ConnectionRefusedError(TLS_CLOSED)

    monkeypatch.setattr(tls, "handshake", handshake)
    return refused


@pytest.fixture(autouse=True)
def no_hook_binary_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never run a hook's aisquare for its version; answer as this install.

    Hooks written by ``agents connect`` under the suite name whatever
    ``_aisquare_command`` resolves: the console script beside this interpreter
    when there is one, otherwise the machine's ``aisquare`` — a pyenv shim on the
    author's box. Which one is ambient state, and running it would grade the
    developer's PATH rather than this tree. Tests of the probe itself capture the
    real function at import and call it against fake scripts they write
    (test_doctor_stale_hook_binary.py). An agent's own program, asked with passing folders
    (``agents.agent_version``), is no aisquare: its version is unknown.
    """
    from aisquare.core import agents
    from aisquare.core.version import __version__

    monkeypatch.setattr(
        agents, "hook_binary_version", lambda argv, env=None, **_: None if env else __version__
    )


class _BoardWithoutFsync(sqlite3.Connection):
    """A connection that stops waiting for the disk once the store has set its journal.

    ``open_store`` runs ``PRAGMA journal_mode = WAL`` and then migrates one step at a time,
    each step a commit of its own: 45 commits for every home a test makes, and SQLite's default
    (``synchronous = FULL``) has the disk confirm each. On windows-latest a commit measured
    21 ms (a fresh store 0.95 s, a third of the leg's time), on a Linux runner a millisecond or
    two. A test's board is thrown away with its ``tmp_path``: nothing in it has to survive a
    power cut. Everything else is as it was: the pragma is set only AFTER the journal mode took
    (a file that is not a database, or a store held by another connection, fails at that statement
    exactly as before) and an error from it is left unsaid.
    """

    _quiet = False

    def execute(self, sql: str, parameters: Any = (), /) -> sqlite3.Cursor:
        cursor = super().execute(sql, parameters)
        if not self._quiet and sql.startswith("PRAGMA journal_mode"):
            self._quiet = True
            with contextlib.suppress(sqlite3.Error):
                super().execute("PRAGMA synchronous = OFF")
        return cursor


@pytest.fixture(scope="session", autouse=True)
def the_board_does_not_wait_for_the_disk() -> Iterator[None]:
    """Every ``sqlite3.connect`` of the run returns a :class:`_BoardWithoutFsync`.

    A caller that names its own ``factory`` keeps it. A test that patches ``sqlite3.connect``
    replaces this for its own length (``test_store_migration_race``), and the real function it
    calls through is this one: the connection it gets traces the same statements.
    """
    real_connect = sqlite3.connect

    def connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        if len(args) < 6:  # the sixth positional is ``factory``
            kwargs.setdefault("factory", _BoardWithoutFsync)
        connection: sqlite3.Connection = real_connect(*args, **kwargs)
        return connection

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sqlite3, "connect", connect)
        yield


@pytest.fixture(scope="session", autouse=True)
def the_command_tree_is_built_once() -> Iterator[None]:
    """``CliRunner.invoke(app)`` gets the click tree of ``aisquare`` from this, once.

    Typer builds the whole tree again for every ``invoke``: 242 commands, their signatures and
    type hints, 99 ms for ``--version`` on a Mac, which is all of its cost, and about 2 700
    ``invoke`` calls of the suite are parametrized into many thousands of runs. Four CLI files
    (581 tests) took 37 s of CPU and now take 7. The tree is a function of the app's
    registrations alone, so it is built again when their count moves, and an app a test makes
    for itself is never kept. ``typer.main.get_command`` is not touched: the tests that read
    the tree (``test_documented_commands``) still see it built.
    """
    from aisquare.cli.app import app as main_app

    real: Any = None
    built: dict[str, Any] = {}

    def get_command(app: Any) -> Any:
        if app is not main_app:
            return real(app)
        shape = (
            len(app.registered_commands),
            len(app.registered_groups),
            id(app.registered_callback),
        )
        if built.get("shape") != shape:
            built.update(shape=shape, command=real(app))
        return built["command"]

    with pytest.MonkeyPatch.context() as patch:
        import typer.testing

        real = typer.testing._get_command  # type: ignore[attr-defined]
        patch.setattr(typer.testing, "_get_command", get_command)
        yield


@pytest.fixture(autouse=True)
def no_store_broker(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never start a store broker process from a test's launch; mark it ready instead.

    ``aisquare launch`` of an agent that sandboxes its tools starts one per launch
    (``services.store_broker.run_broker``), owned by the process the agent becomes, which
    in a test is the suite itself: each would poll until the run ends. Tests of the broker
    capture the real function at import and start it against their own directory.
    """
    from aisquare.services import store_broker

    def ready(directory: Path, env: object) -> None:
        (directory / store_broker.READY).write_text("{}", encoding="utf-8")

    monkeypatch.setattr(store_broker, "run_broker", ready)


@pytest.fixture(autouse=True)
def install_outside_the_tree(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer, for the suite, that this aisquare lives outside every project tree.

    The install under test is this checkout (an editable ``src/``, a ``.venv`` beside it),
    and a test that does not ``chdir`` runs in it, where a sandboxed launch is refused
    (``services.store_broker.refuse_inside``) as it must be in a real project. Tests of
    that refusal set the install's place themselves.
    """
    from aisquare.services import store_broker

    monkeypatch.setattr(
        store_broker,
        "install_paths",
        lambda *args, **kwargs: (Path("/nonexistent/aisquare-under-test"),),
        raising=False,
    )


@pytest.fixture(autouse=True)
def no_real_llm_import(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test may run a model.

    ``persona import`` of anything that is not already a skill reaches
    ``services.persona_import``'s engines: a real ``claude -p`` under the manager's
    binding, or a paid API call. Both are replaced with an engine that is
    unavailable, so such an import in any test ends in ``no_import_engine``.
    ``tests/test_persona_import.py`` tests the engines themselves by capturing the
    real functions at import time, as ``test_spawn_seams.py`` does for its seams.
    """
    from aisquare.services import persona_import

    def unavailable(*_args: object, **_kwargs: object) -> NoReturn:
        raise persona_import.EngineUnavailable("tests never run a model")

    monkeypatch.setattr(persona_import, "draft_with_manager", unavailable)
    monkeypatch.setattr(persona_import, "draft_with_api", unavailable)


@pytest.fixture
def runner() -> CliRunner:
    """A Click test runner for invoking the Typer app."""
    return CliRunner()


@pytest.fixture(autouse=True)
def no_model_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """Disable harness availability probes by default so tests never shell out.

    Ladder resolution degrades to "optimistic" (pick the head rung unprobed).
    Tests that exercise probing override ``harness.probe_model`` with a fake.
    """
    monkeypatch.setenv("AISQUARE_HARNESS_PROBE", "0")


SUITE_CAPTAIN_ENV = "AISQUARE_SUITE_CAPTAIN"
"""The run's captain: ``off`` runs the whole suite with the experimental captain OFF, as it
ships; anything else (the default) with it ON. Read once, when the suite starts, never per
test: ``isolated_home`` clears the environment a test sees, and a run is one or the other.
CI runs both (``.github/workflows/ci.yml``, the ``captain off`` leg)."""

SUITE_CAPTAIN_OFF = os.environ.get(SUITE_CAPTAIN_ENV, "").strip().lower() == "off"

NEEDS_CAPTAIN = "needs_captain"
"""The marker of a test that needs the captain ON: one of the captain's own, or one that
pins what its being on adds. A captain-OFF run skips it, and says why. Nothing else may
carry it: a test that fails with the captain off and is not about the captain is a defect
of the off path, to be fixed in the code (review of #240)."""


CAPTAIN_GATE = "captain_gate"
"""The marker of a test of the captain's owner gate (#216): it runs with ``[captain] gate``
as the config says. Every other test runs with the gate off, as Phase 1 had none."""


def pytest_addoption(parser: pytest.Parser) -> None:
    shards.add_option(parser)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        f"{NEEDS_CAPTAIN}: needs the experimental captain on; skipped when "
        f"{SUITE_CAPTAIN_ENV}=off runs the suite with it off, as it ships",
    )
    config.addinivalue_line(
        "markers",
        f"{CAPTAIN_GATE}: the owner gate applies as the config says; every other test runs "
        "with it off",
    )
    config.addinivalue_line(
        "markers",
        "e2e: drives a real, signed-in Claude Code (and spends tokens); skipped unless the "
        "test's own variables name what to drive",
    )
    config.addinivalue_line(
        "markers",
        f"{PROXY_PORT_MARK}: serves its own stand-in on the explainability proxy's port, so "
        "the proxy's health read is not stubbed and the network guard lets that port through",
    )
    # A CI shard notes what it collected and ran, for the `shards` job's check that a
    # leg's shards ran its suite exactly once (tests/shards.py).
    shards.register(config)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """In a captain-OFF run, skip what needs the captain on, with the reason."""
    if not SUITE_CAPTAIN_OFF:
        return
    skip = pytest.mark.skip(
        reason=f"needs the experimental captain on; {SUITE_CAPTAIN_ENV}=off runs it off"
    )
    for item in items:
        if item.get_closest_marker(NEEDS_CAPTAIN) is not None:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def captain_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """The suite runs with the experimental captain ON (``AISQUARE_EXPERIMENTAL_CAPTAIN=1``),
    unless the run is the captain-OFF one (:data:`SUITE_CAPTAIN_OFF`).

    It ships off (``core.experimental``), and on must be the captain exactly as it was
    before the switch: every Phase 1 pin runs with it on, unchanged. The switch's own
    pins (``tests/test_captain_flag.py``) unset it or set it themselves. Off, the variable
    is unset and the config's default stands, as for every user who never turns it on;
    the tests marked :data:`NEEDS_CAPTAIN` are skipped.
    """
    if SUITE_CAPTAIN_OFF:
        monkeypatch.delenv(experimental.CAPTAIN_ENV, raising=False)
        return
    monkeypatch.setenv(experimental.CAPTAIN_ENV, "1")


@pytest.fixture(autouse=True)
def captain_gate_off(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """The captain's owner gate (#216) off, unless the test is marked :data:`CAPTAIN_GATE`.

    The gate is on by default while the captain is, and the suite runs with the captain on
    (:func:`captain_on`), so every Phase 1 pin of a privileged tool would meet a locked
    gate. Phase 1 had no gate: those pins run as they were. The gate's own pins
    (``tests/test_captain_gate.py``) read ``[captain] gate`` from the config like a user.
    Patched here, never through the environment: the product has no variable that
    switches the gate off.
    """
    if request.node.get_closest_marker(CAPTAIN_GATE) is not None:
        return
    from aisquare.services.captain import gate

    monkeypatch.setattr(gate, "configured", lambda: False)


@pytest.fixture(autouse=True)
def kimi_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """The suite runs with native Kimi Code ON (``AISQUARE_EXPERIMENTAL_KIMI=1``): every Kimi
    Code pin was written while the agent was always there, and runs unchanged. The switch has
    its own pins (``tests/test_kimi_experimental.py``), which unset the variable or set it to
    ``0`` themselves: off is how it ships. :data:`KIMI_SWITCH_ENV` set to ``0`` runs the whole
    suite with it off instead."""
    monkeypatch.setenv(experimental.KIMI_ENV, KIMI_SWITCH)


@pytest.fixture(autouse=True)
def opencode_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """The suite runs with native opencode OFF, as it ships; a suite of its own sets the
    variable to ``1``."""
    monkeypatch.setenv(experimental.OPENCODE.env, "0")


@pytest.fixture(autouse=True)
def remote_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """The suite runs with Remote ON (``AISQUARE_EXPERIMENTAL_REMOTE=1``, #46): every Remote
    pin was written while Remote was always there, and runs unchanged. Remote's switch has its
    own pins (``tests/test_remote_flag.py``), which unset or set it themselves, or ask
    :func:`remote_off`."""
    monkeypatch.setenv(experimental.REMOTE_ENV, "1")


@pytest.fixture
def remote_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remote OFF, as a fresh home has it: the variable set to ``0``, which wins over the
    config and the home's state."""
    monkeypatch.setenv(experimental.REMOTE_ENV, "0")


@pytest.fixture
def tui_login_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """The AISquare login shown in the app (``ui.tui_login``, LG1), for a test of that login.
    It ships hidden, and every other test runs as it ships."""
    from aisquare.cli.ui import tui_login

    monkeypatch.setattr(tui_login, "TUI_LOGIN", True)


@pytest.fixture
def tui_login_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """The AISquare login hidden, as it ships: set, so its pins hold once it is shown again."""
    from aisquare.cli.ui import tui_login

    monkeypatch.setattr(tui_login, "TUI_LOGIN", False)


@pytest.fixture
def captain_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """The experimental captain OFF, as it ships: for a test that pins what the shell shows by
    default (main's own UI pins, written before the captain was in it). ``captain_on`` turns
    it on for every other test."""
    monkeypatch.delenv(experimental.CAPTAIN_ENV, raising=False)
