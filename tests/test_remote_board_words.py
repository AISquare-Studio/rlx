"""The phone's Board names no command, whichever process serves it (R13; validator #5592, gap 1).

rlx's own board lines keep the command an agent acts on: a usage-limit line names the ``fleet
switch`` that moves the agent, a pause the ``fleet resume`` that brings it back
(``watch.STORED_TAILS``). asq's board leaves it out (``watch.shown_text``), and the phone's
Board tab drew it whole: ``api/board`` and the ``board`` frame sent the events as stored, and
the page cut only the reset. The validator stored a real limited line in the rlx service's
process and read "— `rlx fleet switch --project prj_… coder-1` moves it to the account with
the most headroom" off ``GET api/board``. The limited card on the feed said it too.

Now the server sends each of rlx's own lines in the phone's words
(``remote_server.remote_board_text``), and the stored text, ``board --json`` and asq's board
are what they were.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from aisquare.cli import watch
from aisquare.cli.app import app as cli
from aisquare.core import claude_accounts as claude_accounts_core
from aisquare.core import program
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo, TeamEvent, TeamSession
from aisquare.services import fleet as fleet_service
from aisquare.services import project as project_service
from aisquare.services import remote_needs, remote_server
from aisquare.services import team as team_service
from aisquare.services import watch as watch_service
from tests.remote_kit_helpers import PASSWORD
from tests.test_asq_names_no_command import PHONE_GUARD
from tests.test_remote_needs import NOW, _classify, _one, _row, _session, _status, _tail
from tests.test_remote_needs import _event as _needs_event
from tests.test_remote_phone_words import _free_port, way  # noqa: F401 - the fixture

RESET = remote_needs._NEEDS_RESET_SAID
"""How a limited line says its reset (the page's ``RESET_SAID``)."""


@pytest.fixture
def board_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProjectInfo:
    """A configured home, its team on, the process in the project's folder."""
    folder = tmp_path / "proj"
    folder.mkdir()
    monkeypatch.chdir(folder)
    runner = CliRunner()
    assert runner.invoke(cli, ["init", "--local", "--no-onboard", "--yes"]).exit_code == 0
    assert runner.invoke(cli, ["team", "on"]).exit_code == 0
    return fleet_service.resolve_project(None)


def _stored_lines(project: ProjectInfo) -> dict[str, tuple[str, str]]:
    """Each line rlx stores with a command in it, by name: ``(kind, text)``. The limited lines
    are ``team._limited_text``'s and the exit ``fleet._emit_exit``'s, as the hooks and a shell's
    ``fleet stop --force`` write them; the ``watch`` line is ``watch.event_text``'s; the rest
    are the writers' sentences as ``hooks`` and ``fleet`` build them (tests/test_shell_advice's
    ``STORED`` holds the same)."""
    resets = datetime.now(UTC) + timedelta(hours=8)
    notice = claude_accounts_core.LimitNotice(window="session", resets_at=resets)
    switch = project_service.fleet_command("switch", project, "coder-1")
    resume = project_service.fleet_command("resume", project)
    item = watch_service.WatchItem(
        id="w1", project_id=project.id, project_name="proj", kind="permission", summary="Bash(ls)"
    )
    return {
        "limited": ("limited", team_service._limited_text("coder-1", "", notice, project=project)),
        "handing_over": (
            team_service.LIMITED_HANDING_OVER,
            team_service._limited_text("coder-1", "", notice, project=project, handing_over=True),
        ),
        "before_limit": (
            team_service.BEFORE_LIMIT_KIND,
            "coder-1: 91% used — over the 90%-used line; work has room — "
            f'`{switch}` moves it (`before_limit = "warn"`)',
        ),
        "cool_down": (
            "handover_failed",
            "coder-1: not switched — moved 3 min ago; waiting for the reset instead — "
            f"`{switch} --force` moves it again; its own limit resets in 2h",
        ),
        "every_account_full": (
            "handover_failed",
            "coder-1: not switched — no account under the line for 'coder-1' (it is on slot 2) — "
            "every other account is over switch_at or unreadable; it stays parked until a "
            f"reset, or `{switch}` moves it by hand (headroom: work: 95% used); its own limit "
            "resets in 2h",
        ),
        "paused_refusal": (
            "handover_failed",
            "coder-1: not switched — coder-1 is paused, with no process to move: "
            f"`{resume}` brings it back, and a switch then moves it; nothing was changed",
        ),
        "worker_failed": (
            "handover_failed",
            "coder-1: not switched — hand-over worker failed (RuntimeError: boom); "
            f"`{switch}` moves it by hand; its own limit resets in 2h",
        ),
        "paused": (
            "agent_paused",
            "coder-1 paused — its claims, worktree and session are kept; "
            f"`{resume}` brings it back",
        ),
        "watch": ("watch", watch_service.event_text([item], Path("watch") / "w1.json")),
    }


def _store(project: ProjectInfo) -> dict[str, tuple[str, str]]:
    """Every line of :func:`_stored_lines` on the project's board through ``team._emit``, and
    a forced stop and auto-stop's through ``fleet._emit_exit``, under coder-1's session; what
    was stored."""
    lines = _stored_lines(project)
    row = FleetAgent(
        id="agt_1",
        project_id=project.id,
        label="coder-1",
        role="coder",
        pane_id="%1",
        session_id="ses_1",
        cwd=project.root,
        created_at=datetime.now(UTC),
        exit_status=0,
    )
    with store_session() as store:
        board = team_service._project(store, project.root, write=True)
        store.upsert_session(
            TeamSession(
                id="ses_1",
                project_id=board.id,
                role="coder",
                label="coder-1",
                started_at=datetime.now(UTC),
                last_seen_at=datetime.now(UTC),
            )
        )
        for kind, text in lines.values():
            team_service._emit(store, board.id, kind, text, session_id="ses_1")
        fleet_service._emit_exit(store, row, actor="user", force=True)
        fleet_service._emit_exit(store, row, actor="auto-stop", reason="finished")
        forced, auto = sorted(store.recent_events(board.id, limit=2), key=lambda e: e.seq)
    assert forced.kind == auto.kind == "agent_exited"
    return {
        **lines,
        "forced_stop": ("agent_exited", forced.text),
        "auto_stop": ("agent_exited", auto.text),
    }


def _texts(board: dict[str, Any]) -> dict[str, str]:
    """Each text of a board as sent, by its event's seq: coder-1's, which :func:`_store` wrote
    (``team on`` says the orchestrator is on, under no session)."""
    return {
        str(event["payload"]["seq"]): event["payload"]["text"]
        for event in board["events"]
        if event["payload"]["session_id"] == "ses_1"
    }


def _board_names_no_command(board: dict[str, Any], stored: dict[str, tuple[str, str]]) -> None:
    """What the validator read: PHONE_GUARD finds nothing in any line, the limited line still
    says its reset, and every stored line came, in the phone's words."""
    sent = sorted(_texts(board).values())
    assert len(sent) == len(stored), sent
    found = [f"{hit.group(0)!r} in {text!r}" for text in sent if (hit := PHONE_GUARD.search(text))]
    assert found == [], found
    limited = stored["limited"][1]
    said = RESET.search(limited)
    assert said is not None and limited.startswith("coder-1 hit its session limit · resets in ")
    assert limited[: said.end()] in sent, "the reset is still said: the page tells it"
    assert sorted(remote_server.remote_board_text(k, t) for k, t in stored.values()) == sent


def _board_frame(url: str, cookie: str, origin: str, project: str) -> dict[str, Any]:
    """The live ``board`` frame a phone's socket gets for ``project``, bounded."""
    from websockets.sync.client import connect

    headers = {"Origin": origin, "Cookie": f"{remote_server.COOKIE}={cookie}"}
    socket_url = url.replace("http://", "ws://", 1) + "/ws"
    with connect(socket_url, additional_headers=headers, ping_interval=None) as ws:
        ws.send(json.dumps({"subscribe_board": project}))
        until = time.monotonic() + 30
        while time.monotonic() < until:
            frame = json.loads(ws.recv(timeout=until - time.monotonic()))
            if frame["type"] == "board":
                return dict(frame["payload"])
    raise AssertionError("no board frame came")


def _served(project: ProjectInfo, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """``GET api/board``'s body, then the live ``board`` frame, from a server started as the rlx
    service's controller and asq's R panel both start it (``start_remote_server``), on
    loopback, to a phone that unlocked over httpx."""
    monkeypatch.setattr(remote_server, "_runtime", None)
    monkeypatch.setattr(remote_server, "_server", None)
    state = remote_server.runtime()
    state._state.password = PASSWORD
    state._save_state()
    port = _free_port()
    info = remote_server.start_remote_server(port=port)
    try:
        url = info.url_local.rstrip("/")
        origin = f"http://127.0.0.1:{port}"
        with httpx.Client(trust_env=False, headers={"origin": origin}, timeout=30) as phone:
            assert phone.post(f"{url}/api/unlock", json={"password": PASSWORD}).status_code == 200
            read = phone.get(f"{url}/api/board", params={"project": project.id})
            cookie = phone.cookies.get(remote_server.COOKIE)
        assert read.status_code == 200, read.text
        assert cookie
        yield read.json()
        yield _board_frame(url, cookie, origin, project.id)
    finally:
        remote_server.stop_remote_server()


def test_the_board_a_phone_reads_and_is_streamed_names_no_command_whichever_process_serves(
    way: str,  # noqa: F811 - the fixture
    board_home: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The validator's gap 1, from a real server: a limited line stored through
    ``team._limited_text`` and ``_emit``, as the hook stores it, and one line of every kind rlx
    stores with a command, a flag or a setting in it. ``GET api/board`` and the live frame
    name none, and the limited line still says when it resets. The service's process has no
    app up; asq's does."""
    with program.at_a_shell():  # as the hook's process and a shell's `fleet stop` write them
        stored = _store(board_home)
    asides = {"handing_over": '(`on_limit = "switch"`)', "forced_stop": "(--force)"}
    for name, (_, text) in stored.items():
        said = asides[name] in text if name in asides else PHONE_GUARD.search(text)
        assert said, f"the premise: {name} is stored with its command, flag or setting"

    read, frame = list(_served(board_home, monkeypatch))

    assert program.in_app() is (way == "asq")
    _board_names_no_command(read, stored)
    _board_names_no_command(frame, stored)
    assert _texts(frame) == _texts(read), "the frame says what the read said"
    sent = set(_texts(read).values())
    assert "coder-1 paused — its claims, worktree and session are kept" in sent
    assert "watch: 1 new (1 permission)" in sent
    assert "coder-1 exited (0) — stopped by user (forced)" in sent, "as the app's own stop says"
    assert "coder-1 exited (0) — stopped automatically (finished)" in sent
    assert (
        "coder-1: not switched — hand-over worker failed (RuntimeError: boom); its own limit "
        "resets in 2h".replace("hand-over", "handover")
        in sent
    )
    assert all("`" not in text and "switch_at" not in text for text in sent), sent


def test_the_stored_text_and_the_cli_s_board_keep_every_command(board_home: ProjectInfo) -> None:
    """Agents act on the stored line, and ``board --json`` prints it: byte for byte what was
    stored, with every command, whatever the phone was sent."""
    stored = _store(board_home)
    with store_session() as store:
        board = team_service._project(store, board_home.root)
        kept = {event.text for event in store.recent_events(board.id, limit=50)}
    printed = CliRunner().invoke(cli, ["--json", "board"])
    assert printed.exit_code == 0, printed.output
    events = json.loads(printed.stdout.strip().splitlines()[-1])["events"]
    newest = {event["payload"]["text"] for event in events}
    assert {text for _, text in stored.values()} <= kept
    five = ("worker_failed", "paused", "watch", "forced_stop", "auto_stop")
    assert newest == {stored[name][1] for name in five}, "the CLI's glance: the newest, whole"
    assert "(--force)" in stored["forced_stop"][1], "a shell's forced stop, as it says it"


@pytest.mark.parametrize("name", ["limited", "handing_over", "before_limit", "paused", "watch"])
def test_asq_s_board_shows_what_it_always_did(name: str, board_home: ProjectInfo) -> None:
    """asq's board (``watch.shown_text``) is untouched: the phone's words are the phone's. Where
    asq cut the command, the phone says the same; past it, the phone cuts what asq keeps."""
    kind, stored = _stored_lines(board_home)[name]
    event = TeamEvent(id="e", project_id="p", kind=kind, text=stored, created_at=datetime.now(UTC))
    program.enter_app()
    try:
        shown = watch.shown_text(event)
    finally:
        program.leave_app()
    phone = remote_server.remote_board_text(kind, stored)
    if kind in watch.STORED_TAILS:
        assert shown == phone != stored
    else:
        assert shown == stored != phone
    assert PHONE_GUARD.search(phone) is None and "`" not in phone


def test_the_limited_card_on_the_feed_names_no_command() -> None:
    """The feed's limited card showed the stored line less its reset: its ``detail.text`` (and
    so its excerpt) said the ``fleet switch``, on the feed, a ``needs_you`` frame and ``remote
    needs --json`` alike. The card offers its own Switch."""
    project = ProjectInfo(id="prj_alpha", root=Path("work"))
    notice = claude_accounts_core.LimitNotice(window="session", resets_at=NOW + timedelta(hours=2))
    row = _row()
    session = _session(row, state="limited", resets=NOW + timedelta(hours=2))
    text = team_service._limited_text("coder-1", "", notice, project=project)
    assert PHONE_GUARD.search(text), "the premise: the stored line names its switch"
    events = [_needs_event(7, "limited", text, session=session)]
    status = _status(row, "limited", session, detail="limit resets in 2h (14:00)")
    item = _one(_classify(status, _tail(), events))
    assert item.kind == "limited" and item.actions == ("switch", "open", "dismiss")
    assert item.detail["text"] == "coder-1 hit its session limit", item.detail
    assert item.excerpt == item.detail["text"]
    assert PHONE_GUARD.search(json.dumps(item.detail)) is None


def test_a_board_sent_raw_fails_the_check(
    board_home: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mutant: with the server's phone words taken out (each line sent as stored, as at rc
    3d5adfc8), the same check fails on the read, on the frame and on the card."""
    stored = _store(board_home)
    monkeypatch.setattr(remote_server, "remote_board_text", lambda kind, text: text)
    read, frame = list(_served(board_home, monkeypatch))
    for board in (read, frame):
        with pytest.raises(AssertionError, match=re.escape("fleet switch")):
            _board_names_no_command(board, stored)
    with pytest.raises(AssertionError, match="hit its session limit — "):
        test_the_limited_card_on_the_feed_names_no_command()


def test_the_phone_s_rule_knows_every_kind_rlx_writes_a_command_into() -> None:
    """The phone's kinds are spelled in the Remote's module, where team's constants are not
    imported at load: each one asq's board cuts a command from, both kinds of usage-limit line
    and the before-limit warning are rlx's own lines to the phone, and every kind given phone
    words is one."""
    machine = remote_server.REMOTE_BOARD_MACHINE_KINDS
    assert set(watch.STORED_TAILS) <= machine
    assert team_service.LIMITED_KINDS | {team_service.BEFORE_LIMIT_KIND} <= machine
    assert set(remote_server.REMOTE_BOARD_WORDS) <= machine
    assert remote_server.remote_board_text("note", "`rlx fleet ls` --json") == (
        "`rlx fleet ls` --json"
    ), "an agent's note is its own, whole"
