"""The phone page names no command, whichever process serves it (R13; tester #4949 on #26).

The phone is a person's page. ``read_only_reason`` went through ``prog.shell_advice``, which
keeps a command wherever no rlx app is up in the process: the rlx service (#588: Remote with no
rlx window open) and ``rlx remote serve`` told a phone "on the machine run `rlx remote
allow-write on`", where asq's own Remote did not. So did every shared service's refusal a phone
is relayed (a ``NotAdded``'s ``rlx project onboard``). Now:

- every request and socket the Remote answers is built inside ``prog.for_the_phone()``
  (its gate, ``_TokenGate``), so a shared message says rlx's way there, as in asq, whichever
  process serves it;
- the Remote's own sentences ask no process and spell no command: only the machine's own lines
  do (:data:`MACHINE_SIDE`), and no refusal a phone is sent reaches one;
- every sentence the Remote's modules hold is swept with the phone page's guard, both ways.

The machine's own lines keep their commands: ``remote serve``'s stderr, the server's log.
"""

from __future__ import annotations

import ast
import asyncio
import contextvars
import dataclasses
import functools
import importlib
import inspect
import logging
import socket
import sys
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest
from starlette.testclient import TestClient

from aisquare.core import program
from aisquare.models import ProjectInfo
from aisquare.services import project as project_service
from aisquare.services import remote_push, remote_server
from aisquare.services.remote_server import REMOTE_CONTROL, Runtime, build_app, live_writes
from tests.remote_kit_helpers import PASSWORD, base, make_client, make_runtime, unlock
from tests.test_asq_names_no_command import PHONE_GUARD
from tests.test_shell_advice import STORED, _spells, _unread

SERVICES = Path(remote_server.__file__).parent
REMOTE_MODULES = sorted(SERVICES.glob("remote_*.py"))
"""The Remote's modules: everything a phone is sent is said in one of them, or relayed."""

WAYS = ("service", "asq")
"""Who serves the phone: a process with no rlx app up (the rlx service, ``remote serve``), or
asq's own Remote, where the app is up (``program.enter_app``)."""


@pytest.fixture(params=WAYS)
def way(request: pytest.FixtureRequest) -> Iterator[str]:
    """Each way in turn; asq's enters the app here as asq does at its first event."""
    if request.param == "asq":
        program.enter_app()
    try:
        yield request.param
    finally:
        program.leave_app()


def _says_no_command(said: str) -> None:
    found = PHONE_GUARD.search(said)
    assert found is None, f"{found.group(0)!r} in {said!r}"


# --- the writes-off sentence, from a server started each way ---------------------------------


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def test_the_status_and_a_403_read_only_name_no_command_from_the_service_and_from_asq(
    way: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The acceptance of #77: a real server, started as the rlx service's controller and asq's R
    panel both start it (``start_remote_server``), answers a phone on loopback. ``GET
    api/remote``'s ``read_only_reason`` and a write's 403 ``read_only`` are one sentence, which
    says where in rlx writes are turned on and names no command, whether or not an rlx app is up
    in the serving process. At rc it said "on the machine run `rlx remote allow-write on`" from
    the service's process."""
    monkeypatch.setattr(remote_server, "_runtime", None)
    monkeypatch.setattr(remote_server, "_server", None)
    state = remote_server.runtime()
    state._state.password = PASSWORD
    state._save_state()
    assert state.allow_write is False, "writes are off by default"
    port = _free_port()
    info = remote_server.start_remote_server(port=port)
    try:
        url = info.url_local.rstrip("/")
        origin = {"origin": f"http://127.0.0.1:{port}"}
        with httpx.Client(trust_env=False, headers=origin, timeout=30) as phone:
            assert phone.post(f"{url}/api/unlock", json={"password": PASSWORD}).status_code == 200
            status = phone.get(f"{url}/api/remote").json()
            refused = phone.post(f"{url}/api/note", json={"text": "hi"})
    finally:
        remote_server.stop_remote_server()
    said = status["read_only_reason"]
    assert refused.status_code == 403, refused.text
    assert refused.json() == {"error": "read_only", "message": said}, "one sentence, both places"
    _says_no_command(said)
    assert said == (
        f"writes are off — turn on Allow write actions in {REMOTE_CONTROL}, on the machine"
    ), way
    assert REMOTE_CONTROL == "rlx's Settings > Remote control"


def test_the_guard_catches_what_the_service_told_the_phone_before() -> None:
    """What the phone of the rlx service and of ``remote serve`` was told at rc 11426e9f."""
    for word in ("rlx", "aisquare"):
        before = (
            f"writes are off — on the machine run `{word} remote allow-write on`, or switch "
            "Allow write actions in the R panel"
        )
        assert PHONE_GUARD.search(before), before


# --- what a phone is relayed from a shared service ------------------------------------------


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home of the test's own, ``Path.home()`` and ``~`` alike."""
    home = (tmp_path / "home").resolve()
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return home


def _writes_on(runtime: Runtime, tmp_path: Path) -> TestClient:
    """A phone with writes on, over the real project services and store."""
    app = build_app(
        runtime, sources=remote_server.live_sources(), writes=live_writes(), dist_dir=tmp_path
    )
    client = make_client(app)
    unlock(client, runtime)
    runtime.set_allow_write(True)
    return client


def test_a_shared_refusal_the_phone_is_relayed_says_rlx_s_way_from_the_service_too(
    way: str, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``NotAdded`` is the project service's, said by ``asq note`` at a shell with the command
    that adds the project (``prog.shell_advice``). The phone is relayed it as 409 ``not_added``:
    from the service's process it named ``rlx project onboard <root>``, from asq's it did not.
    The gate answers inside ``prog.for_the_phone()`` now, so both say asq's words; the CLI's are
    as they were (:func:`test_the_cli_s_own_lines_keep_their_commands`)."""
    work = home / "code" / "unadded"
    (work / ".git").mkdir(parents=True)
    monkeypatch.chdir(work)
    runtime = make_runtime()
    client = _writes_on(runtime, tmp_path)

    refused = client.post(f"{base(runtime)}/api/note", json={"text": "hi"})

    assert (refused.status_code, refused.json()["error"]) == (409, "not_added"), refused.text
    said = refused.json()["message"]
    _says_no_command(said)
    assert said.endswith("is not one of your projects — add it first"), said
    assert project_service.list_projects(all=True) == [], "nothing was written"


# --- the switch itself ------------------------------------------------------------------------


SHELL, ASQ = "run `rlx fleet resume`", "Resume in rlx"


def _advice() -> str:
    return program.shell_advice(SHELL, app=ASQ)


def test_for_the_phone_says_rlx_s_way_inside_and_the_shell_s_outside() -> None:
    assert _advice() == SHELL
    with program.for_the_phone():
        assert program.in_app() is True
        assert _advice() == ASQ
        assert program.detail_advice(SHELL) == ""
        with program.at_a_shell():  # the doctor's fixes, built for the manager to run
            assert _advice() == SHELL
    assert _advice() == SHELL and program.in_app() is False


def test_for_the_phone_follows_the_request_into_the_threads_it_hands_work_to() -> None:
    """The server hands a request's work to threads two ways: ``asyncio.to_thread`` (reads,
    revokes, audits) and the write pool, through ``contextvars.copy_context`` (its
    ``_remote_write``). Both build in the phone's words; the thread's next task does not."""

    async def handled() -> list[str]:
        with program.for_the_phone():
            said = [await asyncio.to_thread(_advice)]
            context = contextvars.copy_context()
            with ThreadPoolExecutor(max_workers=1) as pool:
                said.append(await asyncio.get_running_loop().run_in_executor(
                    pool, context.run, _advice
                ))  # fmt: skip
                said.append(pool.submit(_advice).result(timeout=10))
        said.append(await asyncio.to_thread(_advice))
        return said

    assert asyncio.run(handled()) == [ASQ, ASQ, SHELL, SHELL]


def test_the_gate_answers_every_request_inside_for_the_phone(
    runtime: Runtime, tmp_path: Path
) -> None:
    """What a route builds, on the service's process (no app up), says asq's way: a read the
    gate let through, and a refusal of its own (here, its 401)."""
    seen: list[bool] = []

    def projects() -> list[dict[str, object]]:
        seen.append(program.in_app())
        return []

    sources = dataclasses.replace(remote_server.live_sources(), projects=projects)
    client = make_client(build_app(runtime, sources=sources, dist_dir=tmp_path))
    assert client.get(f"{base(runtime)}/api/projects").status_code == 401
    unlock(client, runtime)
    assert client.get(f"{base(runtime)}/api/projects").json() == []
    assert seen == [True]
    assert program.in_app() is False, "never past the request"


@pytest.fixture
def runtime() -> Runtime:
    return make_runtime()


def test_the_cli_s_own_lines_keep_their_commands(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The machine's own lines are built outside a phone's request, and keep their commands at
    a shell (the suite's hints say ``rlx``, conftest's ``hints_print_rlx``): ``remote serve``'s
    stderr (a second Remote, who serves), a shared refusal at the CLI, and the log's repair line
    for Web Push, which a phone is told in rlx's words."""
    assert "`rlx remote serve` in another shell" in remote_server.remote_already_on()
    assert remote_server.served_by()["serve"] == "`rlx remote serve`"
    project = ProjectInfo(id="p1", root=Path("/work/api"))
    assert "add it first: rlx project onboard" in str(project_service.NotAdded(project))
    with program.for_the_phone():
        assert str(project_service.NotAdded(project)).endswith("add it first")
    monkeypatch.setattr(remote_push, "_push_said", set())
    monkeypatch.setitem(sys.modules, "cryptography", None)  # found as none: a damaged install
    with caplog.at_level(logging.WARNING, logger=remote_push.log.name):
        for _ in range(3):
            assert remote_push.push_crypto_missing() == remote_push.PUSH_MISSING
    logged = [r.getMessage() for r in caplog.records if "cryptography" in r.getMessage()]
    assert logged == [f"remote: {remote_push.PUSH_INSTALL_HINT}"], "once, with its command"
    assert remote_server.remote_install_hint() in logged[0]
    _says_no_command(remote_push.PUSH_MISSING)


# --- the lanes the lifespan starts: threads of their own (reviewer #4996, round 2) -----------


def _until(check: Callable[[], bool], seconds: float = 20.0) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, "it never happened"
        time.sleep(0.01)


@pytest.fixture
def at_the_trust_question(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """coder-1 of project alpha, its pane at Claude Code's folder-trust question, as
    ``tests/test_remote_needs.py``'s hub case sets it up: the needs scan reads it from the
    real fleet listing (``fleet.trust_prompt_detail``, whose way out is ``shell_advice``'s
    ``accounts trust`` at a shell). Alpha's root."""
    from datetime import UTC, datetime, timedelta

    from aisquare.core.store import store_session
    from aisquare.models import FleetAgent, TeamSession
    from aisquare.services import fleet as fleet_service
    from tests.test_remote_needs import FakeTmux, _rooted

    now = datetime.now(UTC)
    hub = _rooted(tmp_path / "hub")
    monkeypatch.setenv("AISQUARE_TEAM_HUB", str(hub.root))
    with store_session() as store:
        alpha = store.onboard_project(_rooted(tmp_path / "alpha"))
        store.ensure_project(hub)
        store.upsert_session(
            TeamSession(
                id="ses_coder-1", project_id=hub.id, role="coder", label="coder-1",
                started_at=now - timedelta(hours=1), last_seen_at=now - timedelta(hours=1),
                state="waiting",
            )
        )  # fmt: skip
        store.upsert_fleet_agent(
            FleetAgent(
                id="agt_coder-1", project_id=alpha.id, label="coder-1", role="coder",
                pane_id="%2", session_id="ses_coder-1", cwd=alpha.root,
                created_at=now - timedelta(minutes=1),
            )
        )  # fmt: skip
    tmux = FakeTmux()
    fixture = Path(__file__).parent / "fixtures" / "claude_code" / "trust_prompt_2.1.299.txt"
    tmux.screen = fixture.read_text(encoding="utf-8").splitlines()
    monkeypatch.setattr(fleet_service, "server_for", lambda socket, config=None: tmux)
    return alpha.root


def _trust_card(items: list[Any]) -> Any:
    cards = [item for item in items if "waiting for folder trust" in item.reason]
    assert len(cards) == 1, items
    return cards[0]


def test_the_trust_card_the_service_s_watcher_scans_names_no_command(
    at_the_trust_question: Path, runtime: Runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The acceptance of round 2: the lifespan on, the service's way (no app up), the needs
    watcher's own thread (``asq-remote-needs``) scans for a page that is open, and the card of
    an agent at the folder-trust question says how in the phone's words. Its thread started
    with a context of its own, so at e08550f0 it said "approve it once, or `rlx accounts
    trust …`" (reviewer #4996)."""
    from aisquare.services import fleet as fleet_service
    from aisquare.services import remote_needs

    monkeypatch.setattr(remote_needs, "NEEDS_SCAN_SECONDS", 0.05)
    app = build_app(runtime, sources=remote_server.live_sources(), dist_dir=tmp_path)
    with make_client(app) as client:  # the lifespan: the watcher and the push sender start
        assert unlock(client, runtime).status_code == 200
        (device,) = runtime.device_ids()
        app.kit.kit_socket_opened(device, lambda code: None)  # a page hears the scans
        watcher = app.kit.lane_state["needs"]
        assert watcher.needs_watching(), "the lifespan's thread scans"
        _until(lambda: any("folder trust" in i.reason for i in watcher.needs_items_now()))
        card = _trust_card(watcher.needs_items_now())
        frames = dict(remote_needs.needs_ws_frames(app.kit))
    assert program.in_app() is False, "the service's process: no app up"
    for said in (card.excerpt, card.detail["text"], json_text(frames["needs_you"])):
        _says_no_command(said)
    with program.for_the_phone():
        assert card.detail["text"] == fleet_service.trust_prompt_detail(at_the_trust_question)
    assert card.detail["text"].endswith("approve it once in the agent's pane")
    shell = fleet_service.trust_prompt_detail(at_the_trust_question)
    assert PHONE_GUARD.search(shell), f"the guard catches what the card said before: {shell}"


def json_text(payload: object) -> str:
    import json

    return json.dumps(payload, ensure_ascii=False)


def test_the_scan_after_a_quick_answer_builds_its_cards_for_the_phone(
    at_the_trust_question: Path, runtime: Runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rescan a quick answer arms runs on a ``threading.Timer`` of its own, which no
    request's context reaches either."""
    from aisquare.services import remote_needs

    monkeypatch.setattr(remote_needs, "NEEDS_RESCAN_AFTER_ANSWER", 0.01)
    app = build_app(runtime, sources=remote_server.live_sources(), dist_dir=tmp_path)
    watcher = remote_needs.RemoteNeedsWatcher(app.kit, sources=remote_needs.live_needs_sources)
    told = watcher._scans_told
    watcher.needs_rescan_soon()
    _until(lambda: watcher._scans_told > told)
    said = _trust_card(watcher.needs_items_now()).detail["text"]
    _says_no_command(said)
    assert said.endswith("approve it once in the agent's pane"), said


def test_the_push_sender_s_thread_builds_for_the_phone(
    runtime: Runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sender's thread (``asq-remote-push``), which the lifespan starts, works for the
    phone: what it pushes is the phone's."""
    seen: list[bool] = []

    def run_due(self: remote_push.RemotePushSender) -> float:
        seen.append(program.in_app())
        return 60.0

    monkeypatch.setattr(remote_push.RemotePushSender, "push_run_due", run_due)
    app = build_app(runtime, sources=remote_server.live_sources(), dist_dir=tmp_path)
    with make_client(app):
        _until(lambda: bool(seen))
    assert seen[0] is True and program.in_app() is False


THREADS: dict[str, str] = {
    "remote_server.py::_Server.__init__": (
        "uvicorn's: every request and socket it serves is answered inside the gate's scope"
    ),
    "remote_server.py::stop_remote_server": (
        "lets the home go once a stopped server winds down: says nothing to a phone"
    ),
    "remote_server.py::_schedule_flush": "writes the phones' last-seen to remote.json",
}
"""The threads of the Remote's modules that are not a phone's lane, and why."""


def _threads() -> Iterator[tuple[str, bool]]:
    """``(module::qualname, wrapped)`` for each ``threading.Thread`` and ``Timer`` the Remote's
    modules start: ``wrapped`` when what it runs is ``prog.phone_lane(...)``."""
    for path in REMOTE_MODULES:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        yield from _thread_sites(tree, path.name, [])


def _thread_sites(node: ast.AST, module: str, scope: list[str]) -> Iterator[tuple[str, bool]]:
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        scope = [*scope, node.name]
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in ("Thread", "Timer")
        and getattr(node.func.value, "id", None) == "threading"
    ):
        runs = [kw.value for kw in node.keywords if kw.arg in ("target", "function")]
        if node.func.attr == "Timer" and len(node.args) > 1:
            runs.append(node.args[1])
        wrapped = bool(runs) and all(
            isinstance(run, ast.Call) and _callee(run) == "phone_lane" for run in runs
        )
        yield f"{module}::{'.'.join(scope)}", wrapped
    for child in ast.iter_child_nodes(node):
        yield from _thread_sites(child, module, scope)


def test_every_thread_the_remote_starts_works_for_the_phone_or_is_named() -> None:
    """Widening the sweep to every module that builds a phone's cards, read the other way: a
    card is made of shared services' text (the fleet's trust detail, a store's refusal), which
    says the shell's or rlx's way by the context it is built in. So every place the Remote
    builds outside a request, each thread it starts, runs inside ``prog.for_the_phone``
    (``prog.phone_lane``), or is named here with why it says nothing to a phone. The gate
    covers every request and socket, and the threads they hand work to carry its context."""
    sites = list(_threads())
    unwrapped = sorted({where for where, wrapped in sites if not wrapped})
    assert unwrapped == sorted(THREADS)
    lanes = sorted({where for where, wrapped in sites if wrapped})
    assert lanes == [
        "remote_needs.py::RemoteNeedsWatcher.needs_rescan_soon",
        "remote_needs.py::RemoteNeedsWatcher.start_watching",
        "remote_push.py::RemotePushSender.push_begin",
        "remote_push.py::_push_in_background",
    ]


def test_phone_lane_runs_its_target_for_the_phone_and_leaves_the_thread_as_it_was() -> None:
    said: list[str] = []

    def target() -> None:
        said.append(_advice())

    lane = program.phone_lane(target)
    assert inspect.unwrap(lane) is target, "a thread's function is matched by what it runs"
    thread = threading.Thread(target=lane)
    thread.start()
    thread.join(10)
    plain = threading.Thread(target=lambda: said.append(_advice()))
    plain.start()
    plain.join(10)
    assert said == [ASQ, SHELL]


# --- the machine's log lines, met answering a phone (reviewer #4996, round 2) ------------------


def test_a_request_s_needs_scan_logs_a_damaged_store_with_its_recovery(
    runtime: Runtime, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A page's ``GET api/needs`` scans for the request (inside the gate's scope) and meets a
    store that cannot be opened: the phone is refused in its words, and the machine's log says
    the CLI's sentence, its file and its recovery command (``damaged_store_message`` built at
    a shell). At e08550f0 the log line lost the recovery (322 characters to 121)."""
    from aisquare.core.paths import db_path
    from aisquare.core.store import damaged_store_recovery
    from aisquare.services import remote_needs

    db_path().parent.mkdir(parents=True, exist_ok=True)
    db_path().write_bytes(b"this is not a database\n" * 256)
    client = make_client(
        build_app(runtime, sources=remote_server.live_sources(), dist_dir=tmp_path)
    )
    unlock(client, runtime)
    caplog.set_level(logging.WARNING, logger=remote_needs.__name__)
    client.get(f"{base(runtime)}/api/needs")
    said = [r.getMessage() for r in caplog.records if "cannot be opened" in r.getMessage()]
    assert len(said) == 1, [r.getMessage() for r in caplog.records]
    assert str(db_path()) in said[0] and damaged_store_recovery() in said[0], said[0]
    assert PHONE_GUARD.search(said[0]), "the machine's log keeps its command"


def test_a_write_that_fails_on_a_damaged_store_logs_its_recovery(
    runtime: Runtime, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A write's own failure, logged by the write route inside the gate's scope: the store's
    sentence with its recovery, at a shell (``remote_server._machine_said``)."""
    from aisquare.core.paths import db_path
    from aisquare.core.store import StoreUnopenable, damaged_store_message, store_recovery

    def broken(body: dict[str, Any]) -> tuple[dict[str, object], str]:
        raise StoreUnopenable("file is not a database")

    writes = remote_server.Writes({name: broken for name in remote_server.write_endpoint_names()})
    client = make_client(build_app(runtime, writes=writes, dist_dir=tmp_path))
    unlock(client, runtime)
    runtime.set_allow_write(True)
    caplog.set_level(logging.WARNING, logger=remote_server.__name__)
    refused = client.post(f"{base(runtime)}/api/note", json={"text": "hi"})
    assert refused.json() == {"error": "write_failed", "message": "file is not a database"}
    said = [r.getMessage() for r in caplog.records if r.getMessage().startswith("remote: write")]
    exc = StoreUnopenable("file is not a database")
    assert said == [f"remote: write note failed: {damaged_store_message(exc)}"]
    assert str(db_path()) in said[0] and store_recovery(exc) in said[0], said[0]


# --- the sweep: every sentence of the Remote's own ---------------------------------------------


ADVICE = frozenset({"shell_advice", "detail_advice", "in_app"})
"""What asks which process runs (``core.program``): a phone's sentence must never."""

MACHINE_SIDE: dict[str, str] = {
    "remote_server.py::_remote_dependency_error": (
        "a damaged install's refusal to start, said where Remote was started"
    ),
    "remote_server.py::_remote_quit_now": "`remote serve`'s stderr when a Ctrl-C ends it",
    "remote_server.py::_remote_serve_off": (
        "`remote serve`'s stderr when its auto-off could not turn Remote off"
    ),
    "remote_server.py::_remote_uv_tool_hint": "the install line remote_install_hint returns",
    "remote_server.py::_unlock_lockout_alert": (
        "the log's line when the unlock budget is spent; a phone is pushed lockout_alert()"
    ),
    "remote_server.py::build_remote_app": "a damaged install's raise, before anything is served",
    "remote_server.py::page_dist_remedy": (
        "a page refusal's way out, said at start and in the log; a phone is told PAGE_NOT_SERVED"
    ),
    "remote_server.py::page_installed_remedy": "as page_dist_remedy, for the installed page",
    "remote_server.py::remote_already_on": "why a second Remote will not start, where it was",
    "remote_server.py::remote_install_hint": "the command that repairs a damaged install",
    "remote_server.py::served_by": "who serves this home: upgrade, uninstall, a second start",
    "remote_server.py::served_by_someone": "as served_by, when the note cannot be read",
}
"""Every function of the Remote's modules that asks which process runs, or spells a command:
each says the machine's own line, never a phone's (its qualified name, and where it is said)."""

MACHINE_TEXT: dict[str, str] = {
    "remote_push.py::PUSH_INSTALL_HINT": "the log's repair line; a phone is told PUSH_MISSING",
}
"""The Remote's module-level sentences that are the machine's, with their commands."""

SINKS = frozenset(
    {
        "RequestError",
        "kit_refuse",
        "_json_error",
        "_refuse_at_the_gate",
        "_error_body",
        "push_unavailable",
        "push_security_alert",
        "push_system_message",
        "JSONResponse",
        "send_frame",
    }
)
"""What sends a phone a sentence: a refusal, a response's body, a push, a socket's frame."""

SAMPLES: dict[str, list[tuple[Any, ...]]] = {
    "no_such_agent": [("ghost-7", "api")],
    "_state_unsaved": [
        (OSError(28, "No space left on device"),),
        (remote_server.LaterRemoteState(),),
    ],
    "_remote_char_named": [("\x00",), ("‮",)],
    "remote_board_text": [
        *((kind, stored) for kind, (stored, _) in sorted(STORED.items())),
        (
            "limited_handing_over",
            "coder-1 hit its 5h limit · resets 14:00 — moving it to another account "
            'automatically (`on_limit = "switch"`)',
        ),
        (
            "handover_failed",
            "coder-1: not switched — hand-over worker failed (OSError: busy); "
            "`rlx fleet switch --project api coder-1` moves it by hand",
        ),
        ("watch", "watch: 2 new (2 permission): aisquare watch show /home/watch/w.json"),
        ("agent_exited", "coder-1 exited (0) — stopped by auto-stop (finished) (--force)"),
    ],
}
"""Arguments to render the builders a phone's sentence is made with that take some: a stored
board line of each kind that names a command, as the Board tab and a card are sent it."""


def _callee(node: ast.Call) -> str | None:
    func = node.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)


def _sites() -> Iterator[tuple[str, str]]:
    """``(module::qualname, what)`` for each place of the Remote's modules that asks which
    process runs (``advice``) or spells a command (``spells``, test_shell_advice's reading)."""
    for path in REMOTE_MODULES:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        yield from _walk(tree, path.name, [], _unread(tree))


def _walk(
    node: ast.AST, module: str, scope: list[str], unread: set[int]
) -> Iterator[tuple[str, str]]:
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        scope = [*scope, node.name]
    where = f"{module}::{'.'.join(scope) or '<module>'}"
    if isinstance(node, ast.Call) and _callee(node) in ADVICE:
        yield where, "advice"
    if _spells(node, unread):
        yield where, "spells"
    for child in ast.iter_child_nodes(node):
        yield from _walk(child, module, scope, unread)


def test_only_the_machine_s_own_lines_ask_which_process_runs_or_spell_a_command() -> None:
    """``read_only_reason`` asked (``shell_advice``), and so its phone was told a command in a
    process with no app up. Only the machine's own lines may, each named here with where it is
    said; a new one is a phone's sentence until it is listed."""
    assert sorted({where for where, _ in _sites()}) == sorted(MACHINE_SIDE)


def _top_level(path: Path) -> dict[str, ast.AST]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out: dict[str, ast.AST] = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            out[node.name] = node
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name) and node.value is not None:
                    out[target.id] = node.value
    return out


@functools.cache
def _builders() -> dict[str, tuple[str, ast.AST]]:
    """Every module-level function that returns text, and every module-level value, of the
    Remote's modules, by name: what a phone's sentence can be made of."""
    out: dict[str, tuple[str, ast.AST]] = {}
    for path in REMOTE_MODULES:
        for name, node in _top_level(path).items():
            if isinstance(node, ast.FunctionDef):
                returns = "" if node.returns is None else ast.unparse(node.returns)
                if returns not in ("str", "str | None"):
                    continue
            out[name] = (path.name, node)
    return out


def _named_in(node: ast.AST) -> set[str]:
    """The names ``node`` reads or calls, its docstring aside."""
    names: set[str] = set()
    for inner in ast.walk(node):
        if isinstance(inner, ast.Name):
            names.add(inner.id)
        elif isinstance(inner, ast.Call) and (callee := _callee(inner)) is not None:
            names.add(callee)
    return names


def _sent() -> dict[str, tuple[str, ast.AST]]:
    """The builders a phone's sentence is made with: those a sink names, and what they are
    made of in turn, through the Remote's modules."""
    builders = _builders()
    named: set[str] = set()
    for path in REMOTE_MODULES:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and _callee(node) in SINKS:
                for arg in [*node.args, *(kw.value for kw in node.keywords)]:
                    named |= _named_in(arg)
    found: dict[str, tuple[str, ast.AST]] = {}
    todo = sorted(named & set(builders))
    while todo:
        name = todo.pop()
        if name in found:
            continue
        found[name] = builders[name]
        todo += sorted((_named_in(builders[name][1]) & set(builders)) - set(found))
    return found


def test_no_sentence_a_phone_is_sent_is_made_of_a_machine_side_line() -> None:
    sent = {f"{module}::{name}" for name, (module, _) in _sent().items()}
    assert sorted(sent & (set(MACHINE_SIDE) | set(MACHINE_TEXT))) == []
    assert {"remote_server.py::read_only_reason", "remote_server.py::locked_out"} <= sent
    assert "remote_server.py::REMOTE_CONTROL" in sent, "what read_only_reason is made of"


def _module(name: str) -> ModuleType:
    return importlib.import_module(f"aisquare.services.{Path(name).stem}")


def _literals(node: ast.AST) -> Iterator[str]:
    """The text of each string literal in a function, its docstring aside, f-strings' parts."""
    body = node.body if isinstance(node, ast.FunctionDef) else []
    skip = set()
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        skip.add(id(body[0].value))
    for inner in ast.walk(node):
        if (
            isinstance(inner, ast.Constant)
            and isinstance(inner.value, str)
            and id(inner) not in skip
        ):
            yield inner.value


def _rendered() -> Iterator[tuple[str, str]]:
    """``(where, text)`` for every sentence of the Remote's modules but the machine's: each
    module-level text, each builder that takes no argument, called, and the samples of those
    that do; and the literals of any other builder a phone's sentence is made with."""
    sent = _sent()
    for path in REMOTE_MODULES:
        module = _module(path.name)
        for name, node in _top_level(path).items():
            where = f"{path.name}::{name}"
            if where in MACHINE_SIDE or where in MACHINE_TEXT:
                continue
            if not isinstance(node, ast.FunctionDef):
                value = getattr(module, name, None)
                if isinstance(value, str):
                    yield where, value
                continue
            if name not in _builders():
                continue
            built = getattr(module, name)
            needed = [
                p
                for p in inspect.signature(built).parameters.values()
                if p.default is inspect.Parameter.empty
                and p.kind is not inspect.Parameter.VAR_POSITIONAL
            ]
            calls: list[tuple[Any, ...]] = SAMPLES.get(name, [] if needed else [()])
            for args in calls:
                said = built(*args)
                if said is not None:
                    yield f"{where}{args!r}", said
            if not calls and name in sent:
                literals = list(_literals(node))
                for text in literals:
                    yield f"{where} (a literal)", text
                if not literals:  # it says only what it is given, or reads (a board's name)
                    yield f"{where} (no literal)", ""


def test_every_sentence_of_the_remote_names_no_command_whichever_process_serves(
    way: str,
) -> None:
    """The sweep over every phone-facing string builder (#77's acceptance): rendered as the
    service's process and asq's would, none names a command or a flag of one. It found three
    more at rc that no process changed: a page build's ``--dist`` (``NO_DIST_INDEX``), Web
    Push's repair command (``PUSH_INSTALL_HINT``, the log's now) and the test notification's
    "from rlx remote" (``TEST_BODY``)."""
    said = list(_rendered())
    found = [
        f"{where}: {PHONE_GUARD.search(text).group(0)!r} in {text[:80]!r}"  # type: ignore[union-attr]
        for where, text in said
        if PHONE_GUARD.search(text)
    ]
    assert found == [], way
    rendered = dict(said)
    assert "remote_server.py::read_only_reason()" in rendered
    assert "remote_server.py::no_such_agent('ghost-7', 'api')" in rendered
    assert "remote_server.py::NO_DIST_INDEX" in rendered
    assert "remote_push.py::PUSH_MISSING" in rendered and "remote_push.py::TEST_BODY" in rendered


def test_every_builder_a_phone_s_sentence_is_made_with_is_swept() -> None:
    """A builder that takes arguments is rendered from :data:`SAMPLES`, or its literals are
    read, so one a sink names is never passed over."""
    swept = {where.split("(")[0].split(" ")[0] for where, _ in _rendered()}
    sent = {
        f"{module}::{name}"
        for name, (module, node) in _sent().items()
        if isinstance(node, ast.FunctionDef) or isinstance(getattr(_module(module), name), str)
    }
    assert sorted(sent - swept) == []
    assert set(SAMPLES) <= {name for name in _builders()}, "no stale sample"


def test_the_sweep_catches_what_it_is_for() -> None:
    """Each of the three it found, as it was at rc."""
    for before in (
        "no index.html in the --dist directory (is it still being built?) — build the page on "
        "the machine, or serve it without --dist",
        "Web Push needs the cryptography package, which this damaged install is missing — "
        "repair it: uv tool install --python 3.13 aisquare-cli",
        "This is the test you asked for from rlx remote.",
    ):
        assert PHONE_GUARD.search(before), before
