"""opencode's message door from rlx's side: one message, one taker, and an honest answer."""

from __future__ import annotations

import dataclasses
import json
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from aisquare.core.agent_adapters import opencode_door, opencode_sessions
from aisquare.core.agent_adapters.types import DoorPlace, Waiting

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="its agents run in WSL2 there")

SESSION = "ses_0b3c1f62-7a51-4c62-9f0a-3b0f3c1d2e4f"
PLACE = DoorPlace("agt_1", SESSION, None)
Answer = Callable[[dict[str, object]], dict[str, object]]


@pytest.fixture
def door(isolated_home: Path) -> tuple[Path, str]:
    return opencode_door.open_door(SESSION)


def _in(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.iterdir())


def _plugin(folder: Path, answer: Answer | None, seen: list[dict[str, object]]) -> threading.Thread:
    """The plugin's side: takes the first message by renaming it, then answers."""

    def run() -> None:
        until = time.monotonic() + 10
        while time.monotonic() < until:
            for left in folder.glob("*.json"):
                mine = left.with_suffix(".taken")
                left.rename(mine)
                message = json.loads(mine.read_text(encoding="utf-8"))
                assert message.pop("wait") > 0, "how long the answer is waited for"
                seen.append(message)
                if answer is not None:
                    part = left.with_suffix(".part")
                    part.write_text(json.dumps(answer(message)), encoding="utf-8")
                    part.replace(left.with_suffix(".done"))
                    mine.unlink()
                return
            time.sleep(0.01)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def test_a_message_the_plugin_takes_is_sent_and_nothing_is_left(door: tuple[Path, str]) -> None:
    folder, key = door
    seen: list[dict[str, object]] = []
    plugin = _plugin(folder, lambda message: {"ok": True}, seen)
    answer = opencode_door.DOOR.send(PLACE, "read the note\nand answer", wait=5)
    plugin.join(10)
    assert (answer.took, seen) == ("yes", [{"key": key, "text": "read the note\nand answer"}])
    assert _in(folder) == ["key", "lock"]


def test_one_opencode_refused_says_why(door: tuple[Path, str]) -> None:
    plugin = _plugin(door[0], lambda message: {"ok": False, "why": "no such session"}, [])
    answer = opencode_door.DOOR.send(PLACE, "hello", wait=5)
    plugin.join(10)
    assert answer.took == "no"
    assert "no such session" in answer.why


def test_one_nobody_took_is_taken_back(door: tuple[Path, str]) -> None:
    answer = opencode_door.DOOR.send(PLACE, "hello", wait=0.1)
    assert answer.took == "no"
    assert _in(door[0]) == ["key", "lock"], "no plugin can run it later"


def test_one_taken_and_not_answered_yet_is_sent(
    door: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """opencode takes a prompt once rlx's own words for it are there, 20 seconds at the most."""
    monkeypatch.setattr(opencode_door, "ANSWER_GRACE", 0.1)
    seen: list[dict[str, object]] = []
    plugin = _plugin(door[0], None, seen)
    answer = opencode_door.DOOR.send(PLACE, "hello", wait=1)
    plugin.join(10)
    assert (answer.took, len(seen)) == ("yes", 1)


@pytest.mark.parametrize(("again", "took"), [(True, "no"), (False, "maybe")])
def test_one_gone_unanswered_was_not_sent_where_a_new_launch_began(
    door: tuple[Path, str], monkeypatch: pytest.MonkeyPatch, again: bool, took: str
) -> None:
    monkeypatch.setattr(opencode_door, "ANSWER_GRACE", 0.1)
    folder, _ = door

    def clear() -> None:
        until = time.monotonic() + 10
        while not (left := list(folder.glob("*.json"))) and time.monotonic() < until:
            time.sleep(0.01)
        if again:
            opencode_door.open_door(SESSION)
        else:
            left[0].unlink()

    launch = threading.Thread(target=clear, daemon=True)
    launch.start()
    answer = opencode_door.DOOR.send(PLACE, "hello", wait=0.5)
    launch.join(10)
    assert answer.took == took


def _took(folder: Path, key: str, message: dict[str, object], ago: float = 0) -> Path:
    file = folder / f"{time.time_ns() - int(ago * 1e9)}-a.taken"
    file.write_text(json.dumps({"key": key, **message}), encoding="utf-8")
    return file


def test_one_taken_that_opencode_never_got_is_still_waiting(
    door: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The next launch clears it away. What opencode has is in the session it goes on in."""
    folder, key = door
    monkeypatch.setattr(opencode_door, "TAKEN_GRACE", 0.2)
    monkeypatch.setattr(opencode_sessions, "waiting", lambda home, session: ("one",))
    _took(folder, key, {"text": "one"}, ago=2)  # opencode has it, and the answer is on its way
    _took(folder, key, {"text": "two"}, ago=1)
    _took(folder, key, {"do": "interrupt"})
    _took(folder, "another launch's", {"text": "not mine"})
    place = dataclasses.replace(PLACE, home=str(folder))
    assert opencode_door.DOOR.waiting(place) == Waiting(("one",), ("two",))


def test_a_first_message_its_plugin_did_not_take_is_still_waiting(
    door: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, key = door
    monkeypatch.setattr(opencode_door, "TAKEN_GRACE", 0)
    opencode_door.leave_first(folder, key, "begin with the queue", spawned=True)
    _took(folder, key, {"text": "then the docs"})
    waiting = opencode_door.DOOR.waiting(PLACE).lost
    assert waiting == ("begin with the queue", "then the docs")


def test_one_that_opencode_gets_a_moment_later_is_waited_for_and_said_once(
    door: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, key = door
    file = _took(folder, key, {"text": "two"})
    queue = ["one"]

    def gets_it(seconds: float) -> None:
        if file.exists():
            queue.extend(["the board's news", "two"])
            file.unlink()

    monkeypatch.setattr(time, "sleep", gets_it)
    monkeypatch.setattr(opencode_sessions, "waiting", lambda home, session: tuple(queue))
    place = dataclasses.replace(PLACE, home=str(folder))
    assert opencode_door.DOOR.waiting(place) == Waiting(("one", "the board's news", "two"))


def test_one_left_by_a_plugin_long_gone_is_not_waited_for(
    door: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, key = door
    _took(folder, key, {"text": "two"}, ago=60)
    monkeypatch.setattr(time, "sleep", lambda seconds: pytest.fail("it waited"))
    assert opencode_door.DOOR.waiting(PLACE) == Waiting(lost=("two",))


def test_while_the_door_is_shut_nothing_goes_in(door: tuple[Path, str]) -> None:
    folder, _ = door
    seen: list[dict[str, object]] = []
    with opencode_door.DOOR.shut(PLACE):
        for answer in (
            opencode_door.DOOR.send(PLACE, "hello", wait=5),
            opencode_door.DOOR.compact(PLACE, "the plan", wait=5),
        ):
            assert (answer.took, answer.why) == (
                "no",
                "it is being moved or started again just now",
            )
        assert not list(folder.glob("*.json"))
        _plugin(folder, lambda message: {"ok": True}, seen)
        assert opencode_door.DOOR.interrupt(PLACE, wait=5).took == "yes", "its turn can be ended"
    _plugin(folder, lambda message: {"ok": True}, seen)
    assert opencode_door.DOOR.send(PLACE, "hello", wait=5).took == "yes"


def test_the_door_is_shut_once_a_message_on_its_way_is_in(
    door: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, _ = door
    sent: list[str] = []
    late = threading.Thread(
        target=lambda: sent.append(opencode_door.DOOR.send(PLACE, "hello", wait=5).took)
    )
    late.start()
    while not list(folder.glob("*.json")):
        time.sleep(0.01)
    monkeypatch.setattr(opencode_door, "SHUT_SECONDS", 0.1)
    with pytest.raises(TimeoutError), opencode_door.DOOR.shut(PLACE):
        pytest.fail("shut over a message")
    monkeypatch.undo()
    _plugin(folder, lambda message: {"ok": True}, [])
    with opencode_door.DOOR.shut(PLACE):
        late.join(5)
        assert sent == ["yes"]


def test_a_session_with_no_door_takes_nothing(isolated_home: Path) -> None:
    answer = opencode_door.DOOR.send(PLACE, "hello", wait=5)
    assert answer.took == "no"
    assert not opencode_door.folder(SESSION).exists()


def test_the_next_launch_has_a_new_key_and_none_of_the_old_messages(
    door: tuple[Path, str],
) -> None:
    folder, key = door
    for name in ("1-a.json", "2-b.taken", "3-c.done"):
        (folder / name).write_text("{}", encoding="utf-8")
    again, new = opencode_door.open_door(SESSION)
    assert again == folder
    assert new != key
    assert _in(folder) == ["key"]


def test_only_the_user_reads_the_door(door: tuple[Path, str]) -> None:
    folder, _ = door
    assert folder.stat().st_mode & 0o777 == 0o700
    assert (folder / "key").stat().st_mode & 0o777 == 0o600


def test_ending_the_turn_is_a_message_of_its_own(door: tuple[Path, str]) -> None:
    folder, key = door
    seen: list[dict[str, object]] = []
    plugin = _plugin(folder, lambda message: {"ok": True}, seen)
    answer = opencode_door.DOOR.interrupt(PLACE, wait=5)
    plugin.join(10)
    assert (answer.took, seen) == ("yes", [{"key": key, "do": "interrupt"}])


def test_a_summary_is_asked_for_with_what_it_must_keep(door: tuple[Path, str]) -> None:
    folder, key = door
    seen: list[dict[str, object]] = []
    plugin = _plugin(folder, lambda message: {"ok": True}, seen)
    answer = opencode_door.DOOR.compact(PLACE, "the task's number", wait=5)
    plugin.join(10)
    asked = {"key": key, "do": "compact", "keep": "the task's number"}
    assert (answer.took, seen) == ("yes", [asked])
