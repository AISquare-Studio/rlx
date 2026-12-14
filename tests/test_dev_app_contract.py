# ruff: noqa: F811 - a fixture imported by name is a test's parameter
"""#90: every rlx surface rlx.app's developer app reads or runs, pinned, so none changes under it
without this file saying which.

:data:`PINS` is the list, as rlx-app keeps it: what its fleet shell and its rlxd client use
(rlxapp PRs 30 and 31, on rlxapp rc/0.1.0 at f73e2ad), and what 0.11.0 has agreed with it since.
Each pin has one test here, or names the test elsewhere that holds it (:attr:`Pin.held_by`);
:func:`test_every_surface_has_its_test` fails for one with neither. The rlxd rows are
rlxd-client's ``tests/dev_app_contract.rs``.

**A pin that fails is a change to a contract.** Tell the rlx-app manager before changing what it
holds; a new key, or a new optional flag, changes nothing here.

- The commands run through the real CLI, with the argv rlx.app sends, letter for letter:
  ``--project=<id>``, ``-- <label>``, and the home in ``RLX_HOME``.
- A key is held to its JSON type, and to whether it may be null, on agents in every state the
  dev app shows (:func:`agents`). rlx.app fails a whole project's read on one key of another type.
- No tmux, rlxd or agent is real, but for the tmux format rows, which run the dev app's own
  ``tmux`` commands on a private server.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar

import pytest

import aisquare.cli.ui.app as ui_app
from aisquare.cli import fleet as fleet_cli
from aisquare.core import responsible
from aisquare.core.ids import new_task_id
from aisquare.core.orchestrator import FLEET_AGENT_ENV_VAR
from aisquare.core.store import store_session
from aisquare.core.tmux import TmuxServer
from aisquare.models import FleetAgent
from aisquare.services import diagnostics, rlxd_host
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from tests.test_app_contract import (  # noqa: F401 - fixtures, by name
    Exited,
    Rlx,
    app_contract_env,
    fake_fleet,
    rlx,
)
from tests.test_fleet_auto_admission import Machine
from tests.test_fleet_host_choice import FakeRlxd, fake_rlxd  # noqa: F401 - fixtures, by name
from tests.test_fleet_pause_resume import Fleet, fleet, tmux  # noqa: F401 - fixtures, by name
from tests.test_fleet_service import FakeTmux, _add_task, _board_session

pytestmark = pytest.mark.usefixtures("app_contract_env", "both_hosts_here")

REPO = Path(__file__).resolve().parents[1]
RUST = "rlxd/crates/rlxd-client/tests/dev_app_contract.rs"
RLXD = "rlxd/crates/rlxd/tests"


# --- the list ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Pin:
    """One surface: its id, what rlx.app runs or reads, and where it was agreed."""

    id: str
    surface: str
    agreed: str
    held_by: str | None = None
    """``<file>::<test>``, for one a test elsewhere holds already."""


FOLLOW = "tests/test_fleet_ls_follow.py"
LIVE = "tests/test_fleet_ls_follow_live.py"
CONTRACT = "tests/test_app_contract.py"
ENVELOPE = "tests/test_cli_envelope.py"

DOCTOR = "rlx --json doctor --only fleet-hosts"
"""The one form of the doctor rlx.app runs: never the whole, which reads the Keychain."""

PINS: tuple[Pin, ...] = (
    Pin("home", "RLX_HOME names the home every call reads", "PR 31"),
    Pin("projects", "rlx --json project list", "PR 30"),
    Pin("fleet-ls.top", "rlx --json fleet ls --all --project=<id>: the project", "PR 30"),
    Pin("fleet-ls.row", "fleet ls: each row of agents[]", "PR 30"),
    Pin("fleet-ls.agent", "fleet ls: agents[].agent", "PR 30"),
    Pin("fleet-ls.session", "fleet ls: agents[].session", "PR 30"),
    Pin("fleet-ls.states", "fleet ls: ended and paused agents are listed, and how", "PR 30"),
    Pin("fleet-ls.rlxd", "fleet ls: an agent on rlxd, its tmux keys null and kept", "#88 (d)"),
    Pin("board", "rlx --json board --project=<id>", "PR 30"),
    Pin("stop", "rlx --json fleet stop --project=<id> [--force] -- <label>", "PR 30"),
    Pin("restart", "rlx --json fleet restart --project=<id> -- <label>", "PR 30"),
    Pin("tell", "rlx --json fleet tell --project=<id> -- <label> <text>", "PR 30"),
    Pin("spawn", "rlx --json fleet spawn --project=<id> [its options] <role>", "PR 30"),
    Pin(
        "pause",
        "rlx --json fleet pause <label>: stop's receipt",
        "#93",
        f"{CONTRACT}::test_p13_fleet_pause_of_a_label_prints_the_paused_agents_receipt",
    ),
    Pin("pause.help", "rlx fleet pause --help: its Usage line takes a label", "#93"),
    Pin("resume", "rlx --json fleet resume of a paused agent", "the task"),
    Pin("errors.agent", "no_such_agent, exit 1, from stop, restart, tell and pause", "PR 30"),
    Pin("errors.usage", "fleet pause: usage errors exit 2, no v1 form exits 70", "#93"),
    Pin(
        "errors.capacity-spawn",
        "capacity_busy from a spawn: exit 1, its detail a sentence, its hint retry_at <time>",
        "PR 30",
        "tests/test_fleet_auto_admission.py::"
        "test_json_fleet_spawn_says_capacity_busy_even_with_an_infinite_hold",
    ),
    Pin(
        "errors.capacity-restart",
        "capacity_busy from a restart of an ended agent, said as a spawn's is",
        "PR 30",
    ),
    Pin(
        "host.setting",
        "rlx --json config get|set fleet.host, and invalid_value",
        "PR 30",
        f"{CONTRACT}::test_p7_config_get_and_set_fleet_host",
    ),
    Pin("host.unknown-key", "unknown_key, how an rlx before fleet.host answers", "PR 30"),
    Pin(
        "host.spawn",
        "host_unavailable from a spawn: ref fleet.host, its hint and detail (c)",
        "#88",
        f"{CONTRACT}::test_p7_spawn_on_an_unusable_host_is_host_unavailable_naming_the_setting",
    ),
    Pin(
        "host.restart",
        "host_unavailable from a restart or a resume: ref the agent's label (e)",
        "#88",
        f"{CONTRACT}::test_p7_restart_and_resume_on_the_agents_own_unusable_host_name_the_agent",
    ),
    Pin("host.windows", "host_unavailable's hint on native Windows", "#88"),
    Pin("env.agent-id", "AISQUARE_FLEET_AGENT is the agent's own fleet ls agent.id", "#88"),
    Pin(
        "env.inherited",
        "AISQUARE_FLEET_AGENT reaches what the agent starts (its MCP servers)",
        "#88",
        "tests/test_fleet_on_real_rlxd.py::"
        "test_an_agent_on_real_rlxd_is_spawned_read_typed_into_and_killed",
    ),
    Pin("doctor.tmux", f"{DOCTOR}: the row 'fleet host tmux'", "#88, #103"),
    Pin("doctor.rlxd", f"{DOCTOR}: the row 'fleet host rlxd'", "#88, #103"),
    Pin("doctor.none", f"{DOCTOR}: [] while no host runs", "#103"),
    Pin("doctor.usage", "rlx --json doctor --only: what it refuses, exit 2", "#103"),
    Pin(
        "doctor.quiet",
        f"{DOCTOR} reads no Keychain: it starts the hosts' programs alone and writes nothing",
        "#103",
        "tests/test_doctor_only.py::test_on_a_real_server_it_asks_tmux_alone_and_writes_nothing",
    ),
    Pin("follow.lines", "fleet ls --all --every-project --follow: its lines", "#91"),
    Pin(
        "follow.removed",
        "--every-project --follow: a removed project's line",
        "#91",
        f"{FOLLOW}::test_an_added_project_prints_its_snapshot_and_a_removed_one_its_removed_line",
    ),
    Pin("follow.usage", "--follow without --json, --every-project with a project: exit 2", "#91"),
    Pin(
        "follow.sigterm",
        "--follow: SIGTERM ends it, exit 0",
        "#91",
        f"{LIVE}::test_sigterm_ends_it_and_stdin_at_dev_null_does_not",
    ),
    Pin(
        "follow.reader",
        "--follow: a closed stdout ends it, exit 0",
        "#91",
        f"{LIVE}::test_a_closed_reader_ends_it_within_3_seconds_with_nothing_changing",
    ),
    Pin(
        "follow.parent",
        "--follow: its parent's end ends it, exit 0",
        "#91",
        f"{LIVE}::test_its_parents_death_ends_it_within_3_seconds",
    ),
    Pin("names.session", "a project's tmux session is asq-<codename>", "PR 30"),
    Pin("names.window", "an agent's window is named by its label, its pane agent.pane_id", "PR 30"),
    Pin("tmux.formats", "the dev app's list-panes and list-sessions formats", "PR 30"),
    Pin("ui", "rlx ui --project <project>", "the task"),
    Pin("tasks", "rlx --json task list, and task show <id>", "the task"),
    Pin("usage", "rlx --json accounts usage", "the task"),
    Pin(
        "upgrade-check",
        "rlx --json upgrade --check",
        "the task",
        f"{CONTRACT}::test_p3_upgrade_check_under_bare_json_has_7_8s_keys",
    ),
    Pin(
        "v1.bare",
        "bare --json is byte for byte what it was before --schema-version",
        "#7",
        f"{ENVELOPE}::test_bare_json_prints_the_bytes_it_printed_before_the_envelope",
    ),
    Pin(
        "v1.envelope",
        "--json --schema-version 1 of accounts list, board, doctor, fleet ls, upgrade --check",
        "#7",
        f"{ENVELOPE}::test_each_versioned_command_prints_one_valid_envelope_of_its_bare_payload",
    ),
    Pin("v1.refusals", "no_versioned_form (70), unsupported_schema_version and usage (2)", "#7"),
    Pin("rlxd.hello", "hello as rlx.app says it, role tui, protocol 1", "PR 31", f"{RUST}::hello"),
    Pin(
        "rlxd.hello-refused",
        "a hello refused: unauthorized, incompatible_protocol {supported}",
        "PR 31",
        f"{RUST}::a_hello_that_is_refused",
    ),
    Pin("rlxd.status", "status is ok", "PR 31", f"{RUST}::status"),
    Pin("rlxd.pty-list", "pty.list: pty_id, cols, rows", "PR 31", f"{RUST}::pty_list"),
    Pin("rlxd.pty-screen", "pty.screen and all it reads of it", "PR 31", f"{RUST}::pty_screen"),
    Pin(
        "rlxd.pty-flags",
        "keep_trailing_spaces and include_modes, on pty.screen and pty.subscribe",
        "#92, #95",
        f"{RUST}::the_screens_two_flags",
    ),
    Pin(
        "rlxd.pty-subscribe",
        "pty.subscribe: pty.snapshot, pty.output, pty.exited, then its closing reply",
        "PR 31",
        f"{RUST}::pty_subscribe",
    ),
    Pin(
        "rlxd.pty-write",
        "pty.write by text, one key, or paste; pty.resize",
        "PR 31",
        f"{RUST}::pty_write_and_resize",
    ),
    Pin(
        "rlxd.pty-size",
        "a plain pty.resize always works; a new size sends a pty.snapshot; pty.list's size_owner",
        "#89",
        f"{RUST}::a_ptys_size_and_who_owns_it",
    ),
    Pin(
        "rlxd.codes",
        "unknown_pty, pty_exited, write_too_large, unknown_method, invalid_params, invalid_request",
        "PR 31",
        f"{RUST}::the_codes_a_view_handles",
    ),
    Pin(
        "rlxd.pty-busy",
        "pty_busy, a write its program doesn't read",
        "PR 31",
        f"{RLXD}/pty.rs::a_program_that_reads_nothing_makes_a_write_busy",
    ),
    Pin(
        "rlxd.frame-too-large",
        "frame_too_large, and the connection goes on",
        "PR 31",
        f"{RLXD}/pty.rs::a_frame_over_the_limit_is_refused_by_name_and_the_connection_goes_on",
    ),
    Pin(
        "rlxd.gap",
        "daemon.gap {from, to, topics}",
        "PR 31",
        "rlxd/crates/rlxd/src/bus.rs::an_output_gap_starts_where_the_loss_did",
    ),
    Pin(
        "rlxd.paths",
        "rlxd.sock or its short path, the Windows pipe, the token's file",
        "PR 31",
        f"{RUST}::where_rlxd_is_found",
    ),
    Pin(
        "rlxd.constants",
        "PROTOCOL_VERSION, MAX_PTY_WRITE, MAX_LINE",
        "PR 31",
        f"{RUST}::the_constants",
    ),
)

Test = TypeVar("Test", bound=Callable[..., None])
HELD: dict[str, list[str]] = {}
"""Each pin with a test here, and the test's name."""


def pins(pin: str) -> Callable[[Test], Test]:
    """Registers the test as the one that holds ``pin``."""

    def record(test: Test) -> Test:
        HELD.setdefault(pin, []).append(test.__name__)
        return test

    return record


def _surface(pin: str) -> str:
    return next(one.surface for one in PINS if one.id == pin)


# --- what a key is held to -----------------------------------------------------------------------

TYPES: dict[str, Callable[[object], bool]] = {
    "string": lambda value: isinstance(value, str),
    "integer": lambda value: isinstance(value, int) and not isinstance(value, bool),
    "bool": lambda value: isinstance(value, bool),
    "array": lambda value: isinstance(value, list),
    "object": lambda value: isinstance(value, dict),
}


def _wrong(where: str, found: object, keys: dict[str, str]) -> list[str]:
    """What of ``keys`` (``{"id": "string", "detail": "string or null"}``) ``found`` does not keep:
    a line each, naming the surface and the key."""
    if not isinstance(found, dict):
        return [f"{where} is no object: {found!r}"]
    said: list[str] = []
    for key, rule in keys.items():
        kind, _, null = rule.partition(" or ")
        if key not in found:
            said.append(f"{where}.{key} is gone")
        elif found[key] is None:
            if null != "null":
                said.append(f"{where}.{key} is null, and rlx.app needs a {kind}")
        elif not TYPES[kind](found[key]):
            said.append(f"{where}.{key} is no {kind}: {found[key]!r}")
    return said


def _changed(pin: str, where: str, found: list[Any], keys: dict[str, str]) -> list[str]:
    """What of ``keys`` one of ``found`` does not keep, each line naming the surface and the key,
    and each key none of them has a value for, whose type this would not have held. Nothing, while
    the surface is what rlx.app reads."""
    surface = _surface(pin)
    if not found:
        return [f"{surface}: nothing to look at"]
    wrong = dict.fromkeys(line for one in found for line in _wrong(where, one, keys))
    if wrong:
        return [f"{surface}: {line}" for line in wrong]
    never = [key for key in keys if all(one[key] is None for one in found)]
    return [f"{surface}: this test never saw {where}.{key} with a value" for key in never]


def _json(done: Exited, pin: str) -> Any:
    assert done.code == 0, f"{_surface(pin)} exited {done.code}: {done.stdout}{done.stderr}"
    return json.loads(done.stdout.strip().splitlines()[-1])


def _refused(done: Exited, code: int) -> dict[str, Any]:
    """The error object rlx.app reads off a failed command: one line of JSON, every value a
    string."""
    assert done.code == code, done
    said: dict[str, Any] = json.loads(done.stdout.strip().splitlines()[-1])
    assert all(isinstance(value, str) for value in said.values()), said
    return said


# --- the fleet the dev app looks at --------------------------------------------------------------


@dataclass(frozen=True)
class Agents:
    """One project with an agent in each state the dev app draws."""

    project: str
    codename: str
    live: FleetAgent
    worker: FleetAgent
    """A live coder in its own worktree, on a task."""
    ended: FleetAgent
    paused: FleetAgent
    on_rlxd: FleetAgent


def _stored(agent_id: str) -> FleetAgent:
    with store_session() as store:
        row = store.get_fleet_agent(agent_id)
    assert row is not None
    return row


@pytest.fixture
def agents(
    fleet: Fleet,
    tmux: FakeTmux,
    fake_rlxd: FakeRlxd,
    rlx: Rlx,
) -> Agents:
    """``tests/test_fleet_pause_resume.py``'s project alpha, its manager and its coder, and four
    agents more: one that ended, one paused, one on an account with a persona and at its usage
    limit, and one on rlxd."""
    project = fleet.alpha.id

    def spawned(*options: str) -> FleetAgent:
        done = rlx("--json", "fleet", "spawn", f"--project={project}", *options, "coder")
        return _stored(_json(done, "spawn")["agent"]["id"])

    # More agents than the spawn guard lets one machine start at once, however busy it is.
    assert rlx("--json", "config", "set", "fleet.busy_floor", "50").code == 0
    ended, paused = spawned("--label=done-1"), spawned("--label=paused-1")
    rlx("--json", "fleet", "stop", f"--project={project}", "--", ended.label)
    rlx("--json", "fleet", "pause", f"--project={project}", "--", paused.label)
    limited = spawned("--label=limited-1", "--account=1", "--persona=skeptic")
    _board_session(limited, "working")
    assert rlx("--json", "config", "set", "fleet.host", "rlxd").code == 0
    on_rlxd = spawned("--label=on-rlxd")
    assert rlx("--json", "config", "set", "fleet.host", "tmux").code == 0
    with store_session() as store:
        assert limited.session_id is not None
        session = store.get_session(limited.session_id)
        assert session is not None
        seen = {
            "model": "claude-opus-5-5",
            "effort": "high",
            "persona": "skeptic",
            "transcript_path": "/tmp/session.jsonl",
        }
        store.upsert_session(session.model_copy(update=seen))
        store.mark_limited(limited.session_id, datetime.now(tz=UTC) + timedelta(hours=2))
        found = store.get_project(project)
    assert found is not None and found.codename
    manager = fleet.agents["alpha/manager"]
    worker = next(a for key, a in fleet.agents.items() if key.startswith("alpha/coder"))
    return Agents(project, found.codename, manager, worker, ended, paused, on_rlxd)


@pytest.fixture
def listed(agents: Agents, rlx: Rlx) -> dict[str, Any]:
    data: dict[str, Any] = _json(_app_lists(rlx, agents.project), "fleet-ls.top")
    return data


def _app_lists(rlx: Rlx, project: str) -> Exited:
    return rlx("--json", "fleet", "ls", "--all", f"--project={project}")


def _row(listed: dict[str, Any], agent: FleetAgent) -> dict[str, Any]:
    return next(row for row in listed["agents"] if row["agent"]["id"] == agent.id)


# --- the home, and the projects ------------------------------------------------------------------


@pins("home")
def test_rlx_home_alone_names_the_home(
    agents: Agents,
    rlx: Rlx,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """rlx.app sets it on every call, and nothing else of rlx's."""
    monkeypatch.delenv("AISQUARE_HOME", raising=False)
    here = os.environ["RLX_HOME"]
    ids = [project["id"] for project in _json(rlx("--json", "project", "list"), "projects")]
    assert agents.project in ids, f"RLX_HOME={here} was not read"
    monkeypatch.setenv("RLX_HOME", str(tmp_path / "another"))
    assert _json(rlx("--json", "project", "list"), "projects") == []


@pins("projects")
def test_project_list(agents: Agents, rlx: Rlx) -> None:
    with store_session() as store:
        store.set_project_nickname(agents.project, "Alpha")
        group = store.create_project_group("ops")
        store.update_project_layout(agents.project, group_id=group.id)
    projects = _json(rlx("--json", "project", "list"), "projects")
    assert isinstance(projects, list)
    keys = {
        "id": "string",
        "codename": "string or null",
        "name": "string",
        "nickname": "string or null",
        "root": "string",
        "pinned": "bool",
        "group": "string or null",
        "onboarded_at": "string or null",
    }
    assert _changed("projects", "project", projects, keys) == []


# --- fleet ls ------------------------------------------------------------------------------------


@pins("fleet-ls.top")
def test_fleet_ls_says_the_project(listed: dict[str, Any], agents: Agents) -> None:
    keys = {
        "name": "string or null",
        "codename": "string or null",
        "tmux_session": "string or null",
        "spawn_host": "string or null",
        "project": "object",
        "agents": "array",
    }
    assert _changed("fleet-ls.top", "fleet ls", [listed], keys) == []
    assert _changed("fleet-ls.top", "fleet ls.project", [listed["project"]], {"id": "string"}) == []
    assert (listed["project"]["id"], listed["codename"]) == (agents.project, agents.codename)
    assert listed["spawn_host"] in ("tmux", "rlxd")


@pins("fleet-ls.row")
def test_fleet_ls_says_each_row(listed: dict[str, Any]) -> None:
    rows = listed["agents"]
    keys = {
        "agent": "object",
        "session": "object or null",
        "state": "string",
        "detail": "string or null",
        "tmux_session": "string or null",
        "host": "string",
        "held": "bool",
    }
    assert _changed("fleet-ls.row", "agents[]", rows, keys) == []
    assert {row["host"] for row in rows} == {"tmux", "rlxd"}
    # Where the listing found its server, a path only when that is not its recorded name's.
    wrong = [line for row in rows for line in _wrong("agents[]", row, {"socket_at": SOCKET_AT})]
    assert not wrong, wrong


SOCKET_AT = "string or null"

AGENT_KEYS = {
    "id": "string",
    "label": "string",
    "role": "string",
    "pane_id": "string or null",
    "pty_id": "string or null",
    "tmux_socket": "string or null",
    "socket_path": "string or null",
    "task_id": "string or null",
    "branch": "string or null",
    "cwd": "string",
    "persona": "string or null",
    "created_at": "string",
    "ended_at": "string or null",
    "paused_at": "string or null",
    "account_slot": "integer or null",
    "exit_status": "integer or null",
    "worktree": "bool",
}


@pins("fleet-ls.agent")
def test_fleet_ls_says_each_agent(listed: dict[str, Any]) -> None:
    assert (
        _changed("fleet-ls.agent", "agent", [row["agent"] for row in listed["agents"]], AGENT_KEYS)
        == []
    )


@pins("fleet-ls.session")
def test_fleet_ls_says_each_agents_session(listed: dict[str, Any]) -> None:
    sessions = [row["session"] for row in listed["agents"] if row["session"] is not None]
    keys = {
        "model": "string or null",
        "effort": "string or null",
        "limit_resets_at": "string or null",
        "persona": "string or null",
        "last_seen_at": "string",
        "transcript_path": "string or null",
    }
    assert _changed("fleet-ls.session", "session", sessions, keys) == []


@pins("fleet-ls.states")
def test_fleet_ls_all_lists_what_ended_and_what_is_paused(
    listed: dict[str, Any], agents: Agents
) -> None:
    """The dev app's Restart and Resume act on the rows that ended; it tells them by these."""
    live, ended, paused = (_row(listed, a) for a in (agents.live, agents.ended, agents.paused))
    assert (live["agent"]["ended_at"], live["agent"]["paused_at"]) == (None, None)
    assert ended["state"] == "exited" and ended["agent"]["ended_at"]
    assert ended["agent"]["exit_status"] == 0 and ended["agent"]["paused_at"] is None
    assert paused["state"] == "paused" and paused["agent"]["paused_at"]
    worker = _row(listed, agents.worker)["agent"]
    assert worker["worktree"] is True and worker["task_id"] and worker["branch"]


@pins("fleet-ls.rlxd")
def test_fleet_ls_keeps_an_rlxd_agents_tmux_keys_and_nulls_them(
    listed: dict[str, Any], agents: Agents
) -> None:
    row = _row(listed, agents.on_rlxd)
    tmux_only = ("pane_id", "tmux_socket", "socket_path")
    assert row["host"] == "rlxd" and row["agent"]["pty_id"]
    assert {key: row["agent"].get(key, "gone") for key in tmux_only} == dict.fromkeys(tmux_only)
    assert (row.get("tmux_session", "gone"), row.get("socket_at", "gone")) == (None, None)
    assert _row(listed, agents.live)["agent"]["pty_id"] is None


# --- board ---------------------------------------------------------------------------------------


@pins("board")
def test_board(agents: Agents, fleet: Fleet, rlx: Rlx) -> None:
    team_service.add_note("from the manager", board_id=agents.project)
    with store_session() as store:
        told = _add_task(fleet.alpha, "Told").model_copy(update=dict(id=new_task_id(), key="more"))
        store.upsert_task(told.model_copy(update={"detail": "what it is", "role": "coder"}))
    board = _json(rlx("--json", "board", f"--project={agents.project}"), "board")
    assert (
        _changed(
            "board", "board", [board], {"tasks": "array", "events": "array", "sessions": "array"}
        )
        == []
    )
    task_keys = {
        "id": "string",
        "number": "integer or null",
        "title": "string",
        "status": "string",
        "role": "string or null",
        "claimed_by": "string or null",
        "updated_at": "string",
        "detail": "string or null",
    }
    assert _changed("board", "tasks[]", board["tasks"], task_keys) == []
    event_keys = {"kind": "string", "ts": "string", "payload": "object"}
    assert _changed("board", "events[]", board["events"], event_keys) == []
    texts = [event["payload"].get("text") for event in board["events"]]
    assert "from the manager" in texts, "a note's words are its event's payload.text"


# --- what the dev app does -----------------------------------------------------------------------

RECEIPT = {
    "agent": "object",
    "claims_released": "array",
    "release_failed": "string or null",
    "killed": "string or null",
    "marked_only": "bool",
}


@pins("stop")
@pytest.mark.parametrize("force", [False, True], ids=["", "--force"])
def test_fleet_stop(agents: Agents, rlx: Rlx, force: bool) -> None:
    flag = ["--force"] if force else []
    done = rlx(
        "--json", "fleet", "stop", f"--project={agents.project}", *flag, "--", agents.worker.label
    )
    receipt = _json(done, "stop")
    assert _wrong("fleet stop", receipt, RECEIPT) == []
    stopped = receipt["agent"]
    assert (stopped["id"], stopped["label"]) == (agents.worker.id, agents.worker.label)
    assert stopped["ended_at"]


@pins("resume")
def test_fleet_resume(agents: Agents, rlx: Rlx) -> None:
    """A project's every paused agent, each with its own outcome."""
    said = _json(rlx("--json", "fleet", "resume", f"--project={agents.project}"), "resume")
    assert _changed("resume", "fleet resume", [said], {"receipts": "array", "ok": "bool"}) == []
    [receipt] = [r for r in said["receipts"] if r["agent"]["id"] == agents.paused.id]
    keys = {"agent": "object", "outcome": "string", "why": "string or null", "started": "object"}
    assert not (wrong := _wrong("fleet resume: receipts[]", receipt, keys)), wrong
    assert (receipt["outcome"], said["ok"]) == ("done", True)
    assert receipt["started"]["label"] == agents.paused.label


@pins("restart")
@pytest.mark.parametrize("which", ["worker", "ended", "paused"])
def test_fleet_restart(agents: Agents, rlx: Rlx, which: str) -> None:
    """The dev app's Restart, and its Resume, which sends the same."""
    agent: FleetAgent = getattr(agents, which)
    done = rlx("--json", "fleet", "restart", f"--project={agents.project}", "--", agent.label)
    started = _json(done, "restart")["started"]
    assert started["label"] == agent.label, "it comes back under its own label"
    assert started["id"] != agent.id and started["ended_at"] is None


@pins("tell")
def test_fleet_tell(agents: Agents, rlx: Rlx) -> None:
    words = "-- carry on, please"
    done = rlx(
        "--json", "fleet", "tell", f"--project={agents.project}", "--", agents.live.label, words
    )
    keys = {"label": "string", "delivered": "bool", "how": "string"}
    assert _changed("tell", "fleet tell", [_json(done, "tell")], keys) == []


@pins("spawn")
def test_fleet_spawn(agents: Agents, rlx: Rlx, tmux: FakeTmux) -> None:
    """Every option the dev app's Spawn sends, at once."""
    with store_session() as store:
        task = store.team_tasks(agents.project)[0]
    done = rlx(
        "--json",
        "fleet",
        "spawn",
        f"--project={agents.project}",
        "--label=from-the-app",
        f"--task={task.id}",
        "--account=1",
        "--prompt=read the board first",
        "tester",
    )
    receipt = _json(done, "spawn")
    keys = {"agent": "object", "tmux_session": "string or null", "notes": "array"}
    assert not (wrong := _wrong("fleet spawn", receipt, keys)), wrong
    agent = receipt["agent"]
    assert (agent["label"], agent["role"]) == ("from-the-app", "tester")
    assert (agent["task_id"], agent["account_slot"]) == (task.id, 1)


@pins("errors.agent")
@pytest.mark.parametrize("verb", ["stop", "restart", "tell", "pause"])
def test_an_agent_that_is_not_there(agents: Agents, rlx: Rlx, verb: str) -> None:
    text = ["hi"] if verb == "tell" else []
    done = rlx("--json", "fleet", verb, f"--project={agents.project}", "--", "nobody", *text)
    said = _refused(done, 1)
    assert said["error"] == "no_such_agent" and "nobody" in said["detail"]


@pins("errors.usage")
def test_fleet_pauses_usage_errors(agents: Agents, rlx: Rlx) -> None:
    assert rlx("--json", "fleet", "pause", "--no-such-flag").code == 2
    versioned = rlx("--json", "--schema-version", "1", "fleet", "pause", agents.worker.label)
    assert versioned.code == 70
    assert json.loads(versioned.stdout)["error"]["code"] == "no_versioned_form"


@pins("errors.capacity-restart")
def test_a_restart_a_busy_machine_holds(
    agents: Agents, rlx: Rlx, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Of an agent that ended: a running one's frees its own seat, and a paused one's, the app's
    Resume, is never held (tests/test_fleet_auto_admission.py). rlx.app parses the time out of
    the hint and shows it on the person's clock, with the detail's sentence."""
    agent = agents.ended
    assert rlx("--json", "config", "set", "fleet.busy_floor", "1").code == 0
    Machine(monkeypatch).busy()
    done = rlx("--json", "fleet", "restart", f"--project={agents.project}", "--", agent.label)
    said = _refused(done, 1)
    assert said["error"] == "capacity_busy", said
    found = re.fullmatch(r"retry_at (\S+)", said["hint"])
    assert found is not None, f"rlx.app reads the hint as 'retry_at <time>': {said['hint']!r}"
    assert datetime.fromisoformat(found[1]) > datetime.now(tz=UTC)
    assert "nothing started" in said["detail"] and len(said["detail"].split()) > 5, said


@pins("pause.help")
def test_fleet_pauses_help_names_the_label(agents: Agents, rlx: Rlx) -> None:
    """rlx.app's one way to learn that this rlx pauses one agent. Were the label gone from this
    line, its Pause would go from the app, and nothing would say why."""
    before = _json(_app_lists(rlx, agents.project), "fleet-ls.top")["agents"]
    done = rlx("fleet", "pause", "--help")
    assert done.code == 0, done
    usage = [line for line in done.stdout.splitlines() if "usage:" in line.lower()]
    assert len(usage) == 1 and re.search(r"\bpause\b.*\blabel\b", usage[0], re.I), usage
    after = _json(_app_lists(rlx, agents.project), "fleet-ls.top")["agents"]
    assert [row["agent"] for row in after] == [row["agent"] for row in before], "it paused nobody"


# --- the host ------------------------------------------------------------------------------------


@pins("host.unknown-key")
def test_a_setting_rlx_does_not_have_is_unknown_key(rlx: Rlx) -> None:
    unknown = _refused(rlx("--json", "config", "get", "fleet.no_such"), 1)
    assert unknown == {"error": "unknown_key", "ref": "fleet.no_such"}


@pins("host.windows")
def test_the_hint_on_native_windows(
    fleet: Fleet,
    fake_rlxd: FakeRlxd,
    rlx: Rlx,
    request: pytest.FixtureRequest,
) -> None:
    """Shown as it is: there is no tmux there to offer instead."""
    request.getfixturevalue("native_windows_here")
    fake_rlxd.installed = False
    done = rlx("--json", "fleet", "spawn", f"--project={fleet.alpha.id}", "coder")
    said = _refused(done, 1)
    assert (said["error"], said["ref"]) == ("host_unavailable", "fleet.host")
    assert said["hint"] == "Install rlxd with rlx daemon install"


# --- AISQUARE_FLEET_AGENT ------------------------------------------------------------------------


@pins("env.agent-id")
def test_each_agent_carries_its_own_rows_id_and_a_restart_gives_a_new_one(
    agents: Agents,
    tmux: FakeTmux,
    fake_rlxd: FakeRlxd,
    rlx: Rlx,
) -> None:
    """rlx.app's dashboards server is started by the agent, and says whose it is by this."""
    assert FLEET_AGENT_ENV_VAR == "AISQUARE_FLEET_AGENT"
    assert fake_rlxd.spawned[-1]["env"]["AISQUARE_FLEET_AGENT"] == agents.on_rlxd.id

    def carried() -> str:
        env = tmux.spawned[-1]["env"]
        assert isinstance(env, dict)
        return str(env["AISQUARE_FLEET_AGENT"])

    label = agents.worker.label
    again = rlx("--json", "fleet", "restart", f"--project={agents.project}", "--", label)
    started = _json(again, "restart")["started"]
    assert carried() == started["id"] != agents.worker.id
    listed = _json(_app_lists(rlx, agents.project), "fleet-ls.top")
    mine = [r["agent"] for r in listed["agents"] if r["agent"]["label"] == label]
    assert carried() in [agent["id"] for agent in mine if agent["ended_at"] is None]


# --- the doctor's fleet host rows ----------------------------------------------------------------


class _Server:
    """The fleet's tmux server as the doctor's row asks it."""

    def __init__(self, pid: int | None) -> None:
        self._pid = pid

    def available(self) -> bool:
        return True

    def server_absent(self) -> bool:
        return self._pid is None

    def server_pid(self) -> int | None:
        return self._pid


OWN = responsible.Owner(own=True, name="own")
AN_APP = responsible.Owner(own=False, name="pid 88101 (iTerm2)", app=True)


def _hosts(
    rlx: Rlx,
    monkeypatch: pytest.MonkeyPatch,
    *,
    tmux_pid: int | None = None,
    rlxd_pid: int | None = None,
    owner: responsible.Owner = OWN,
) -> dict[str, dict[str, Any]]:
    """What :data:`DOCTOR` prints, by each row's name."""
    status = None if rlxd_pid is None else {"pid": rlxd_pid}
    monkeypatch.setattr(diagnostics, "_uncreated_home", lambda name: None)
    monkeypatch.setattr(diagnostics, "_fleet_server", lambda socket: _Server(tmux_pid))
    monkeypatch.setattr(fleet_service, "other_host_kept", lambda config=None: None)
    monkeypatch.setattr(rlxd_host, "status_or_none", lambda call=None: status)
    monkeypatch.setattr(responsible, "owner", lambda pid, resolve=None: owner)
    done = rlx(*DOCTOR.split()[1:])
    rows = _json(done, "doctor.tmux")
    assert isinstance(rows, list), rows
    keys = {"name": "string", "status": "string", "detail": "string", "fix": "string or null"}
    wrong = [line for row in rows for line in _wrong("doctor", row, keys)]
    assert not wrong, wrong
    return {row["name"]: row for row in rows}


@pins("doctor.tmux")
def test_the_doctors_tmux_host_row(rlx: Rlx, monkeypatch: pytest.MonkeyPatch) -> None:
    """rlx.app reads it once after an action that started the server: anything but this puts its
    stricter rule for tmux back."""
    hosts = _hosts(rlx, monkeypatch, tmux_pid=4242)
    assert list(hosts) == ["fleet host tmux"], "the hosts that run, and no other check"
    own = hosts["fleet host tmux"]
    assert own["status"] == "ok" and "responsible: own" in own["detail"]
    apps = _hosts(rlx, monkeypatch, tmux_pid=4242, owner=AN_APP)["fleet host tmux"]
    assert apps["status"] == "warn" and "responsible: pid 88101 (iTerm2)" in apps["detail"]


@pins("doctor.rlxd")
def test_the_doctors_rlxd_host_row(rlx: Rlx, monkeypatch: pytest.MonkeyPatch) -> None:
    own = _hosts(rlx, monkeypatch, rlxd_pid=4343)["fleet host rlxd"]
    assert own["status"] == "ok" and "responsible: own" in own["detail"]
    apps = _hosts(rlx, monkeypatch, rlxd_pid=4343, owner=AN_APP)["fleet host rlxd"]
    assert apps["status"] == "warn" and "responsible: pid 88101 (iTerm2)" in apps["detail"]


@pins("doctor.none")
def test_the_doctor_has_no_row_for_a_host_that_does_not_run(
    rlx: Rlx,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _hosts(rlx, monkeypatch) == {}


@pins("doctor.usage")
@pytest.mark.parametrize(
    "more",
    [["--only", "keychain"], ["--only", "fleet-hosts", "--live"],
     ["--only", "fleet-hosts", "--fix"]],
    ids=["a name it does not know", "--live", "--fix"],
)  # fmt: skip
def test_what_the_narrow_doctor_refuses(
    rlx: Rlx, monkeypatch: pytest.MonkeyPatch, more: list[str]
) -> None:
    """Exit 2, as an rlx from before ``--only`` answers it. rlx.app takes that for a failed
    check and keeps its stricter rule: it never runs the whole doctor instead."""
    ran: list[str] = []
    monkeypatch.setattr(diagnostics, "doctor", lambda **_: ran.append("the whole doctor"))
    monkeypatch.setattr(diagnostics, "apply_fixes", lambda: ran.append("its fixes"))
    done = rlx("--json", "doctor", *more)
    assert done.code == 2 and json.loads(done.stdout)["error"] == "usage", done
    assert ran == []


# --- fleet ls --follow ---------------------------------------------------------------------------


@pins("follow.lines")
def test_follows_lines_under_bare_json(fake_fleet: list[Any], rlx: Rlx) -> None:
    """A project's snapshot is what ``fleet ls`` prints for it, then one ``synced``. Its parent
    is gone in this fixture, so it ends by itself: exit 0."""
    done = rlx("--json", "fleet", "ls", "--all", "--every-project", "--follow")
    assert (done.code, done.stderr) == (0, ""), done
    *snapshots, last = [json.loads(line) for line in done.stdout.splitlines()]
    assert [one["project"]["id"] for one in snapshots] == [project.id for project in fake_fleet]
    for one in snapshots:
        keys = {"codename": "string or null", "spawn_host": "string", "agents": "array"}
        assert not (wrong := _wrong("--follow's snapshot", one, keys)), wrong
    assert last == {"synced": True, "projects": 2}
    alone = rlx("--json", "fleet", "ls", "--all", f"--project={fake_fleet[0].id}", "--follow")
    assert alone.code == 0 and len(alone.stdout.splitlines()) == 1, alone


@pins("follow.usage")
@pytest.mark.parametrize(
    "argv",
    [
        ["fleet", "ls", "--all", "--follow"],
        ["--json", "fleet", "ls", "--all", "--every-project", "--project=prj_x"],
    ],
    ids=["no --json", "a project"],
)
def test_follows_usage_errors(fake_fleet: list[Any], rlx: Rlx, argv: list[str]) -> None:
    """On the fixture whose follow ends by itself: one that ran would exit 0 here, not hang."""
    assert rlx(*argv).code == 2, argv


# --- names, and tmux -----------------------------------------------------------------------------


@pins("names.session")
def test_a_projects_session_is_asq_and_its_codename(
    listed: dict[str, Any], agents: Agents, tmux: FakeTmux
) -> None:
    """The dev app tells the fleet's sessions, and a pane's project, by it when rlx is not
    asked."""
    name = f"asq-{agents.codename}"
    assert listed["tmux_session"] == name
    assert name in tmux.sessions
    assert _row(listed, agents.live)["tmux_session"] == name


@pins("names.window")
def test_an_agents_window_is_its_label_and_its_pane_agent_pane_id(
    agents: Agents, tmux: FakeTmux
) -> None:
    windows = {w.pane_id: w.name for session in tmux.sessions.values() for w in session}
    assert windows[agents.live.pane_id] == agents.live.label
    assert windows[agents.worker.pane_id] == agents.worker.label


PANES = (
    "#{pane_id}\t#{pane_width}\t#{pane_height}\t#{pane_dead}\t#{session_name}\t"
    "#{window_name}\t#{pane_current_command}"
)
ACTIVITY = "#{session_name}\t#{window_activity}"
SESSIONS = "#{session_id}\t#{session_name}"
MOUSE = (
    "#{mouse_standard_flag}\t#{mouse_button_flag}\t#{mouse_all_flag}\t#{mouse_sgr_flag}\t"
    "#{mouse_utf8_flag}"
)


@pytest.fixture
def fleets_tmux() -> Iterator[TmuxServer]:
    """A real tmux as rlx starts the fleet's, on a private socket, one agent's window in it."""
    if sys.platform == "win32" or shutil.which("tmux") is None:
        pytest.skip("no tmux here")
    server = TmuxServer(f"test-{secrets.token_hex(4)}")
    try:
        server.spawn_window(
            fleet_service.session_name("amber-otter"),
            name="coder-1",
            cwd=Path("/tmp"),
            command=["sleep", "60"],
            width=120,
            height=40,
        )
        yield server
    finally:
        with contextlib.suppress(Exception):
            server.kill_server()


@pins("tmux.formats")
def test_the_dev_apps_tmux_reads_answer_on_the_fleets_server(fleets_tmux: TmuxServer) -> None:
    """Its own commands, ``-N`` and all (which starts no server). A format tmux does not know
    prints nothing, so each field is looked at. The command is filled at once, and the
    program's own name once the pane's process has become it: until then Linux says ``tmux``."""

    def read(*command: str) -> list[list[str]]:
        argv = ["tmux", "-N", "-L", fleets_tmux.socket, *command]
        done = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=True)
        return [line.split("\t") for line in done.stdout.splitlines()]

    [[pane, width, height, dead, session, window, command]] = read("list-panes", "-a", "-F", PANES)
    assert pane.startswith("%") and (width, height, dead) == ("120", "40", "0")
    assert (session, window) == ("asq-amber-otter", "coder-1") and command
    deadline = time.monotonic() + 30
    while command != "sleep" and time.monotonic() < deadline:
        time.sleep(0.05)
        [[*_, command]] = read("list-panes", "-a", "-F", PANES)
    assert command == "sleep", "pane_current_command never named the pane's program"
    [[named, activity]] = read("list-panes", "-a", "-F", ACTIVITY)
    assert named == "asq-amber-otter" and activity.isdigit()
    [[session_id, name]] = read("list-sessions", "-F", SESSIONS)
    assert session_id.startswith("$") and name == "asq-amber-otter"
    assert read("list-panes", "-a", "-F", MOUSE) == [["0"] * 5]


# --- what else the dev app runs ------------------------------------------------------------------


@pins("ui")
def test_rlx_ui_takes_the_project(
    agents: Agents,
    rlx: Rlx,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shown: list[object] = []
    monkeypatch.setattr(fleet_cli, "interactive_terminal", lambda: True)
    monkeypatch.setattr(ui_app, "run_ui", lambda **options: shown.append(options["scope"]))
    done = rlx("ui", "--project", agents.project)
    assert (done.code, shown) == (0, [frozenset({agents.project})]), done


@pins("tasks")
def test_task_list_and_show(
    agents: Agents,
    fleet: Fleet,
    rlx: Rlx,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Of the folder it runs in: neither takes ``--project``."""
    monkeypatch.chdir(fleet.alpha.root)
    tasks = _json(rlx("--json", "task", "list"), "tasks")
    keys = {"id": "string", "number": "integer", "title": "string", "status": "string"}
    assert _changed("tasks", "task list[]", tasks, keys) == []
    shown = rlx("--json", "task", "show", tasks[0]["id"])
    assert _changed("tasks", "task show", [_json(shown, "tasks")], keys) == []


@pins("usage")
def test_accounts_usage(rlx: Rlx) -> None:
    usage = _json(rlx("--json", "accounts", "usage"), "usage")
    assert isinstance(usage, list), usage


# --- --schema-version ----------------------------------------------------------------------------


@pins("v1.refusals")
@pytest.mark.parametrize(
    ("argv", "code", "exit_code"),
    [
        (["--json", "--schema-version", "1", "project", "list"], "no_versioned_form", 70),
        (["--json", "--schema-version", "2", "fleet", "ls"], "unsupported_schema_version", 2),
        (["--json", "--schema-version", "1", "nosuchcmd"], "unknown_command", 2),
        (["--json", "--schema-version", "1", "fleet", "ls", "--nope"], "usage", 2),
    ],
    ids=["no v1 form", "a later version", "no such command", "no such flag"],
)
def test_what_schema_version_refuses(
    rlx: Rlx,
    argv: list[str],
    code: str,
    exit_code: int,
) -> None:
    done = rlx(*argv)
    said = json.loads(done.stdout.strip().splitlines()[-1])
    assert (done.code, said["ok"], said["error"]["code"]) == (exit_code, False, code), done


# --- the list's own checks -----------------------------------------------------------------------


def test_every_surface_has_its_test() -> None:
    """One test each: here, or the one its pin names, which must still be there by that name."""
    ids = [pin.id for pin in PINS]
    assert len(ids) == len(set(ids)), "an id twice"
    here = {pin.id for pin in PINS if pin.held_by is None}
    assert set(HELD) == here, f"a surface with no test, or a test with none: {set(HELD) ^ here}"
    assert [pin for pin, tests in HELD.items() if len(tests) != 1] == []
    gone = [
        f"{pin.surface}: {pin.held_by}"
        for pin in PINS
        if pin.held_by is not None and not _is_there(*pin.held_by.split("::"))
    ]
    assert not gone, f"a surface's test is gone: {gone}"


def _is_there(file: str, test: str) -> bool:
    text = (REPO / file).read_text(encoding="utf-8")
    return f"def {test}(" in text if file.endswith(".py") else f"fn {test}(" in text


def test_a_key_that_goes_turns_null_or_changes_type_is_said_by_name() -> None:
    """What the pins are read with: each kind of change fails, and names the key."""
    keys = {"id": "string", "slot": "integer or null"}
    assert _wrong("agent", {"id": "a", "slot": None}, keys) == []
    assert _wrong("agent", {"slot": 1}, keys) == ["agent.id is gone"]
    assert _wrong("agent", {"id": None, "slot": 1}, keys) == [
        "agent.id is null, and rlx.app needs a string"
    ]
    assert _wrong("agent", {"id": "a", "slot": True}, keys) == ["agent.slot is no integer: True"]
    unseen = _changed("fleet-ls.agent", "agent", [{"id": "a", "slot": None}], keys)
    assert len(unseen) == 1 and unseen[0].endswith("never saw agent.slot with a value")
