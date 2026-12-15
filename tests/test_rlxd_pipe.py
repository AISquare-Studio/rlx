"""The TUI's kept connection to rlxd (``services.rlxd_pipe``, #89, handoff 1.9's first part).

The rules of when it opens, ends and is given up are held here against a stand-in for ``rlxd
pipe``. Those at the end run it against the real rlxd (``rlxd_interop``), on every OS that
rlxd.yml's interop step runs on: tests/test_daemon_registry.py imports them.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from aisquare.services import rlxd_host, rlxd_pipe, upgrade_daemons
from tests.real_rlxd import Rlxd, rlxd  # noqa: F401 - the fixture, by name
from tests.test_fleet_on_real_rlxd import _asked_here, _until

#: ``rlxd pipe``, as its first argument has it behave. It notes each start in a file.
STAND_IN = r"""
import json, sys, time
how, started = sys.argv[1], sys.argv[2]
with open(started, "a", encoding="utf-8") as notes:
    notes.write(" ".join(sys.argv[3:]) + "\n")
def say(**frame):
    print(json.dumps(frame), flush=True)
if how == "older":
    sys.exit(2)
if how == "refused":
    say(id=0, ok=False, error={"code": "unauthorized", "message": "no"})
    sys.exit(1)
if how == "no-hello":
    sys.stdin.read()
say(id=0, ok=True, data={})
if how == "reads-nothing":
    time.sleep(600)
if how == "floods":
    while True:
        say(type="pty.output", data={})
        time.sleep(0.02)
kept = []
for line in sys.stdin:
    asked = json.loads(line)
    if how == "silent":
        continue
    if how == "ends":
        sys.exit(1)
    if how == "reversed":
        kept.append(asked)
        if len(kept) < 3:
            continue
    for one in reversed(kept or [asked]):
        if one["method"] == "pty.screen":
            say(id=one["id"], ok=False, error={"code": "unknown_pty", "message": "none"})
        else:
            say(id=one["id"], ok=True, data={"asked": one, "ptys": [{"pty_id": "p"}]})
    kept = []
"""

LIVE = {"ptys": [{"pty_id": "p", "exited": False}]}
DEAD = {"ptys": [{"pty_id": "p", "exited": True}]}


class Fake:
    """This process's kept connection, over the stand-in."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        (folder / "pipe.py").write_text(STAND_IN, encoding="utf-8")
        self.notes = folder / "started"
        self.kept = rlxd_pipe.keep_connection()

    def command(self, how: str) -> tuple[str, ...]:
        return (sys.executable, str(self.folder / "pipe.py"), how, str(self.notes))

    def opens(self, how: str = "answers") -> rlxd_pipe.RlxdPipe:
        """One opened by a listing that names a live PTY, past ``hello``."""
        self.kept.heard_by_process("pty.list", LIVE, self.command(how))
        pipe = self.kept.pipe
        assert pipe is not None
        _until("hello is answered", lambda: pipe.ready)
        return pipe

    def starts(self) -> list[str]:
        return self.notes.read_text(encoding="utf-8").splitlines() if self.notes.exists() else []

    def again_in(self) -> float:
        return self.kept._again_at - time.monotonic()


@pytest.fixture
def fake(tmp_path: Path) -> Iterator[Fake]:
    try:
        yield Fake(tmp_path)
    finally:
        rlxd_pipe.stop_keeping()


def _gone(pipe: rlxd_pipe.RlxdPipe) -> bool:
    return pipe._process.poll() is not None


def test_nothing_is_opened_but_for_a_live_pty_or_a_screen(fake: Fake) -> None:
    command = fake.command("answers")
    for method, data in (
        ("status", {"pid": 1}),
        ("pty.list", {"ptys": []}),
        ("pty.list", DEAD),
        ("pty.list", {}),
        ("job.list", {"ptys": LIVE["ptys"]}),
    ):
        fake.kept.heard_by_process(method, data, command)
        assert fake.kept.pipe is None, (method, data)
    assert fake.starts() == []
    fake.kept.heard_by_process("pty.screen", {"exited": True}, command)
    assert fake.kept.pipe is not None, "a screen is read to be shown, its program's end too"
    _until("one was started", lambda: fake.starts() == ["pipe --role cli --client rlx"])


def test_only_one_is_open_however_often_there_is_something_to_show(fake: Fake) -> None:
    first = fake.opens()
    for _ in range(5):
        fake.kept.heard_by_process("pty.list", LIVE, fake.command("answers"))
    assert fake.kept.pipe is first
    assert len(fake.starts()) == 1


def test_two_threads_that_see_one_at_once_open_one(
    fake: Fake, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The TUI's tick reads in a thread, while a pane on screen reads in the UI's."""
    spawn = rlxd_pipe._spawn_pipe

    def slowly(command: tuple[str, ...], client: str) -> subprocess.Popen[bytes]:
        time.sleep(0.3)
        return spawn(command, client)

    monkeypatch.setattr(rlxd_pipe, "_spawn_pipe", slowly)
    command = fake.command("answers")
    threads = [
        threading.Thread(target=fake.kept.heard_by_process, args=("pty.list", LIVE, command))
        for _ in range(3)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    pipe = fake.kept.pipe
    assert pipe is not None
    _until("it said hello", lambda: pipe.ready)
    assert len(fake.starts()) == 1


def test_a_process_that_keeps_none_asks_as_it_always_did(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every command but the TUI: ``rlx fleet ls`` asks once and ends."""
    rlxd_pipe.stop_keeping()
    asked: list[str] = []

    class One:
        command = ("rlxd",)

        def call_unseen(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
            asked.append(method)
            return LIVE

    monkeypatch.setattr(upgrade_daemons, "find_rlxd", One)
    monkeypatch.setattr(rlxd_pipe, "_spawn_pipe", lambda *a: pytest.fail("one was opened"))
    assert rlxd_host._call_rlxd("pty.list", {}) == LIVE
    assert asked == ["pty.list"]


def test_each_reply_goes_to_the_question_it_answers(fake: Fake) -> None:
    pipe = fake.opens("reversed")
    with_ids: dict[str, Any] = {}

    async def ask(name: str) -> None:
        with_ids[name] = await asyncio.to_thread(pipe.ask_rlxd, "status", {"name": name}, 10.0)

    async def all_three() -> None:
        await asyncio.gather(*(ask(name) for name in ("a", "b", "c")))

    asyncio.run(all_three())
    assert {n: r["data"]["asked"]["params"]["name"] for n, r in with_ids.items()} == {
        "a": "a",
        "b": "b",
        "c": "c",
    }


def test_what_acts_is_never_asked_on_it(fake: Fake) -> None:
    """rlxd answers a connection's requests in order, so a slow spawn would hold up every look;
    and one sent and not answered may have happened, so it is never safe to ask again."""
    fake.opens()
    for method in ("pty.spawn", "pty.write", "pty.kill", "pty.resize", "stop_if_idle"):
        assert fake.kept.ask(method, {}) is None, method
    assert fake.kept.ask("status", {}) is not None
    assert {"status", "pty.list", "pty.screen"} == rlxd_pipe.READS


def test_a_silent_one_is_given_up_in_a_second_and_the_question_goes_by_process(
    fake: Fake, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipe = fake.opens("silent")

    class One:
        command = fake.command("silent")

        def call_unseen(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
            return {"by": "process"}

    monkeypatch.setattr(upgrade_daemons, "find_rlxd", One)
    asked = time.monotonic()
    assert rlxd_host._call_rlxd("status", {}) == {"by": "process"}
    assert time.monotonic() - asked < rlxd_pipe.ANSWER_SECONDS + 0.5
    assert fake.kept.pipe is None
    _until("its process is ended", lambda: _gone(pipe))
    # Another is not tried at once, though there is something to show.
    assert 4.0 < fake.again_in() <= rlxd_pipe.AGAIN_SECONDS
    fake.kept.heard_by_process("pty.list", LIVE, fake.command("answers"))
    assert fake.kept.pipe is None
    fake.kept._again_at = time.monotonic()
    assert fake.opens() is not pipe


def test_one_that_ends_mid_question_costs_no_wait(fake: Fake) -> None:
    fake.opens("ends")
    asked = time.monotonic()
    assert fake.kept.ask("status", {}) is None
    assert time.monotonic() - asked < rlxd_pipe.ANSWER_SECONDS * 0.8, "it waited the second out"
    assert fake.kept.pipe is None
    assert 4.0 < fake.again_in() <= rlxd_pipe.AGAIN_SECONDS


@pytest.mark.parametrize("how", ["older", "refused"])
def test_an_rlxd_that_never_lets_it_in_is_tried_once_a_minute(fake: Fake, how: str) -> None:
    """``older``: an rlxd without the command, whose command line exits 2."""
    fake.kept.heard_by_process("pty.list", LIVE, fake.command(how))
    pipe = fake.kept.pipe
    assert pipe is not None
    _until("it ended", lambda: pipe.ended)
    assert fake.kept.ask("status", {}) is None
    assert fake.kept.pipe is None
    assert 55.0 < fake.again_in() <= rlxd_pipe.AGAIN_NEVER_SECONDS


def test_one_that_says_no_hello_holds_nothing_up_and_is_given_up(
    fake: Fake, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake.kept.heard_by_process("pty.list", LIVE, fake.command("no-hello"))
    pipe = fake.kept.pipe
    asked = time.monotonic()
    assert fake.kept.ask("status", {}) is None
    assert time.monotonic() - asked < 0.5, "a question waited for hello"
    assert fake.kept.pipe is pipe, "it has its time to say hello"
    monkeypatch.setattr(rlxd_pipe, "HELLO_SECONDS", 0.0)
    assert fake.kept.ask("status", {}) is None
    assert fake.kept.pipe is None
    assert 55.0 < fake.again_in() <= rlxd_pipe.AGAIN_NEVER_SECONDS


def test_it_ends_once_there_is_nothing_to_show_and_not_before(
    fake: Fake, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rlxd_pipe, "KEPT_SECONDS", 0.6)
    pipe = fake.opens()
    for _ in range(6):  # 1.2 s of a live PTY, twice what it outlives one by
        time.sleep(0.2)
        assert fake.kept.ask("pty.list", {}) is not None
    for _ in range(40):  # a status names no PTY, and keeps nothing open
        if pipe.ended:
            break
        time.sleep(0.05)
        fake.kept.ask("status", {})
    assert pipe.ended
    _until("its process ended", lambda: _gone(pipe))


def test_a_refusal_is_the_same_refusal_either_way(fake: Fake) -> None:
    fake.opens()
    with pytest.raises(rlxd_host.RlxdUnreachable) as refused:
        rlxd_host._call_rlxd("pty.screen", {"pty_id": "0" * 32})
    assert refused.value.code == rlxd_host.UNKNOWN_PTY
    assert refused.value.said == "none"
    assert fake.kept.pipe is not None, "a refusal is an answer"


def test_one_that_finishes_is_answered_first_and_takes_nothing_more(fake: Fake) -> None:
    """A pane that leaves the screen: what was typed into it last still arrives."""
    answers: list[Any] = []
    ended: list[bool] = []
    pipe = rlxd_pipe.RlxdPipe(fake.command("answers"), on_end=lambda: ended.append(True))
    for n in range(50):  # some still to be written as it finishes
        assert pipe.ask_on_pipe("status", {"n": n}, answers.append)
    pipe.finish()
    assert not pipe.ask_on_pipe("status", {}, answers.append), "it took one more"
    _until("its process ended", lambda: _gone(pipe) and ended == [True])
    assert [a and a["data"]["asked"]["params"]["n"] for a in answers] == list(range(50))


def test_one_that_finishes_waits_a_second_for_its_answers_and_no_longer(fake: Fake) -> None:
    answers: list[Any] = []
    pipe = rlxd_pipe.RlxdPipe(fake.command("silent"))
    _until("hello is answered", lambda: pipe.ready)
    pipe.ask_on_pipe("status", {}, answers.append)
    asked = time.monotonic()
    pipe.finish()
    assert time.monotonic() - asked < 0.5, "it held who lets go of it up"
    assert answers == []
    _until("its process ended", lambda: _gone(pipe))
    assert 0.8 < time.monotonic() - asked < 5
    assert answers == [None]


def test_one_that_delivers_a_flood_is_not_silent_though_an_answer_is_behind(
    fake: Fake, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipe = rlxd_pipe.RlxdPipe(fake.command("floods"), on_event=lambda _: None)
    quiet = rlxd_pipe.RlxdPipe(fake.command("silent"))
    _until("both are let in", lambda: pipe.ready and quiet.ready)
    assert not quiet.silent_for(0.0), "nothing was asked of it"
    for one in (pipe, quiet):
        one.ask_on_pipe("pty.write", {}, lambda _: None)
    time.sleep(0.6)
    assert quiet.silent_for(0.5) and not pipe.silent_for(0.5)
    monkeypatch.setattr(rlxd_pipe, "BEHIND_SECONDS", 0.5)
    assert pipe.silent_for(0.5), "an answer that never comes is waited for without end"
    pipe.let_go()
    quiet.let_go()


def test_one_whose_process_reads_nothing_holds_nobody_up_and_is_ended(fake: Fake) -> None:
    """Its writer is stuck in a write, where no time limit of its own is looked at."""
    answers: list[Any] = []
    pipe = rlxd_pipe.RlxdPipe(fake.command("reads-nothing"))
    _until("hello is answered", lambda: pipe.ready)
    for _ in range(4):
        pipe.ask_on_pipe("status", {"long": "x" * 1_000_000}, answers.append)
    threads = [t for t in threading.enumerate() if t.name.startswith("rlxd-pipe")]
    asked = time.monotonic()
    pipe.finish()
    assert time.monotonic() - asked < 0.1, "it held who lets go of it up"
    rlxd_pipe.stop_keeping()
    assert time.monotonic() - asked < 1.0, "the TUI's end waits a moment, and no longer"
    _until("its process ended", lambda: _gone(pipe))
    assert time.monotonic() - asked < rlxd_pipe.ENDED_SECONDS + 3
    _until("its threads ended", lambda: not any(t.is_alive() for t in threads))
    assert answers == [None] * 4 and pipe not in rlxd_pipe._FINISHING


def test_the_tuis_end_waits_for_what_is_still_to_be_written_and_not_for_its_answer(
    fake: Fake, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A key typed as the TUI quits: the process that carries it outlives this one, its writer
    does not."""
    monkeypatch.setattr(rlxd_pipe, "WRITTEN_SECONDS", 20.0)
    monkeypatch.setattr(rlxd_pipe, "ANSWER_SECONDS", 20.0)
    monkeypatch.setattr(rlxd_pipe, "ENDED_SECONDS", 30.0)
    answers: list[Any] = []
    pipe = rlxd_pipe.RlxdPipe(fake.command("silent"))
    _until("hello is answered", lambda: pipe.ready)
    for _ in range(1000):
        pipe.ask_on_pipe("pty.write", {"text": "x" * 30_000}, answers.append)
    pipe.finish()
    assert not pipe._written.is_set(), "there was nothing to wait for"
    rlxd_pipe.stop_keeping()
    assert pipe._written.is_set() and answers == [], "it waited for too little, or too much"
    pipe.let_go()


def test_the_tuis_end_ends_it_for_good(fake: Fake) -> None:
    pipe = fake.opens()
    kept = fake.kept
    rlxd_pipe.stop_keeping()
    assert rlxd_pipe.kept_connection() is None
    _until("its process ended", lambda: _gone(pipe))
    # A read on a worker that ends after the TUI opens none again.
    kept.heard_by_process("pty.list", LIVE, fake.command("answers"))
    assert kept.pipe is None


# --- the real rlxd, on every OS ---------------------------------------------------------


def _a_pty(host: rlxd_host.RlxdHost) -> str:
    waits = [sys.executable, "-c", "import time; print('here', flush=True); time.sleep(120)"]
    cwd = Path(tempfile.gettempdir())
    return host.spawn_window("rlxd", name="x", cwd=cwd, command=waits).pane_id


@pytest.fixture
def kept(rlxd: Rlxd, monkeypatch: pytest.MonkeyPatch) -> Iterator[rlxd_pipe.KeptConnection]:  # noqa: F811
    rlxd.start()
    _asked_here(monkeypatch, rlxd.binary)
    try:
        yield rlxd_pipe.keep_connection()
    finally:
        rlxd_pipe.stop_keeping()


def _connected(kept: rlxd_pipe.KeptConnection, host: rlxd_host.RlxdHost) -> rlxd_pipe.RlxdPipe:
    host.every_window()
    pipe = kept.pipe
    assert pipe is not None
    _until("the kept connection says hello", lambda: pipe.ready)
    return pipe


def _processes(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    """Each rlxd command line run from now on."""
    ran: list[tuple[str, ...]] = []
    run = upgrade_daemons.Rlxd._run

    def noted(self: upgrade_daemons.Rlxd, *args: str, stdin: str = "") -> Any:
        ran.append(args)
        return run(self, *args, stdin=stdin)

    monkeypatch.setattr(upgrade_daemons.Rlxd, "_run", noted)
    return ran


def test_rlxd_push_a_tick_with_agents_on_rlxd_starts_no_process(
    kept: rlxd_pipe.KeptConnection, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = rlxd_host.RlxdHost("rlxd/pty")
    pty_id = _a_pty(host)
    _until("it printed", lambda: "here" in "\n".join(host.screen_text(pty_id)))
    _connected(kept, host)
    ran = _processes(monkeypatch)
    by_connection = [(host.every_window(), host.capture(pty_id)) for _ in range(10)]
    assert ran == []
    rlxd_pipe.stop_keeping()
    by_process = (host.every_window(), host.capture(pty_id))
    assert ran, "the same questions, by process"
    assert all(seen == by_process for seen in by_connection)


def test_rlxd_push_the_kept_connection_never_keeps_rlxd_up(kept: rlxd_pipe.KeptConnection) -> None:
    """``rlx fleet stop`` in another terminal asks rlxd once to stop, while a TUI looks on."""
    host = rlxd_host.RlxdHost("rlxd/pty")
    pty_id = _a_pty(host)
    pipe = _connected(kept, host)
    stopped, why = rlxd_host.wind_down()
    assert (stopped, why) == (False, "rlxd holds 1 live PTY")
    host.kill_window(pty_id)
    assert not pipe.ended
    assert rlxd_host.wind_down() == (True, None)
    _until("it ended with rlxd", lambda: pipe.ended and _gone(pipe))


def test_rlxd_push_an_rlxd_that_stops_and_starts_is_followed(
    kept: rlxd_pipe.KeptConnection,
    rlxd: Rlxd,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = rlxd_host.RlxdHost("rlxd/pty")
    _a_pty(host)
    pipe = _connected(kept, host)
    rlxd.run("stop")
    _until("it ended with rlxd", lambda: pipe.ended)
    assert rlxd_host.rlxd_up() is False, "none runs, as rlxd's command line says it"
    # Its name on Windows is free again: the next rlxd is the first to make it.
    rlxd.start()
    _a_pty(host)
    kept._again_at = 0.0
    assert _connected(kept, host) is not pipe
    ran = _processes(monkeypatch)
    assert rlxd_host.rlxd_up() is True
    assert ran == []


def test_rlxd_push_a_killed_connection_costs_the_next_look_under_a_second(
    kept: rlxd_pipe.KeptConnection,
) -> None:
    host = rlxd_host.RlxdHost("rlxd/pty")
    pty_id = _a_pty(host)
    pipe = _connected(kept, host)
    pipe._process.kill()
    asked = time.monotonic()
    assert host.pane_facts(pty_id) is not None
    took = time.monotonic() - asked
    assert took < 5.0, took  # two processes on a loaded machine; the wait itself is none
    _until("the old one is given up", lambda: kept.pipe is not pipe)


def test_the_tui_keeps_one_from_its_start_to_its_end_and_opens_none_by_itself(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A home whose agents all run on tmux, or that has none, never starts a process for it."""
    from aisquare.cli.ui.app import FleetApp

    def none(command: object, client: str) -> subprocess.Popen[bytes]:
        pytest.fail(f"a tmux-only home opened one: {command}")

    monkeypatch.setattr(rlxd_pipe, "_spawn_pipe", none)
    seen: list[Callable[..., Any] | rlxd_pipe.KeptConnection | None] = []

    async def scenario() -> None:
        app = FleetApp()
        async with app.run_test() as pilot:
            await pilot.pause()
            seen.append(rlxd_pipe.kept_connection())
            app.refresh_data()
            await pilot.pause()

    asyncio.run(scenario())
    [during] = seen
    assert isinstance(during, rlxd_pipe.KeptConnection)
    assert during.pipe is None
    assert rlxd_pipe.kept_connection() is None, "the TUI's end lets go of it"
