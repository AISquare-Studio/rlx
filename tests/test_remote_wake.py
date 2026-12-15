"""#89 part 5, handoff 1.9: Remote's needs scan wakes on the store (``remote_needs``,
``services.store_wake``).

A commit that changes what a need is made from starts a scan, a second after the last at the
soonest, and the phone has its card as soon as that scan ends: within 2 s of the commit, where
the scan every 3 s and the socket's 1 s tick took up to 4 s. Heartbeats start no scan. What a scan
sends early is a turn of the socket's own, its checks first: a phone that went while the scan ran
gets nothing of it, nor a card answered or dismissed meanwhile.

On the real store, through the live sources, with a fake tmux, and with no TUI and no rlxd:
``rlx remote serve`` and the service run Remote so.
"""

from __future__ import annotations

import contextlib
import json
import threading
import time
import warnings
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.core import paths
from aisquare.core.store import store_session
from aisquare.models import TeamEvent
from aisquare.services import fleet as fleet_service
from aisquare.services import (
    fleet_follow,
    remote_needs,
    remote_server,
    rlxd_host,
    rlxd_pipe,
    store_wake,
)
from aisquare.services.remote_needs import (
    NEEDS_WOKEN_GAP,
    NeedsItem,
    NeedsSources,
    RemoteNeedsWatcher,
    live_needs_sources,
    record_needs_dismissal,
)
from aisquare.services.remote_server import (
    WS_CLOSE_REMOTE_OFF,
    WS_CLOSE_UNAUTHORIZED,
    Runtime,
    build_app,
)
from aisquare.services.store_wake import StoreWake
from tests.remote_kit_helpers import base, make_client, make_runtime, receive_within, unlock
from tests.test_remote_needs import FakeTmux, _a_page_open, _live_agent, _rooted, _server_sources


class WakeTiming(UserWarning):
    """The commit-to-phone times, said on every run (CI's summary shows a passing test's)."""


@pytest.fixture
def runtime() -> Runtime:
    return make_runtime()


@pytest.fixture(autouse=True)
def no_rlxd(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """What was asked of rlxd: nothing, ever. The wake is the store's."""
    asked: list[object] = []

    def refused(*args: object, **_: object) -> Any:
        asked.append(args)
        raise AssertionError("rlxd was asked")

    monkeypatch.setattr(rlxd_host, "_call_rlxd", refused)
    monkeypatch.setattr(rlxd_pipe, "_spawn_pipe", refused)
    return asked


class Home:
    """One project, ``agents`` agents at work in it (coder-1, coder-2...), on the real store; its
    tmux faked."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch, agents: int = 1) -> None:
        now = datetime.now(UTC)
        self.project = _rooted(root)
        with store_session() as store:
            store.onboard_project(self.project)
            self.sessions = [
                _live_agent(
                    store,
                    self.project,
                    f"coder-{n}",
                    state="working",
                    seen=now - timedelta(minutes=1),
                    born=now - timedelta(hours=1),
                )
                for n in range(1, agents + 1)
            ]
        self.session = self.sessions[0]
        tmux = FakeTmux()
        monkeypatch.setattr(fleet_service, "server_for", lambda socket, config=None: tmux)
        self.asked = 0

    def ask(self, text: str = "Which cache?", by: int = 0) -> None:
        """An agent asks on the board, coder-1 unless ``by`` says another: a card, which its next
        question replaces."""
        self.asked += 1
        with store_session() as store:
            store.add_team_event(
                TeamEvent(
                    id=f"evt_q{self.asked}",
                    project_id=self.project.id,
                    session_id=self.sessions[by].id,
                    kind="question",
                    text=text,
                    created_at=datetime.now(UTC),
                )
            )

    def beat(self) -> None:
        """A hook's heartbeat: the session seen, and nothing a card is made from."""
        with store_session() as store:
            store.touch_session(self.session.id)


class Scans:
    """When each scan began, as it asked for its sources; the one at :attr:`hold` waits there,
    begun, until :attr:`release`."""

    def __init__(self) -> None:
        self.began: list[float] = []
        self.hold: int | None = None
        self.holding = threading.Event()
        self.release = threading.Event()

    def sources(self) -> NeedsSources:
        self.began.append(time.monotonic())
        if len(self.began) - 1 == self.hold:
            self.holding.set()
            assert self.release.wait(10)
        return live_needs_sources()


def _until(check: Callable[[], bool], seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, "it never happened"
        time.sleep(0.01)


def _needs(ws: Any, seconds: float = 10.0) -> list[dict[str, Any]]:
    """The items of the socket's next ``needs_you`` frame."""
    deadline = time.monotonic() + seconds
    while True:
        left = deadline - time.monotonic()
        assert left > 0, "no needs_you frame"
        message = receive_within(ws, left)
        assert message["type"] == "websocket.send", f"the socket closed instead: {message}"
        frame = json.loads(message["text"])
        if frame["type"] == "needs_you":
            items: list[dict[str, Any]] = frame["payload"]["items"]
            return items


def _until_closed(ws: Any) -> tuple[list[str], int]:
    """The kinds of the frames the socket sent before it closed, and its close code."""
    kinds: list[str] = []
    for _ in range(400):
        message = receive_within(ws)
        if message["type"] == "websocket.close":
            return kinds, int(message["code"])
        kinds.append(json.loads(message["text"])["type"])
    raise AssertionError("the socket never closed")


# --- on the phone ---------------------------------------------------------------------------


def test_rlxd_push_a_need_is_on_the_phone_within_2_s_of_the_commit_that_raises_it(
    runtime: Runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_rlxd: list[object]
) -> None:
    """Handoff 1.9's Accept, as part 5 reworded it: through the lifespan ``rlx remote serve`` and
    the service run, with the scan every 3 s and the 1 s tick as they are."""
    home = Home(tmp_path / "web", monkeypatch)
    app = build_app(runtime, sources=_server_sources(), dist_dir=tmp_path)
    took: list[float] = []
    with make_client(app) as client:
        assert unlock(client, runtime).status_code == 200
        with client.websocket_connect(f"{base(runtime)}/ws") as ws:
            assert _needs(ws) == []
            watcher = app.kit.lane_state["needs"]
            assert isinstance(watcher, RemoteNeedsWatcher)
            # Asked as a scan ends, the worst case (the next is a second off), and at other times.
            for n, after in enumerate((0.0, 0.1, 0.6, NEEDS_WOKEN_GAP, NEEDS_WOKEN_GAP + 0.15)):
                time.sleep(after)
                due = watcher._scan_ended + remote_needs.NEEDS_SCAN_SECONDS
                asked = time.monotonic()
                home.ask(f"Which cache, {n}?")
                items = _needs(ws)
                arrived = time.monotonic()
                (card,) = items  # an agent's newest question is its card
                assert card["kind"] == "board_question" and f"Which cache, {n}?" in card["excerpt"]
                assert arrived < due, "the scan every 3 s brought it, not the store"
                assert arrived - watcher._scan_ended < 0.5, "it waited for the socket's tick"
                took.append(arrived - asked)
    said = "commit to phone: " + ", ".join(f"{int(seconds * 1000)} ms" for seconds in took)
    warnings.warn(said, WakeTiming, stacklevel=1)
    assert max(took) < 2.0, took
    assert no_rlxd == []


def test_a_heartbeat_starts_no_scan_and_a_question_starts_one(
    runtime: Runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = Home(tmp_path / "web", monkeypatch)
    app = build_app(runtime, sources=_server_sources(), dist_dir=tmp_path)
    scans = Scans()
    watcher = RemoteNeedsWatcher(app.kit, sources=scans.sources, interval=30.0)
    closed = _a_page_open(app, runtime)
    watcher.start_watching()
    try:
        _until(lambda: watcher.needs_scanned_at() is not None)
        assert isinstance(watcher._wake, StoreWake)
        for _ in range(20):
            home.beat()
            time.sleep(0.1)
        assert len(scans.began) == 1, "a heartbeat started a scan"
        asked = time.monotonic()
        home.ask()
        _until(lambda: len(scans.began) == 2, 3.0)
        assert scans.began[1] - asked < 1.5
        _until(lambda: [i.kind for i in watcher.needs_items_now()] == ["board_question"])
        time.sleep(1.5)
        assert len(scans.began) == 2, "a scan woke another"
    finally:
        watcher.stop_watching()
        closed()


def test_woken_scans_are_a_second_apart_however_fast_the_store_changes(
    runtime: Runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Q2 of the plan: a store whose needs change all the time costs a scan a second."""
    home = Home(tmp_path / "web", monkeypatch)
    app = build_app(runtime, sources=_server_sources(), dist_dir=tmp_path)
    scans = Scans()
    watcher = RemoteNeedsWatcher(app.kit, sources=scans.sources, interval=30.0)
    closed = _a_page_open(app, runtime)
    watcher.start_watching()
    try:
        _until(lambda: watcher.needs_scanned_at() is not None)
        ends = time.monotonic() + 3.5
        while time.monotonic() < ends:
            home.ask()
            time.sleep(0.1)
        time.sleep(0.5)
    finally:
        watcher.stop_watching()
        closed()
    gaps = [later - first for first, later in zip(scans.began, scans.began[1:], strict=False)]
    assert gaps and min(gaps) >= NEEDS_WOKEN_GAP, gaps
    assert 3 <= len(scans.began) <= 5, scans.began


def test_a_commit_after_a_scan_read_the_store_is_looked_at_once_the_scan_ends(
    runtime: Runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scan is a read of the wake: what lands after its reads, while it tells the phones,
    starts the next, and is not left for the scan every 3 s (here 30)."""
    home = Home(tmp_path / "web", monkeypatch)
    app = build_app(runtime, sources=_server_sources(), dist_dir=tmp_path)
    told: list[str] = []
    holding, release = threading.Event(), threading.Event()

    def telling(items: list[NeedsItem], _at: datetime) -> None:
        told.append(" ".join(item.excerpt or "" for item in items))
        if len(told) == 2:
            holding.set()
            assert release.wait(10)

    app.kit.needs_listeners.append(telling)
    watcher = RemoteNeedsWatcher(app.kit, sources=live_needs_sources, interval=30.0)
    closed = _a_page_open(app, runtime)
    watcher.start_watching()
    try:
        _until(lambda: told == [""])
        home.ask()
        assert holding.wait(5)
        home.ask("And the other one?")
        release.set()
        _until(lambda: "And the other one?" in told[-1], 4.0)
    finally:
        watcher.stop_watching()
        closed()


def test_with_nobody_to_hear_of_it_no_scan_and_the_store_is_let_go(
    runtime: Runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = Home(tmp_path / "web", monkeypatch)
    app = build_app(runtime, sources=_server_sources(), dist_dir=tmp_path)
    scans = Scans()
    watcher = RemoteNeedsWatcher(app.kit, sources=scans.sources, interval=0.3)
    watcher.start_watching()
    try:
        time.sleep(0.5)
        home.ask()
        time.sleep(0.8)
        assert scans.began == [] and watcher._wake is None
        closed = _a_page_open(app, runtime)
        _until(lambda: watcher._wake is not None and len(scans.began) >= 1)
        closed()
        _until(lambda: watcher._wake is None, 3.0)
        scanned = len(scans.began)
        home.ask("Anyone?")
        time.sleep(1.5)
        assert len(scans.began) == scanned
    finally:
        watcher.stop_watching()


def test_a_phone_that_leaves_stops_the_woken_scans_at_the_next_commit(
    runtime: Runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With nobody left to hear of it, a commit is asked about and scanned for by nobody, and the
    store is let go of then, not at the next scan every 3 s (here 30)."""
    home = Home(tmp_path / "web", monkeypatch)
    app = build_app(runtime, sources=_server_sources(), dist_dir=tmp_path)
    scans = Scans()
    watcher = RemoteNeedsWatcher(app.kit, sources=scans.sources, interval=30.0)
    closed = _a_page_open(app, runtime)
    watcher.start_watching()
    try:
        _until(lambda: len(scans.began) == 1 and watcher._wake is not None)
        time.sleep(NEEDS_WOKEN_GAP)
        closed()
        home.ask()
        _until(lambda: watcher._wake is None, 3.0)
        time.sleep(0.5)
        assert len(scans.began) == 1, "a scan for nobody"
    finally:
        watcher.stop_watching()


@pytest.mark.parametrize("where", ["the bracket", "the store's folder"])
def test_a_scan_that_cannot_begin_waits_for_the_next_and_never_spins(
    where: str, runtime: Runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read bracket whose entry raised left the scan's end where it was: the loop found the next
    scan due at once, and scanned 426,763 times in a second (review of part 5, 1). What raised
    there for real: the look at a store whose folder can't be searched (``Path.exists`` raises
    ``PermissionError`` on Python 3.11 and 3.12)."""
    Home(tmp_path / "web", monkeypatch)
    app = build_app(runtime, sources=_server_sources(), dist_dir=tmp_path)
    if where == "the bracket":

        def refused(self: object) -> object:
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(store_wake.Reading, "__enter__", refused)
    else:

        def unsearchable(self: object) -> bool:
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(fleet_follow.StoreWatch, "changed", unsearchable)
    tried = [0]
    scan = RemoteNeedsWatcher.scan_needs_now

    def counted(self: RemoteNeedsWatcher) -> list[NeedsItem]:
        tried[0] += 1
        return scan(self)

    monkeypatch.setattr(RemoteNeedsWatcher, "scan_needs_now", counted)
    watcher = RemoteNeedsWatcher(app.kit, sources=live_needs_sources, interval=30.0)
    closed = _a_page_open(app, runtime)
    watcher.start_watching()
    try:
        _until(lambda: tried[0] >= 1)
        time.sleep(2.0)
        assert tried[0] == 1, f"{tried[0]} scans in 2 s with the next 30 s off"
        assert watcher.needs_watching()
    finally:
        watcher.stop_watching()
        closed()


class _Broken(StoreWake):
    """A wake whose every turn raises inside: a bug in a look."""

    def _turn_taken(self) -> bool:
        raise ValueError("a bug in a look")


@pytest.mark.parametrize("broken", ["made", "turned"])
def test_a_wake_that_fails_never_stops_the_scan_every_interval(
    broken: str, runtime: Runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The thread that looks also scans (#11873)."""
    Home(tmp_path / "web", monkeypatch)
    app = build_app(runtime, sources=_server_sources(), dist_dir=tmp_path)

    def made() -> StoreWake:
        if broken == "made":
            raise OSError("no store")
        return _Broken(paths.db_path(), fleet_service.RECENTLY_ENDED)

    scans = Scans()
    watcher = RemoteNeedsWatcher(app.kit, sources=scans.sources, interval=0.2, wake=made)
    closed = _a_page_open(app, runtime)
    watcher.start_watching()
    try:
        _until(lambda: len(scans.began) >= 4, 5.0)
        assert watcher.needs_watching()
    finally:
        watcher.stop_watching()
        closed()


# --- a woken send: the socket's own checks first ----------------------------------------------


def _sign_out(runtime: Runtime, device_id: str) -> None:
    """Its 7 days over: signed out, and refused, though nothing closed its socket."""
    with runtime._lock:
        device = runtime._find_device(device_id)
        assert device is not None
        device.expires_at = remote_server._iso_seconds(datetime.now(UTC) - timedelta(seconds=1))


GONE: dict[str, tuple[Callable[[Runtime, str], object], int]] = {
    "removed": (lambda runtime, device: runtime.revoke_device(device), WS_CLOSE_UNAUTHORIZED),
    "signed out": (_sign_out, WS_CLOSE_UNAUTHORIZED),
    "Remote turned off": (lambda runtime, _: runtime.remote_going_off(), WS_CLOSE_REMOTE_OFF),
    "past Remote's end": (
        lambda runtime, _: runtime.set_auto_off(datetime.now(UTC) - timedelta(seconds=1)),
        WS_CLOSE_REMOTE_OFF,
    ),
}


class Phone:
    """A socket whose tick is 30 s, so that what reaches it is what a scan sent; the test's own
    watcher, and the scan at :attr:`Scans.hold` held once begun."""

    def __init__(
        self, runtime: Runtime, root: Path, monkeypatch: pytest.MonkeyPatch, agents: int = 1
    ) -> None:
        self.home = Home(root / "web", monkeypatch, agents)
        self.runtime = runtime
        self.app = build_app(runtime, sources=_server_sources(), dist_dir=root, tick=30.0)
        self.client = make_client(self.app)  # no lifespan: the watcher is the test's
        assert unlock(self.client, runtime).status_code == 200
        (self.device_id,) = runtime.device_ids()
        self.scans = Scans()
        self.watcher = RemoteNeedsWatcher(self.app.kit, sources=self.scans.sources, interval=30.0)
        self.app.kit.lane_state["needs"] = self.watcher

    def url(self) -> str:
        return f"{base(self.runtime)}/ws"


@pytest.mark.parametrize("gone", list(GONE))
def test_a_phone_that_went_while_a_scan_ran_gets_nothing_of_it(
    gone: str, runtime: Runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Signed out, Remote turned off and past Remote's end: nothing closes the socket but the
    checks the scan's own turn makes first. Removed: ``revoke_device`` closes it itself, before
    the turn runs, so that case holds what the phone gets, not those checks."""
    act, code = GONE[gone]
    phone = Phone(runtime, tmp_path, monkeypatch)
    with phone.client.websocket_connect(phone.url()) as ws:
        phone.watcher.start_watching()
        try:
            assert _needs(ws) == [], "a scan's own turn sent it: the tick is 30 s off"
            phone.scans.hold = 1
            phone.home.ask()
            assert phone.scans.holding.wait(5)
            act(runtime, phone.device_id)
            phone.scans.release.set()
            kinds, closed = _until_closed(ws)
        finally:
            phone.watcher.stop_watching()
    assert closed == code and "needs_you" not in kinds, (closed, kinds)


def test_a_socket_takes_one_turn_a_scan_and_reads_no_snapshot_in_it(
    runtime: Runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The board, the fleet and the panes keep the tick's time: a scan's turn sends what needs no
    read. And a turn is taken once a scan, not over and over."""
    phone = Phone(runtime, tmp_path, monkeypatch)
    turns, reads = [0], [0]
    frames, read = remote_needs.needs_ws_frames, remote_server._Cache.cached_snapshot

    def counted_frames(kit: Any) -> list[tuple[str, object]]:
        turns[0] += 1
        return frames(kit)

    async def counted_read(self: Any, *args: Any, **kw: Any) -> object:
        reads[0] += 1
        return await read(self, *args, **kw)

    monkeypatch.setattr(remote_needs, "needs_ws_frames", counted_frames)
    monkeypatch.setattr(remote_server._Cache, "cached_snapshot", counted_read)
    with phone.client.websocket_connect(phone.url()) as ws:
        ws.send_text(json.dumps({"subscribe_fleet": None, "subscribe_board": None}))
        phone.watcher.start_watching()
        try:
            assert _needs(ws) == []
            time.sleep(1.0)
            took, read_before = turns[0], reads[0]
            assert took <= 3, f"{took} turns for one scan"
            for n in range(2):
                time.sleep(NEEDS_WOKEN_GAP)
                phone.home.ask(f"Which cache, {n}?")
                (card,) = _needs(ws)
                assert f"Which cache, {n}?" in card["excerpt"]
            time.sleep(0.5)
        finally:
            phone.watcher.stop_watching()
    assert turns[0] - took == 2, f"{turns[0] - took} turns for two scans"
    assert reads[0] == read_before, "a scan's turn read a snapshot"


@pytest.mark.parametrize("how", ["answered under its agent's lock", "dismissed"])
def test_a_card_answered_or_dismissed_while_a_scan_ran_is_not_sent(
    how: str, runtime: Runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After the scan began: a quick answer, which holds its agent's lock and answers under it
    (``remote_agent_held``, the route's own), or a dismissal. The card goes from the phones, and
    the scan, which read it before, does not send it back. That scan is woken by ANOTHER agent's
    question, so the card is still in what it read: one agent's next question would replace its
    card whatever the scan did. And the agent's lock, held through the scan's send, holds up
    neither."""
    phone = Phone(runtime, tmp_path, monkeypatch, agents=2)
    with phone.client.websocket_connect(phone.url()) as ws:
        phone.watcher.start_watching()
        try:
            assert _needs(ws) == []
            phone.home.ask("Which cache?")
            (first,) = _needs(ws)
            phone.scans.hold = 2
            phone.home.ask("Which port?", by=1)
            assert phone.scans.holding.wait(5)
            with contextlib.ExitStack() as held:
                if how.startswith("answered"):
                    lock = remote_server.remote_agent_held(phone.home.project.id, "coder-1")
                    held.enter_context(lock)
                    phone.watcher.needs_answered(first["id"])
                else:
                    record_needs_dismissal(first["id"])
                    phone.watcher.needs_forget(first["id"])
                phone.scans.release.set()
                items = _needs(ws)
        finally:
            phone.watcher.stop_watching()
    assert [item["excerpt"] for item in items] == ["Which port?"], items
    assert first["id"] not in {item["id"] for item in items}


def test_a_quick_answers_second_holds_when_its_own_commit_wakes_a_scan(
    runtime: Runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The card of a prompt just answered stays off until a scan that began a second after the
    answer (``NEEDS_RESCAN_AFTER_ANSWER``): the agent's hook that the keys set off commits at
    once, and the scan it wakes reads the prompt still up."""
    home = Home(tmp_path / "web", monkeypatch)
    app = build_app(runtime, sources=_server_sources(), dist_dir=tmp_path)
    scans = Scans()
    told: list[tuple[float, list[str]]] = []
    app.kit.needs_listeners.append(
        lambda items, _at: told.append((time.monotonic(), [item.id for item in items]))
    )
    watcher = RemoteNeedsWatcher(app.kit, sources=scans.sources, interval=30.0)
    closed = _a_page_open(app, runtime)
    watcher.start_watching()
    try:
        _until(lambda: len(told) == 1)
        home.ask()
        _until(lambda: len(told) == 2 and len(told[-1][1]) == 1)
        (card,) = told[-1][1]
        time.sleep(NEEDS_WOKEN_GAP + 0.2)
        watcher.needs_answered(card)
        answered = time.monotonic()
        with store_session() as store:  # the hook the answer's keys set off
            store.touch_session(home.session.id, state="waiting")
        _until(lambda: any(at > answered + 1.0 for at, _ in told), 4.0)
    finally:
        watcher.stop_watching()
        closed()
    scanned = list(zip(scans.began, [ids for _, ids in told], strict=True))
    early = [
        ids
        for began, ids in scanned
        if answered < began < answered + remote_needs.NEEDS_RESCAN_AFTER_ANSWER
    ]
    assert early, f"no scan woke within the answer's second: {scans.began} {answered}"
    assert all(card not in ids for ids in early), "a woken scan put the answered card back"
    assert card in scanned[-1][1], "the scan a second on shows the prompt still up"
