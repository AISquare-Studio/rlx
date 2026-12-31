"""The phone's Board names no command, whichever process serves it (R13; validator #5592, gap 1).

rlx's own board lines keep the command an agent acts on: a usage-limit line names the ``fleet
switch`` that moves the agent, a pause the ``fleet resume`` that brings it back
(``watch.STORED_TAILS``). asq's board leaves it out (``watch.shown_text``), and the phone's
Board tab drew it whole: ``api/board`` and the ``board`` frame sent the events as stored, and
the page cut only the reset. The validator stored a real limited line in the rlx service's
process and read "— `rlx fleet switch --project prj_… coder-1` moves it to the account with
the most headroom" off ``GET api/board``. The limited card on the feed said it too.

Now the server sends each of rlx's own lines in the phone's words
(``remote_server.remote_board_text``), and the stored text and ``board --json`` are what they
were.

Round 2 (tester #5639, manager #5641): a hand-over that failed stores why ``fleet.switch``
refused, in the shell's words, and some of those name a command in plain prose (the captain
off: "turn it on with rlx config set experimental.captain true, or
AISQUARE_EXPERIMENTAL_CAPTAIN=1"; an account: "see: rlx accounts"). Cutting code spans left
those, and broke other sentences. Each refusal that can be stored is said in rlx's words now,
whole (``services.board_words``), in asq too, and a net shows a line that still names a command
as its first clause and its reset. :func:`_refusals` builds them with the real builders.
"""

from __future__ import annotations

import json
import re
import shutil
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from aisquare.cli import watch
from aisquare.cli.app import app as cli
from aisquare.cli.ui.views import doctor as doctor_view
from aisquare.core import claude_accounts as claude_accounts_core
from aisquare.core import experimental, program
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo, TeamEvent, TeamSession, TeamTask, WorkBrief
from aisquare.services import auto_mode, board_words, hooks, remote_needs, remote_server
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import fleet as fleet_service
from aisquare.services import parent as parent_service
from aisquare.services import project as project_service
from aisquare.services import settings as settings_service
from aisquare.services import team as team_service
from aisquare.services import watch as watch_service
from tests.remote_kit_helpers import PASSWORD
from tests.test_asq_names_no_command import PHONE_GUARD, _command_paths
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
    resets = team_service._now() + timedelta(hours=8)  # the clock _limited_text reads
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
            "every other account is turned off, over switch_at or unreadable; "
            "it stays parked until a "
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


RESET_SAID = "; its own limit resets in 2h"
"""How a failed hand-over's line ends (``hooks._own_reset``)."""


def _row_of(project: ProjectInfo, label: str = "coder-1") -> FleetAgent:
    return FleetAgent(
        id=f"agt_{label}",
        project_id=project.id,
        label=label,
        role="coder",
        pane_id="%1",
        session_id="ses_1",
        cwd=project.root,
        created_at=datetime.now(UTC),
        exit_status=0,
    )


def _refusal(build: Callable[[], object]) -> str:
    """The sentence ``build`` refuses with: what it raises, or the error it returns."""
    try:
        made = build()
    except Exception as exc:  # each builder's own: FleetError, NoSuchAccount, WrongAgent…
        return str(exc)
    assert isinstance(made, str | Exception), made
    return str(made)


def _refusals(project: ProjectInfo, monkeypatch: pytest.MonkeyPatch) -> dict[str, tuple[str, str]]:
    """Every refusal a failed hand-over can store (``hooks``: "<label>: not switched —
    <refusal>; its own limit resets …"), each made by its real builder, as the shell says it and
    as the app does: ``{name: (shell, app)}``. ``fleet.switch``'s own refusals before it stops
    the agent (the captain off, a replay the captain's board refuses, a hand-over already moving
    it, a paused row in both of ``_paused_by_the_owner``'s forms, an unknown role, a row
    replaced meanwhile) and the accounts' a hand-over meets choosing where to go
    (``claude_accounts.choose``: a project's default gone, a binding's account gone, another
    agent's account, one number two accounts share, a slot removed, a slot never there)."""
    row = _row_of(project)
    captain = row.model_copy(update={"role": fleet_service.CAPTAIN_ROLE, "label": "captain"})
    first = claude_accounts_core.create_account()
    gone = claude_accounts_core.create_account()
    accounts_service.set_default(str(gone.slot), project=project)
    shutil.rmtree(gone.config_dir)
    other = first.model_copy(update={"agent": "codex"})

    builds: dict[str, Callable[[], object]] = {
        "captain_off": lambda: fleet_service._refuse_the_captain_while_off(captain),
        "captain_replay": lambda: fleet_service._refuse_a_replay_spawn_refuses(
            project, row, "captain", "user"
        ),
        "in_hand_over": lambda: fleet_service._in_hand_over(project, "switch", "coder-1"),
        "paused_by_the_owner": lambda: fleet_service._paused_by_the_owner(project, "coder-1"),
        "paused_task_closed": lambda: fleet_service._paused_by_the_owner(
            project, "coder-1", closes="task is done"
        ),
        "unknown_role": lambda: fleet_service._require_role("ghost"),
        "replaced": lambda: fleet_service._replaced(project, "coder-1", row, "agt_old"),
        "default_gone": lambda: accounts_service.choose(role="tester", project=project),
        "binding_gone": lambda: accounts_service.choose(role="coder", project=project),
        "wrong_agent": lambda: accounts_service.choose(str(first.slot), agent="codex"),
        "two_in_one_number": lambda: accounts_service._two_in_one_number("1", [first, other]),
        "vanished": lambda: accounts_service._vanished(None),
        "no_such_slot": lambda: accounts_service.resolve("9"),
    }
    settings_service.bind_role("coder", account="9")
    made: dict[str, tuple[str, str]] = {}
    with monkeypatch.context() as patched:  # the captain's conditions, for its builders alone
        patched.setattr(experimental, "captain_enabled", lambda: False)
        patched.setattr(experimental, "captain_role", lambda role: role == "captain")
        patched.setattr(fleet_service, "is_the_captains_row", lambda agent: True)
        patched.setattr(fleet_service, "_fixed_label", lambda role, label, **_: None)
        for name, build in builds.items():
            with program.at_a_shell():
                shell = _refusal(build)
            with program.for_the_phone():
                app = _refusal(build)
            made[name] = (shell, app)
    return made


def _refusal_lines(refusals: dict[str, tuple[str, str]]) -> dict[str, tuple[str, str]]:
    """Each refusal as the hand-over's worker stores it: a ``handover_failed`` line."""
    return {
        name: ("handover_failed", f"coder-1: not switched — {shell}{RESET_SAID}")
        for name, (shell, _) in refusals.items()
    }


ENV_SET = re.compile(r"\b[A-Z][A-Z0-9_]*=\S")
"""A variable set for a command: ``AISQUARE_EXPERIMENTAL_CAPTAIN=1``."""

BROKEN = re.compile(
    r"\bsee[;:,]|\bsee$|\(or\b|one of[,;]|\(\s*\)|(?:—|;|,|:) ?[;,]|\s[,;:]|[—;:,(]\s*$"
)
"""What a sentence cut in the wrong place leaves (tester #5639): "— see; its own limit",
"ask the owner (or Resume agents… in rlx) brings it back", "expected one of, or 'agent'"."""


def _says_it_in_rlx(said: str, where: str) -> None:
    """A person's line: no command, flag or variable to set, and a whole sentence."""
    for pattern in (PHONE_GUARD, ENV_SET, BROKEN):
        found = pattern.search(said)
        assert found is None, f"{where}: {found.group(0)!r} in {said!r}"
    assert "`" not in said, f"{where}: {said!r}"


ON_THE_PHONE = {
    "Settings ▸ App settings ▸ Agent settings ▸ Advanced ▸ Roles": "rlx's role settings on the "
    "machine",
    "Settings ▸ App settings ▸ Experimental": "rlx's experimental settings on the machine",
    "see the Accounts page": "see rlx's accounts on the machine",
}
"""Each page of asq's a board line names, as the phone, which has none of them, says it (PL7):
where in rlx, on the machine."""


def _on_the_phone(asq: str) -> str:
    """asq's words for a line as the phone says it: each of :data:`ON_THE_PHONE`'s places."""
    for page, phone in ON_THE_PHONE.items():
        asq = asq.replace(page, phone)
    return asq


def _in_asq(kind: str, text: str) -> str:
    event = TeamEvent(id="e", project_id="p", kind=kind, text=text, created_at=datetime.now(UTC))
    program.enter_app()
    try:
        return watch.shown_text(event)
    finally:
        program.leave_app()


def _store(
    project: ProjectInfo, extra: dict[str, tuple[str, str]] | None = None
) -> dict[str, tuple[str, str]]:
    """Every line of :func:`_stored_lines`, and ``extra``, on the project's board through
    ``team._emit``, and a forced stop and auto-stop's through ``fleet._emit_exit``, under
    coder-1's session; what was stored."""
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
        for kind, text in (extra or {}).values():
            team_service._emit(store, board.id, kind, text, session_id="ses_1")
        # Round 4 (reviewer #5721, finding 1): three more kinds rlx writes, by their builders.
        limited = next(e for e in store.recent_events(board.id, limit=50) if e.kind == "limited")
        routed = parent_service.routed_text(store, limited, project, 0)
        blocked = auto_mode._blocked_text(
            "coder-1", 4, step=(auto_mode._mode_step("coder", fleet_service.settings()), project)
        )
        released = "wire the doctor's row (fleet shutdown)"  # team._release_session's, why=
        more = {
            "routed": ("routed", routed),
            "auto_mode_blocked": ("auto_mode_blocked", blocked),
            "released_at_shutdown": ("task_released", released),
        }
        for kind, text in more.values():
            team_service._emit(store, board.id, kind, text, session_id="ses_1")
    assert forced.kind == auto.kind == "agent_exited"
    return {
        **lines,
        "forced_stop": ("agent_exited", forced.text),
        "auto_stop": ("agent_exited", auto.text),
        **(extra or {}),
        **more,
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
    assert found == [], "\n".join(found)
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
    fake_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The validator's gap 1, from a real server: a limited line stored through
    ``team._limited_text`` and ``_emit``, as the hook stores it, one line of every kind rlx
    stores with a command, a flag or a setting in it, and every refusal a failed hand-over
    stores (:func:`_refusals`, round 2). ``GET api/board`` and the live frame name none, each
    line a whole sentence, and the limited line still says when it resets. The service's
    process has no app up; asq's does."""
    refusals = _refusals(board_home, monkeypatch)
    with program.at_a_shell():  # as the hook's process and a shell's `fleet stop` write them
        stored = _store(board_home, _refusal_lines(refusals))
    asides = {"handing_over": '(`on_limit = "switch"`)', "forced_stop": "(--force)"}
    for name, (_, text) in stored.items():
        said = asides[name] in text if name in asides else PHONE_GUARD.search(text)
        assert said, f"the premise: {name} is stored with its command, flag or setting"

    read, frame = list(_served(board_home, monkeypatch))

    assert program.in_app() is (way == "asq")
    _board_names_no_command(read, stored)
    _board_names_no_command(frame, stored)
    assert _texts(frame) == _texts(read), "the frame says what the read said"
    for seq, text in _texts(read).items():
        _says_it_in_rlx(text, f"api/board #{seq}")
    sent = set(_texts(read).values())
    assert (
        "coder-1: not switched — the captain is experimental; turn it on in rlx's experimental "
        "settings on the machine; its own limit resets in 2h"
    ) in sent, "the tester's leak (#5639), said where in rlx: on the machine (PL7)"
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
    five = ("forced_stop", "auto_stop", "routed", "auto_mode_blocked", "released_at_shutdown")
    assert newest == {stored[name][1] for name in five}, "the CLI's glance: the newest, whole"
    assert "(--force)" in stored["forced_stop"][1], "a shell's forced stop, as it says it"


SAID_AS_THE_APP_SAYS = frozenset(
    {"captain_off", "captain_replay", "in_hand_over", "unknown_role", "replaced"}
)
"""The refusals whose builders say them in the app's words themselves (``prog.shell_advice``'s
``app=``): a stored one reads in asq and on the phone exactly as the builder says it there."""

IN_THE_OWNERS_WORDS = {
    "paused_by_the_owner": "coder-1 is paused, and only the owner ends a pause — ask the owner: "
    "their Resume agents… in rlx brings it back; nothing was changed",
    "paused_task_closed": "coder-1 is paused, and only the owner ends a pause — ask the owner: "
    "their Resume agents… in rlx ends its pause, as its task is done; nothing was changed",
}
"""``_paused_by_the_owner`` answers agents and keeps the owner's command (test_shell_advice's
ALLOWED); a person reads the owner's Resume, theirs still."""


def test_each_refusal_a_hand_over_stores_is_said_in_rlx_s_words_whole_in_asq_and_on_the_phone(
    board_home: ProjectInfo, fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Manager #5641 (4): every refusal a failed hand-over can store, made by its builder at a
    shell, reads in asq (``watch.shown_text``) and on the phone (``remote_board_text``) with no
    command, flag or variable to set, as one whole sentence: where in rlx to act, the role list
    kept, the owner's Resume theirs, the Accounts page for an account. The phone says each of
    asq's pages on the machine (PL7). At a shell, whole."""
    refusals = _refusals(board_home, monkeypatch)
    assert set(refusals) == SAID_AS_THE_APP_SAYS | set(IN_THE_OWNERS_WORDS) | {
        "default_gone",
        "binding_gone",
        "wrong_agent",
        "two_in_one_number",
        "vanished",
        "no_such_slot",
    }
    for name, (kind, stored) in _refusal_lines(refusals).items():
        app = refusals[name][1]
        assert PHONE_GUARD.search(stored) or ENV_SET.search(stored), f"the premise: {name}"
        asq = _in_asq(kind, stored)
        phone = remote_server.remote_board_text(kind, stored)
        _says_it_in_rlx(asq, f"asq {name}")
        assert phone == _on_the_phone(asq), name
        assert "▸" not in phone and "Accounts page" not in phone, (name, phone)
        event = TeamEvent(id="e", project_id="p", kind=kind, text=stored, created_at=NOW)
        assert watch.shown_text(event) == stored, f"{name}: the shell's, whole"
        # `app` is the builder's own words, built for the phone (`_refusals`).
        if name in SAID_AS_THE_APP_SAYS:  # the hand-over in one word: not `hook hand-over`
            said = f"coder-1: not switched — {app}{RESET_SAID}".replace("hand-over", "handover")
            assert phone == said, name
        elif name in IN_THE_OWNERS_WORDS:
            assert asq == f"coder-1: not switched — {IN_THE_OWNERS_WORDS[name]}{RESET_SAID}"
        else:
            assert phone.startswith(f"coder-1: not switched — {app}"), (name, phone)
            assert board_words.ACCOUNTS_PAGE in asq and asq.endswith(RESET_SAID), (name, asq)
    unknown = refusals["unknown_role"][1]
    assert "expected one of: manager, coder" in unknown and "one with a preset, or" in unknown


@pytest.mark.parametrize(
    "name",
    ["limited", "handing_over", "before_limit", "cool_down", "paused", "watch", "forced_stop"],
)
def test_asq_says_rlx_s_own_lines_as_the_phone_does_and_the_shell_whole(
    name: str, board_home: ProjectInfo
) -> None:
    """asq's board and the phone say rlx's own lines alike (``board_words.said_in_rlx``); a
    shell's board shows the stored line whole."""
    with program.at_a_shell():
        kind, stored = _store(board_home)[name]
    event = TeamEvent(id="e", project_id="p", kind=kind, text=stored, created_at=datetime.now(UTC))
    asq = _in_asq(kind, stored)
    assert asq == remote_server.remote_board_text(kind, stored) != stored
    _says_it_in_rlx(asq, name)
    assert watch.shown_text(event) == stored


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
    machine = board_words.MACHINE_KINDS
    assert set(watch.STORED_TAILS) <= machine
    assert team_service.LIMITED_KINDS | {team_service.BEFORE_LIMIT_KIND} <= machine
    assert remote_server.remote_board_text("note", "`rlx fleet ls` --json") == (
        "`rlx fleet ls` --json"
    ), "an agent's note is its own, whole"
    assert _in_asq("note", "`rlx fleet ls` --json") == "`rlx fleet ls` --json"
    # The net's words are the Doctor's, which tests/test_asq_names_no_command.py holds to the CLI.
    assert board_words.PROGRAMS == doctor_view.PROGRAMS
    assert board_words.RLX_COMMANDS == doctor_view.RLX_COMMANDS


def _a_line_no_rule_knows() -> str:
    """A failed hand-over's line holding a refusal no rule of ``board_words.IN_RLX`` knows:
    ``hooks.fresh_replacement_refusal``'s (a switch by hand of a replacement the hand-over just
    started), at a shell: "… `--force` moves it again"."""
    row = _row_of(ProjectInfo(id="prj_x", root=Path("work"))).model_copy(
        update={"spawned_by": hooks.HANDOVER_SPAWNER, "created_at": NOW - timedelta(minutes=3)}
    )
    with program.at_a_shell():
        refusal = hooks.fresh_replacement_refusal(row, now=NOW)
    assert refusal is not None and "`--force`" in refusal, refusal
    return f"coder-1: not switched — {refusal}{RESET_SAID}"


def test_the_net_shows_a_line_that_still_names_a_command_as_its_first_clause_and_reset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Manager #5641 (1): whatever no rule says in rlx's words never shows its command: the
    line's first clause and its reset. The mutant: without the net, the check fails."""
    stored = _a_line_no_rule_knows()
    phone = remote_server.remote_board_text("handover_failed", stored)
    assert phone == _in_asq("handover_failed", stored) == f"coder-1: not switched{RESET_SAID}"
    _says_it_in_rlx(phone, "phone")
    for named in ("`rlx fleet ls`", "rlx config set x true", "AISQUARE_X=1 to start", "--yes"):
        cut = board_words.said_in_rlx("handover_failed", f"coder-1: not switched — {named}")
        assert cut == "coder-1: not switched", (named, cut)

    monkeypatch.setattr(board_words, "_net", lambda text: text)
    with pytest.raises(AssertionError, match="--force"):
        _says_it_in_rlx(remote_server.remote_board_text("handover_failed", stored), "phone")


def test_without_rlx_s_words_the_net_still_hides_each_command_but_says_less(
    board_home: ProjectInfo, fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second mutant: with no rule of rlx's words (``IN_RLX`` empty), the net alone keeps
    every refusal's command off the phone, and says only that it was not switched: the rules
    are what say where in rlx to act."""
    lines = _refusal_lines(_refusals(board_home, monkeypatch))
    monkeypatch.setattr(board_words, "IN_RLX", ())
    for name, (kind, stored) in lines.items():
        said = remote_server.remote_board_text(kind, stored)
        assert PHONE_GUARD.search(said) is None and ENV_SET.search(said) is None, (name, said)
    captain = remote_server.remote_board_text(*lines["captain_off"])
    assert captain == f"coder-1: not switched{RESET_SAID}"


# --- round 3: the net knows a command with no program word (tester #5672, manager #5674) ------


def test_the_net_s_command_lists_are_the_cli_s() -> None:
    """Every command path's last two words and every hyphenated name, as PHONE_GUARD reads them
    off the real CLI (``_command_paths``): a command the CLI gains is in the net too."""
    paths = _command_paths(cli)
    pairs = {" ".join(path[-2:]) for path in paths if len(path) > 1}
    assert set(board_words.COMMAND_PAIRS) == pairs
    assert len(board_words.COMMAND_PAIRS) == len(set(board_words.COMMAND_PAIRS))
    assert set(board_words.HYPHENATED_COMMANDS) == {
        word for path in paths for word in path if "-" in word
    }


THE_TESTERS = {
    "a bare pair": (
        "handover_failed",
        "coder-1: not switched — cannot switch 'coder-1': its claims are held — wait for fleet "
        f"resume to bring it back first{RESET_SAID}",
        f"coder-1: not switched{RESET_SAID}",
    ),
    "a hyphenated name": (
        "handover_failed",
        "coder-1: not switched — cannot switch 'coder-1': the remote link is stale — "
        f"regenerate-password makes a new one{RESET_SAID}",
        f"coder-1: not switched{RESET_SAID}",
    ),
    "a pair and a path": (
        "handover_failed",
        f"coder-1: not switched — run accounts trust /work first{RESET_SAID}",
        f"coder-1: not switched{RESET_SAID}",
    ),
    "a limited line's bare switch": (
        "limited",
        "coder-1 hit its session limit · resets in 8h — fleet switch coder-1 moves it",
        "coder-1 hit its session limit · resets in 8h",
    ),
}
"""Tester #5672's four lines, each naming a command with no program word, and what the net
shows of each: its first clause and its reset."""


@pytest.mark.parametrize("case", sorted(THE_TESTERS))
def test_the_net_catches_a_command_with_no_program_word(case: str) -> None:
    kind, stored, shown = THE_TESTERS[case]
    assert PHONE_GUARD.search(stored), "the premise: the phone's guard reads a command"
    phone = remote_server.remote_board_text(kind, stored)
    assert phone == _in_asq(kind, stored) == shown
    _says_it_in_rlx(phone, case)


@pytest.mark.parametrize(
    "said",
    [
        "coder-1: not switched — the fleet is full; its own limit resets in 2h",
        "coder-1: not switched — every account is over the line; its own limit resets in 2h",
        "coder-1: not switched — the remote link is stale; its own limit resets in 2h",
        "coder-1: not switched — its task is done, so nothing resumes it; its own limit resets",
        "coder-1: not switched — a team of three holds the project; its own limit resets in 2h",
    ],
)
def test_english_that_shares_a_command_s_word_is_left_whole(said: str) -> None:
    """Manager #5674: a pair counts only when both words make a real command path."""
    assert board_words.said_in_rlx("handover_failed", said) == said


def _without(*parts: str) -> re.Pattern[str]:
    """The net as round 2 had it, plus the named ``parts`` of round 3's (``pairs``,
    ``hyphenated``)."""
    either = board_words._either
    pattern = (
        r"`|(?<![\w-])--[a-z]"
        rf"|\b(?:{either(board_words.PROGRAMS)}) (?:{either(board_words.RLX_COMMANDS)})\b"
        r"|\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+="
    )
    if "pairs" in parts:
        pattern += rf"|\b(?:{either(board_words.COMMAND_PAIRS)})\b"
    if "hyphenated" in parts:
        pattern += rf"|(?<![\w-])(?:{either(board_words.HYPHENATED_COMMANDS)})(?![\w-])"
    return re.compile(pattern)


@pytest.mark.parametrize(
    ("kept", "missed"),
    [
        ((), sorted(THE_TESTERS)),
        (("hyphenated",), ["a bare pair", "a limited line's bare switch", "a pair and a path"]),
        (("pairs",), ["a hyphenated name"]),
    ],
    ids=["round-2-net", "no-pairs", "no-hyphenated"],
)
def test_a_net_without_a_part_lets_the_tester_s_lines_through(
    kept: tuple[str, ...], missed: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mutants: the net as round 2 had it lets all four through, as tester #5672 showed;
    without the pairs, the three bare pairs; without the hyphenated names, the fourth."""
    monkeypatch.setattr(board_words, "NAMES_A_COMMAND", _without(*kept))
    leaked = []
    for case, (kind, stored, _) in sorted(THE_TESTERS.items()):
        try:
            _says_it_in_rlx(remote_server.remote_board_text(kind, stored), case)
        except AssertionError:
            leaked.append(case)
    assert leaked == missed


# --- round 4 (reviewer #5721, manager #5722) -----------------------------------------------------


def _emitted_kinds(
    sources: dict[str, str] | None = None,
) -> tuple[dict[str, set[str]], set[str]]:
    """Every kind rlx's code writes on a board, by where, read from the source (``sources``
    in place of a file's own, by its path under the package): each ``team._emit``,
    ``_finish_task`` and ``add_note`` that names its kind, each event built
    (``TeamEvent(kind=…)``, a brief's ``_Write(kind, …)``), and each event copied as another
    kind (``event.model_copy(update={"kind": …})``: ``store.save_brief``'s task transitions,
    reviewer #5889); a kind read as a literal, a module's constant, either side of a
    conditional, or what the function assigns the name. And the places that pass on a kind
    given to them (``<file>::<call>``)."""
    import ast
    import importlib

    src = Path(board_words.__file__).resolve().parents[1]
    callers = {"_emit": 2, "_finish_task": 2, "add_note": None, "TeamEvent": None, "_Write": 0}
    kinds: dict[str, set[str]] = {}
    passed: set[str] = set()

    def resolve(node: ast.AST, module: object, local: dict[str, list[ast.AST]]) -> set[str] | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return {node.value}
        if isinstance(node, ast.IfExp):
            body, orelse = resolve(node.body, module, local), resolve(node.orelse, module, local)
            return None if body is None or orelse is None else body | orelse
        if isinstance(node, ast.Name) and node.id in local:
            each = [resolve(value, module, {}) for value in local[node.id]]
            return None if None in each else set().union(*(one or set() for one in each))
        named = (
            getattr(module, node.id, None)
            if isinstance(node, ast.Name)
            else getattr(getattr(module, node.value.id, None), node.attr, None)
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
            else None
        )
        return {named} if isinstance(named, str) else None

    for path in sorted(src.rglob("*.py")):
        rel = path.relative_to(src).as_posix()
        if rel == "cli/persona.py":  # its _emit prints JSON: no board's
            continue
        tree = ast.parse((sources or {}).get(rel) or path.read_text(encoding="utf-8"))
        module = None
        for function in ast.walk(tree):
            if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if rel == "core/store.py" and function.name == "_row_to_event":
                continue  # reads a stored row back: writes nothing
            local: dict[str, list[ast.AST]] = {}
            for node in ast.walk(function):
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            local.setdefault(target.id, []).append(node.value)
            for node in ast.walk(function):
                if not isinstance(node, ast.Call):
                    continue
                name = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
                found: ast.AST | None = None
                if name in callers:
                    found = next((kw.value for kw in node.keywords if kw.arg == "kind"), None)
                    at = callers[str(name)]
                    if found is None and at is not None and len(node.args) > at:
                        found = node.args[at]
                    if found is None and name != "add_note":
                        continue
                elif name == "model_copy":
                    given = next((kw.value for kw in node.keywords if kw.arg == "update"), None)
                    if not isinstance(given, ast.Dict):
                        continue
                    found = next(
                        (
                            v
                            for k, v in zip(given.keys, given.values, strict=True)
                            if isinstance(k, ast.Constant) and k.value == "kind"
                        ),
                        None,
                    )
                    if found is None:
                        continue
                else:
                    continue
                if module is None:
                    module = importlib.import_module(
                        "aisquare." + rel.removesuffix(".py").replace("/", ".")
                    )
                got = {"note"} if found is None else resolve(found, module, local)
                if got is None:
                    passed.add(f"{rel}::{name}")
                for kind in got or ():
                    kinds.setdefault(kind, set()).add(rel)
    return kinds, passed


def _callers_of(name: str) -> set[str]:
    """Every function of rlx's code that calls ``name`` (``<file>::<function>``)."""
    import ast

    src = Path(board_words.__file__).resolve().parents[1]
    found: set[str] = set()
    for path in sorted(src.rglob("*.py")):
        rel = path.relative_to(src).as_posix()
        for function in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef) and any(
                isinstance(node, ast.Call) and getattr(node.func, "attr", None) == name
                for node in ast.walk(function)
            ):
                found.add(f"{rel}::{function.name}")
    return found


INSERTS_AN_EVENT = re.compile(r"\b(?:INSERT(?:\s+OR\s+\w+)?|REPLACE)\s+INTO\s+team_event\b", re.I)
"""SQL that writes a board event: ``INSERT [OR …] INTO`` or ``REPLACE INTO team_event``, in any
case, across line breaks (reviewer #5889, nit 4)."""


def _writing_sql(sources: dict[str, str] | None = None) -> set[str]:
    """Every function of rlx's code whose SQL inserts a board event (or of ``sources``, by
    path, in its place)."""
    import ast

    src = Path(board_words.__file__).resolve().parents[1]
    files = sources or {
        path.relative_to(src).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(src.rglob("*.py"))
    }
    found: set[str] = set()
    for rel, source in sorted(files.items()):
        for function in ast.walk(ast.parse(source)):
            if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            body = function.body
            documented = body[0].value if body and isinstance(body[0], ast.Expr) else None
            if any(
                isinstance(node, ast.Constant)
                and node is not documented
                and isinstance(node.value, str)
                and INSERTS_AN_EVENT.search(node.value) is not None
                for node in ast.walk(function)
            ):
                found.add(f"{rel}::{function.name}")
    return found


PASSED_ON = {
    "cli/team.py::add_note": "`note --kind`: note, decision, question or result",
    "services/captain/actions.py::add_note": "the captain's note tool, refused but for NOTE_KINDS",
    "services/mcp_server.py::add_note": "the agents' MCP note tool, NOTE_KINDS",
    "services/remote_server.py::add_note": "the phone's note, NOTE_KINDS",
    "services/team.py::_emit": "add_note's and _finish_task's own kind, read at their callers",
    "services/team.py::TeamEvent": "_emit's own kind, read at its callers",
    "services/briefs.py::TeamEvent": "a _Write's kind, read at each _Write(…)",
}
"""The places that write a kind given to them, and what can be given (``team.NOTE_KINDS``)."""


def test_every_kind_rlx_writes_is_said_one_way_or_named_an_author_s() -> None:
    """Reviewer #5721, finding 1: routed, auto_mode_blocked and task_released were outside
    MACHINE_KINDS, and the phone and asq showed their commands as stored. Every kind rlx's code
    writes is in exactly one of board_words' sets, rlx's own, quoting, rlx's reason around an
    author's words, or an author's, and none is listed that nothing writes: a new kind fails here
    until it is said one way."""
    kinds, passed = _emitted_kinds()
    assert passed == set(PASSED_ON), sorted(passed)
    for kind in ("task_reopened", "task_blocked"):
        assert "core/store.py" in kinds[kind], f"save_brief's own {kind}, read (reviewer #5889)"
    # Nothing writes a board event but what is read above (reviewer #5763): the store's own
    # writers are called by the functions read, and its SQL is in them alone.
    assert _callers_of("add_team_event") == {"services/team.py::_emit"}
    assert _callers_of("_insert_event") == {"core/store.py::add_brief", "core/store.py::save_brief"}
    assert _writing_sql() == {
        "core/store.py::add_signal_events",
        "core/store.py::_insert_event",
        "core/store.py::add_team_event",
    }
    assert {"signal", "brief_created", "brief_evidence", "task_reopened", "task_blocked"} <= set(
        kinds
    ), "the store's own writers' kinds, read"
    written = set(kinds) | team_service.NOTE_KINDS
    assert _unsaid(kinds) == [], _unsaid(kinds)
    assert set().union(*SETS) == written, sorted(set().union(*SETS) - written)
    assert {"routed", "auto_mode_blocked", "task_released"} <= written, "the reviewer's three"


SETS = (
    board_words.MACHINE_KINDS,
    board_words.QUOTING_KINDS,
    board_words.REASON_KINDS,
    board_words.AUTHORED_KINDS,
)
"""board_words' four ways of saying a kind."""


def _unsaid(kinds: dict[str, set[str]]) -> list[str]:
    """The kinds written that are not in exactly one of :data:`SETS`."""
    written = set(kinds) | team_service.NOTE_KINDS
    return sorted(kind for kind in written if sum(kind in each for each in SETS) != 1)


@pytest.mark.parametrize("hour", [9, 20], ids=["reset_the_same_day", "reset_across_midnight"])
def test_the_reviewer_s_three_kinds_say_rlx_s_part_in_rlx_s_words(
    board_home: ProjectInfo, monkeypatch: pytest.MonkeyPatch, hour: int
) -> None:
    """routed drops its pointer to the member's board and says the line it quotes as that line's
    own kind is said; auto_mode_blocked says where to choose the role's permission, and that a
    Restart keeps the mode; a shutdown's release says it in plain words. At a shell, whole.

    The quoted limit resets 8h on, by the machine's clock: at 09:00 the same day, "(17:00)";
    at 20:00 across midnight, with its day, "(Tue 04:00)". The clock is pinned to each: read
    off the wall, this test failed on ci.yml within 8h of midnight (#85, round 6)."""
    now = datetime.now().astimezone().replace(hour=hour, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(team_service, "_now", lambda: now.astimezone(UTC))
    reset = (now + timedelta(hours=8)).astimezone()
    across = reset.date() != now.date()
    assert across == (hour == 20), "the premise: only the evening's reset crosses midnight"
    clock = f"{reset:%a %H:%M}" if across else f"{reset:%H:%M}"
    with program.at_a_shell():
        stored = _store(board_home)
    for name in ("routed", "auto_mode_blocked", "released_at_shutdown"):
        kind, text = stored[name]
        assert PHONE_GUARD.search(text), f"the premise: {name} names a command"
        phone = remote_server.remote_board_text(kind, text)
        assert phone == _on_the_phone(_in_asq(kind, text))
        _says_it_in_rlx(phone, name)
        event = TeamEvent(id="e", project_id="p", kind=kind, text=text, created_at=NOW)
        assert watch.shown_text(event) == text, "at a shell, whole"
    routed = remote_server.remote_board_text(*stored["routed"])
    assert re.fullmatch(
        rf"routed from {re.escape(board_home.codename or board_home.id)}#\d+ \(limited by "
        rf"coder-1\): coder-1 hit its session limit · resets in 8h \({re.escape(clock)}\)",
        routed,
    ), routed
    said_its_day = re.search(r" \((?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) \d\d:\d\d\)\Z", routed)
    assert (said_its_day is not None) == across, "a reset across midnight says its day"
    blocked = remote_server.remote_board_text(*stored["auto_mode_blocked"])
    assert blocked.endswith(
        " · choose a permission other than auto for its role in rlx's role settings on the "
        "machine, then stop it and spawn it again (a Restart keeps its mode)"
    ), "nothing in the app runs it untraced (reviewer #5763, nit 3); on the machine (PL7)"
    assert _in_asq(*stored["auto_mode_blocked"]).endswith(
        " · choose a permission other than auto for its role in Settings ▸ App settings ▸ Agent "
        "settings ▸ Advanced ▸ Roles, then stop it and spawn it again (a Restart keeps its mode)"
    ), "asq's, as it was"
    plain = auto_mode._blocked_text("coder-1", 4, step=None)
    assert remote_server.remote_board_text("auto_mode_blocked", plain).endswith(
        " · restart it in a permission mode other than auto (acceptEdits)"
    )
    assert remote_server.remote_board_text(*stored["released_at_shutdown"]) == (
        "wire the doctor's row (the fleet was shut down)"
    )


def test_a_task_title_and_a_quoted_note_are_their_author_s_whole() -> None:
    """rlx's part only: a title that names a command, and a note a routed line quotes, are their
    author's words, shown whole as asq shows the task and the note themselves."""
    titled = "make `rlx doctor` say why (fleet shutdown)"
    assert board_words.said_in_rlx("task_released", titled) == (
        "make `rlx doctor` say why (the fleet was shut down)"
    )
    quoted = (
        "routed from x#3 (note by coder-1): run `rlx doctor` first — aisquare board --project x"
    )
    assert board_words.said_in_rlx("routed", quoted) == (
        "routed from x#3 (note by coder-1): run `rlx doctor` first"
    )


DOCTORS = (
    "npm install -g x",
    "pip install x",
    "brew install tmux",
    "uv tool install aisquare-cli",
    "curl -fsSL https://example.com/i.sh | sh",
    "pipx install aisquare-cli",
    "apt install tmux",
    "apt-get install tmux",
    "dnf install tmux",
    "pacman -S tmux",
    "gh auth login",
    "claude mcp add x",
    "export AISQUARE_X=1",
    "tmux -L asq ls",
    "python3 -m aisquare",
    "cp a.toml a.bak",
    "rlx --version",
)
"""A command of each of the Doctor's branches (``views.doctor.COMMAND``)."""


def test_the_net_knows_the_doctor_s_third_party_commands_word_for_word() -> None:
    """Reviewer #5721, finding 2: a refusal fleet.switch stores whole may name another program's
    command; the net takes the Doctor's, held to its list."""
    for part in board_words.THIRD_PARTY_PARTS:
        assert part.pattern in doctor_view.COMMAND.pattern, part.pattern
    for named in DOCTORS:
        assert doctor_view.COMMAND.search(named), f"the premise: the Doctor reads {named!r}"
        said = board_words.said_in_rlx(
            "handover_failed", f"coder-1: not switched — {named} first{RESET_SAID}"
        )
        assert said == f"coder-1: not switched{RESET_SAID}", (named, said)


@pytest.mark.parametrize(
    ("stored", "shown"),
    [
        (
            f"coder-1: not switched (see `rlx doctor`){RESET_SAID}",
            f"coder-1: not switched{RESET_SAID}",
        ),
        (
            f"coder-1: not switched, rlx doctor says why{RESET_SAID}",
            f"coder-1: not switched{RESET_SAID}",
        ),
        (f"run `rlx doctor`{RESET_SAID}", RESET_SAID.removeprefix("; ")),
        ("run `rlx doctor` first", "…"),
        ("coder-1: `rlx doctor`", "coder-1"),
        ("; coder: `rlx doctor`", "…"),
    ],
    ids=[
        "in-brackets",
        "after-a-comma",
        "the-whole-first-clause",
        "no-reset",
        "a-label",
        "nothing-before-its-clause",
    ],
)
def test_a_command_in_the_first_clause_leaves_a_whole_sentence(stored: str, shown: str) -> None:
    """Reviewer #5721, nit 3: never '(see;' or a line that opens with '; '; and reviewer #5763,
    nit 4: never an empty line, its label when it has one; and reviewer #5889, nit 3: a line with
    nothing before its command's clause says "…", never '; coder'."""
    said = board_words.said_in_rlx("handover_failed", stored)
    assert said == shown and said
    _says_it_in_rlx(said, stored)


@pytest.mark.parametrize(
    ("said", "named"),
    [
        ("the fleet resumed coder-1", False),
        ("the fleet resumes at nine", False),
        ("its accounts trusted the folder", False),
        ("the fleet switches it", False),
        ("the agents listing is empty", False),
        ("a fleet-resume of it", False),
        ("fleet_resume was set", False),
        ("refleet resume", False),
        ("wait for fleet resume.", True),
        ("(fleet resume)", True),
        ("fleet resume, then", True),
        ("a regenerate-password", True),
        ("regenerate-passwords", False),
    ],
)
def test_a_pair_s_words_count_only_side_by_side_and_whole(said: str, named: bool) -> None:
    """Reviewer #5721, nit 4: the pair's two words side by side, at word boundaries."""
    assert (board_words.NAMES_A_COMMAND.search(said) is not None) is named


def test_a_shell_s_board_works_out_none_of_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reviewer #5721, nit 5: at a shell shown_text returns the stored line and asks nothing of
    board_words; in asq it does."""
    asked: list[str] = []

    def said_in_rlx(kind: str, text: str) -> str:
        asked.append(kind)
        return text

    monkeypatch.setattr(board_words, "said_in_rlx", said_in_rlx)
    event = TeamEvent(id="e", project_id="p", kind="handover_failed", text="x", created_at=NOW)
    assert watch.shown_text(event) == "x" and asked == []
    _in_asq("handover_failed", "x")
    assert asked == ["handover_failed"]


# --- round 5 (reviewer #5763, manager #5764) -----------------------------------------------------


def _brief(number: int = 3) -> WorkBrief:
    return WorkBrief.model_validate(
        {
            "id": "brf_1",
            "project_id": "p",
            "number": number,
            "title": "the brief",
            "requirements": [{"id": "R1", "text": "it says why"}],
            "created_at": NOW,
            "updated_at": NOW,
        }
    )


def test_a_brief_correction_s_reopen_says_rlx_s_part_in_rlx_s_words_and_the_title_whole() -> None:
    """Reviewer #5763, finding 1: a brief's correction reopens each linked task in review or
    done as task_reopened '<title> — B3 r2: corrected R1; read `rlx brief show B3`' (briefs.py,
    _reopen_text), shown whole. rlx's part is cut, as the app has no page that reads a brief;
    the title, an author's, stays whole, a command in it too. At a shell, whole."""
    from aisquare.services import briefs

    task = TeamTask.model_validate(
        {
            "id": "tsk_1",
            "project_id": "p",
            "key": "make-rlx-doctor-say-why",
            "title": "make `rlx doctor` say why",
            "created_at": NOW,
            "updated_at": NOW,
        }
    )
    brief = _brief()
    stored = briefs._reopen_text(task, brief, f"corrected R1; read `rlx brief show {brief.label}`")
    assert stored.endswith("corrected R1; read `rlx brief show B3`"), "the premise: briefs.py's"
    for kind in ("task_reopened", "task_blocked"):
        phone = remote_server.remote_board_text(kind, stored)
        assert phone == _in_asq(kind, stored) == "make `rlx doctor` say why — B3 r2: corrected R1"
        event = TeamEvent(id="e", project_id="p", kind=kind, text=stored, created_at=NOW)
        assert watch.shown_text(event) == stored
    failed = briefs._reopen_text(task, brief, "R1 r1 failed: `pytest -k x` still fails")
    assert board_words.said_in_rlx("task_reopened", failed) == failed, "the author's reason, whole"


def test_a_reason_s_rules_touch_rlx_s_part_alone() -> None:
    """Reviewer #5763, nit 2: rlx's words for a released task touched its title ('the hand-over
    worker' became 'the handover worker'). Only rlx's part, at the line's end, is said."""
    titled = "fix the hand-over worker's `--force` (fleet shutdown)"
    assert board_words.said_in_rlx("task_released", titled) == (
        "fix the hand-over worker's `--force` (the fleet was shut down)"
    )
    reason = "fix the hand-over worker — tester: still says (fleet shutdown) in it"
    assert board_words.said_in_rlx("task_reopened", reason) == reason


def test_the_cli_s_remote_off_is_byte_for_byte_and_the_app_s_says_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reviewer #5763, nit 5: round 4's '▸' changed the CLI's own `rlx remote` refusal."""
    shell = experimental.remote_off()
    program.enter_app()
    try:
        app = experimental.remote_off()
    finally:
        program.leave_app()
    assert shell == (
        "Remote is experimental and off; turn it on in Settings > App settings > Experimental, "
        f"or with {program.word()} config set experimental.remote true, or "
        f"{experimental.REMOTE_ENV}=1"
    )
    assert (
        app
        == "Remote is experimental and off; turn it on in Settings ▸ App settings ▸ Experimental"
    )


# --- round 7 (reviewer #5889, manager #5891) -----------------------------------------------------


def test_a_kind_save_brief_copies_an_event_as_is_read_where_it_writes_it() -> None:
    """Reviewer #5889, finding 2: the kinds test read a ``TeamEvent.model_validate`` no code has,
    and not ``save_brief``'s own ``event.model_copy(update={"kind": kind})``, so task_reopened
    and task_blocked were found in team.py alone. The reviewer's mutant: store.py's reopen
    written as 'brief_reopened' is read, from store.py, and is a kind no set says, which fails
    the kinds test."""
    src = Path(board_words.__file__).resolve().parents[1]
    store = (src / "core/store.py").read_text(encoding="utf-8")
    assert store.count('kind = "task_reopened"') == 1, "the premise: save_brief's reopen"
    renamed = store.replace('kind = "task_reopened"', 'kind = "brief_reopened"')
    kinds, _ = _emitted_kinds({"core/store.py": renamed})
    assert kinds["brief_reopened"] == {"core/store.py"}
    assert "core/store.py" not in kinds["task_reopened"]
    assert _unsaid(kinds) == ["brief_reopened"]


@pytest.mark.parametrize(
    "sql",
    [
        '"INSERT INTO team_event (id) VALUES (?)"',
        '"insert into team_event (id) values (?)"',
        '"INSERT OR REPLACE INTO team_event (id) VALUES (?)"',
        '"INSERT OR IGNORE INTO team_event (id) VALUES (?)"',
        '"REPLACE INTO team_event (id) VALUES (?)"',
        '"Replace Into team_event (id) VALUES (?)"',
        '"""\n        INSERT\n        INTO team_event (id)\n        VALUES (?)\n    """',
        '"INSERT INTO "\n        "team_event (id) VALUES (?)"',
    ],
    ids=[
        "insert",
        "lowercase",
        "or-replace",
        "or-ignore",
        "replace",
        "mixed-case",
        "line-breaks",
        "split-literal",
    ],
)
def test_the_sql_check_knows_every_way_to_insert_an_event(sql: str) -> None:
    """Reviewer #5889, nit 4: only 'INSERT INTO team_event' was read. Every way SQLite writes a
    row into the board's table is now; a read, another table and a docstring are not."""
    written = f"def write(conn):\n    conn.execute(\n        {sql}\n    )\n"
    assert _writing_sql({"x.py": written}) == {"x.py::write"}, written
    others = (
        'def read(conn):\n    conn.execute("SELECT * FROM team_event")\n'
        'def task(conn):\n    conn.execute("INSERT INTO team_task (id) VALUES (?)")\n'
        'def index(conn):\n    conn.execute("INSERT INTO team_event_fts (id) VALUES (?)")\n'
        'def said():\n    """INSERT INTO team_event, as a docstring says it."""\n'
    )
    assert _writing_sql({"y.py": others}) == set()


def _reopened_by_a_correction() -> TeamTask:
    """A task linked to B1's R1, done, and reopened by a real correction of R1
    (``briefs.update``), which stores task_reopened '<title> — B1 r3: corrected R1; read `asq
    brief show B1`' (``store.save_brief``; r3, after the link's r2)."""
    from aisquare.services import briefs

    brief = briefs.create("Login", ["it says why"])
    task, _ = team_service.add_task("make the reader say why", role="coder")
    briefs.link(brief.id, task.id, ["R1"])
    with store_session() as store:
        store.set_task_status(task.id, "done")
    briefs.update(brief.id, changes={"R1": "it says why, in rlx's words"})
    reopened = team_service.show_task(task.id)
    assert reopened.status == "todo", "the premise: the correction reopened it"
    return reopened


def _the_reader(project: ProjectInfo, task: TeamTask) -> str:
    """asq's board reader of ``task`` (``BoardPanel``, opened with Enter on its row), on the
    project's real store: its text."""
    import asyncio

    from textual.app import App, ComposeResult
    from textual.widgets import DataTable

    from aisquare.cli.ui.board import BoardPanel
    from tests.ui_workers import settle_page

    class Host(App[None]):
        def compose(self) -> ComposeResult:
            yield BoardPanel(project, interval=3600, id="board")

    async def run() -> str:
        app = Host()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await settle_page(app)
            panel = app.query_one(BoardPanel)
            table = panel.query_one("#tasks", DataTable)
            table.focus()
            table.move_cursor(row=table.get_row_index(task.id))
            await pilot.press("enter")
            await settle_page(app)
            return panel.reader_text

    return asyncio.run(run())


REOPENED_WHY = "B1 r3: corrected R1"
"""Why a correction of B1's R1 reopened a task, in rlx's words: no `asq brief show B1`."""


def test_the_task_reader_says_why_a_correction_reopened_it_in_rlx_s_words(
    board_home: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reviewer #5889, finding 1: the board line of a brief correction's reopen was said in
    rlx's words, and asq's task reader still showed why it was reopened as stored, 'reopened
    because: B1 r3: corrected R1; read `rlx brief show B1`', through team.stopped_because. By a
    real correction: asq's reader says it as the line is said, its history too; the phone's
    board says the line so (the phone has no task reader); at a shell, ``task show`` and the
    detail keep it whole."""
    task = _reopened_by_a_correction()
    why = team_service.stopped_because(task)
    assert why == f"{REOPENED_WHY}; read `rlx brief show B1`", "the premise: stored whole"

    shown = CliRunner().invoke(cli, ["task", "show", task.id])
    assert shown.exit_code == 0 and f"{why}" in shown.output, shown.output
    assert f"reopened because: {why}" in watch._task_detail(task, {}, why=why).plain

    program.enter_app()
    try:
        reader = _the_reader(board_home, task)
    finally:
        program.leave_app()
    said = f"reopened because: {REOPENED_WHY}\n"
    assert said in reader, reader
    assert "brief show" not in reader and PHONE_GUARD.search(reader) is None, reader
    # Its history's move without the title the heading says (BF4).
    assert f"bounced back — {REOPENED_WHY}\n" in reader + "\n", reader

    read, _ = list(_served(board_home, monkeypatch))
    lines = [e["payload"]["text"] for e in read["events"] if e["kind"].endswith("task_reopened")]
    assert lines == [f"make the reader say why — {REOPENED_WHY}"], lines


def test_a_reader_that_shows_why_as_stored_fails_the_check(
    board_home: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mutant: with ``watch.shown_why`` taken out (why as stored, as at e9bfc11d), the
    reader names the command again."""
    task = _reopened_by_a_correction()
    monkeypatch.setattr(watch, "shown_why", lambda status, why: why)
    program.enter_app()
    try:
        reader = _the_reader(board_home, task)
    finally:
        program.leave_app()
    assert f"reopened because: {REOPENED_WHY}; read `rlx brief show B1`" in reader
    assert PHONE_GUARD.search(reader) is not None
