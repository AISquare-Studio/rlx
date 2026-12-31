"""``rlx tidy``'s rule 8: the folder a session takes its messages from goes once the session is
over, and never one a live or paused agent, or a running process, still has."""

from __future__ import annotations

import os
import sys
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from aisquare.core import experimental, launch_seal
from aisquare.core.agent_adapters import opencode_door
from aisquare.models import FleetAgent, LaunchSpec, ProjectInfo
from aisquare.services import tidy
from tests.test_tidy import (  # noqa: F401 — fixtures, by name
    HOUR,
    aged,
    board,
    planned,
    row,
    rules,
    sandboxed,
)

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="its agents run in WSL2 there")

AGENT = "opencode"


def _left(ago: timedelta = 3 * HOUR) -> Path:
    """A session's folder as a launch leaves it, untouched for ``ago``."""
    at, key = opencode_door.open_door(f"ses_{uuid.uuid4()}")
    opencode_door.leave_first(at, key, "hello", spawned=True)
    aged(at, ago)
    return at


def _recorded(project: ProjectInfo, session: str, **fields: object) -> FleetAgent:
    """A fleet row whose launch record says its agent runs ``session``."""
    made = row(project, session, agent=AGENT, label=f"coder-{uuid.uuid4().hex[:6]}", **fields)
    facts = launch_seal.SessionFacts(
        id=session,
        agent=AGENT,
        native_id=session,
        transcript=None,
        home=None,
        started_at=datetime.now(UTC),
    )
    kept = launch_seal.write(
        launch_seal.LaunchRecord(
            id=made.id,
            project_id=project.id,
            project_root=str(project.root),
            role=made.role,
            agent=AGENT,
            binary="/bin/opencode",
            cwd=str(project.root),
            spec=LaunchSpec(binary="/bin/opencode"),
            session=facts,
        )
    )
    assert kept is None, kept
    return made


def test_an_ended_sessions_message_folder_goes_and_nothing_else_there(
    board: ProjectInfo,  # noqa: F811
    tmp_path: Path,
) -> None:
    ended, recent = _left(), _left(HOUR)
    _recorded(board, ended.name, ended_at=datetime.now(UTC) - 3 * HOUR)
    others = opencode_door.root() / "not-a-session"
    others.mkdir()
    linked = opencode_door.root() / f"ses_{uuid.uuid4()}"
    linked.symlink_to(tmp_path / "board", target_is_directory=True)
    aged(others, 3 * HOUR)

    made = planned(tmp_path)
    assert rules(made) == {ended.resolve(): tidy.MESSAGE_FOLDER}
    report = tidy.apply(made)
    assert [item.path for item in report.freed] == [ended.resolve()] and not report.not_freed
    assert not ended.exists() and recent.exists() and others.exists() and linked.is_symlink()
    assert tidy.receipt_text(tidy._pass_report(datetime.now(UTC), report)).endswith(
        ": 1 message folder"
    )
    again, _ = opencode_door.open_door(ended.name)
    assert (again / "key").is_file(), "a start that resumes the session makes it anew"


def test_a_session_still_in_use_keeps_its_message_folder(
    board: ProjectInfo,  # noqa: F811
    sandboxed: list[str],  # noqa: F811
    tmp_path: Path,
) -> None:
    """At rest for hours, paused, or opened by hand with no row of the fleet's."""
    live, paused, by_hand = _left(), _left(), _left()
    _recorded(board, live.name)
    then = datetime.now(UTC) - 3 * HOUR
    _recorded(board, paused.name, ended_at=then, paused_at=then)
    sandboxed.append(f"opencode --standalone --session {by_hand.name} /w")
    assert rules(planned(tmp_path)) == {}


def _starts_again(at: Path, board: ProjectInfo, running: list[str]) -> None:  # noqa: F811
    _recorded(board, at.name)


def _is_named_by_a_process(at: Path, board: ProjectInfo, running: list[str]) -> None:  # noqa: F811
    running.append(f"opencode --session {at.name}")


def _is_written_to(at: Path, board: ProjectInfo, running: list[str]) -> None:  # noqa: F811
    os.utime(at)


@pytest.mark.parametrize("meanwhile", [_starts_again, _is_named_by_a_process, _is_written_to])
def test_a_session_taken_up_after_the_look_keeps_its_message_folder(
    board: ProjectInfo,  # noqa: F811
    sandboxed: list[str],  # noqa: F811
    tmp_path: Path,
    meanwhile: Callable[[Path, ProjectInfo, list[str]], None],
) -> None:
    at = _left()
    made = planned(tmp_path)
    assert rules(made) == {at.resolve(): tidy.MESSAGE_FOLDER}
    meanwhile(at, board, sandboxed)
    report = tidy.apply(made)
    assert [why for _, why in report.not_freed] == ["skipped: its session is in use again"]
    assert (at / "key").is_file()


@pytest.mark.parametrize("unread", ["processes", "record"])
def test_what_cannot_be_read_frees_no_message_folder(
    board: ProjectInfo,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    unread: str,
) -> None:
    _left()
    if unread == "processes":
        monkeypatch.setattr(tidy, "_command_lines", lambda: None)
    else:
        row(board, f"ses_{uuid.uuid4()}", agent=AGENT)  # live, and no record says of what session
    assert rules(planned(tmp_path)) == {}


def test_a_switched_off_agents_message_folders_go_too(
    board: ProjectInfo,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(experimental.OPENCODE.env, "0")
    at = _left()
    assert rules(planned(tmp_path)) == {at.resolve(): tidy.MESSAGE_FOLDER}
