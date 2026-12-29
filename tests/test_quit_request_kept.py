"""A quit request that could not be read is kept for the next look, and nothing is lost.

Another rlx asks this one to quit by writing ``<id>.quit`` (``core.instances.request_quit``),
and this one's beat thread looks for it at every poll. Seen once on Windows in CI: a file being
renamed into place refuses to be opened for a moment, the look deleted the request whatever
its read gave, and the other rlx never quit ('has not quit within 15 s'). Made again on Linux
here by forcing the read to fail. Each look below is one poll of the beat thread, run as its
loop runs it (an error it raises is the loop's one debug line). Three askers write such a
request, and each says that its wait ran out when it is lost: the gate's quit of an rlx of
another release (``cli.ui.instance_gate``), the service's stop and restart
(``services.service_host.stop_service``) and the home move's quit of the other rlx windows
(``services.home_migration``); the last test asks through each of them. People are made up.
"""

from __future__ import annotations

import json
import logging
import pathlib
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from dataclasses import replace

import pytest

from aisquare.cli.ui import instance_gate
from aisquare.core import instances
from aisquare.core.instances import QuitRequest
from aisquare.services import home_migration, service_host

BUSY = PermissionError(13, "Access is denied")
"""What Windows says to an open of a file that is being renamed into place."""


@pytest.fixture(autouse=True)
def _no_registration_outlives_its_test(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    # The beat thread's first look asks tmux or runs `ps` (core.clipboard): not here.
    monkeypatch.setattr(instances, "attached_kind", lambda env=None: "native")
    yield
    registration = instances.this_registration()
    if registration is not None:
        registration.deregister()


@pytest.fixture
def delivered() -> list[QuitRequest]:
    return []


@pytest.fixture
def registration(delivered: list[QuitRequest]) -> instances.Registration:
    """This process registered, its quit requests handed to ``delivered``; no beat thread."""
    me = instances.describe_this_process()
    with instances.gate():
        registered = instances.register(me)
    registered.deliver_quits_to(delivered.append)
    return registered


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The beat thread's clock, moved by hand: ``clock[0]`` seconds."""
    now = [1000.0]
    monkeypatch.setattr(instances, "_clock", lambda: now[0], raising=False)
    return now


def _ask(registration: instances.Registration) -> QuitRequest:
    """Another rlx, made up, asks this one to quit; what this one should be handed."""
    asker = replace(registration.instance, id="asker", version="0.0.1", kind="ssh", pid=4242)
    instances.request_quit(registration.instance, by=asker)
    return QuitRequest(version="0.0.1", kind="ssh", host=asker.host, pid=4242)


def _look(registration: instances.Registration) -> None:
    """One poll's look, as the beat thread's loop runs it."""
    try:
        registration._look_for_quit()
    except Exception:
        instances._log.debug("a quit request could not be read", exc_info=True)


def _lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    """What the instances module logged."""
    return [record.getMessage() for record in caplog.records if record.name == instances.__name__]


def _quit_file(registration: instances.Registration) -> pathlib.Path:
    return instances.registry_dir() / f"{registration.instance.id}.quit"


def _failing(monkeypatch: pytest.MonkeyPatch, method: str, times: int | None) -> list[pathlib.Path]:
    """``pathlib.Path.<method>`` refused as busy for a ``.quit`` file, ``times`` times (or
    every time); the paths it refused, in order."""
    real = getattr(pathlib.Path, method)
    refused: list[pathlib.Path] = []

    def busy(self: pathlib.Path, *args: object, **kwargs: object) -> object:
        if self.suffix == ".quit" and (times is None or len(refused) < times):
            refused.append(self)
            raise BUSY
        return real(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, method, busy)
    return refused


def test_a_quit_request_whose_read_fails_once_is_delivered_at_the_next_look(
    registration: instances.Registration,
    delivered: list[QuitRequest],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = _ask(registration)
    refused = _failing(monkeypatch, "read_text", times=1)

    _look(registration)

    assert refused == [_quit_file(registration)], "the first read was refused"
    assert delivered == [] and _quit_file(registration).exists(), "kept for the next look"

    _look(registration)

    assert delivered == [asked], "delivered at the next look"
    assert not _quit_file(registration).exists(), "removed once it was read"


@pytest.mark.parametrize(
    "body", ["not a request", json.dumps({"kind": "ssh"})], ids=["no-json", "no-keys"]
)
def test_a_quit_request_that_is_no_request_is_removed_and_not_delivered(
    registration: instances.Registration, delivered: list[QuitRequest], body: str
) -> None:
    """Opened, and it is no request: it goes at the first look, as before, and nobody quits."""
    _quit_file(registration).write_text(body, encoding="utf-8")

    _look(registration)

    assert delivered == []
    assert not _quit_file(registration).exists()


def test_a_quit_request_that_can_never_be_read_is_removed_at_the_bound(
    registration: instances.Registration,
    delivered: list[QuitRequest],
    monkeypatch: pytest.MonkeyPatch,
    clock: list[float],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Below the bound (the longest that any asker waits) a request whose read fails stays
    for the next look; past it, nobody waits for it: it is removed as before, with one debug
    line, and never delivered, even by a read that would succeed now."""
    _ask(registration)
    refused = _failing(monkeypatch, "read_text", times=None)
    bound = getattr(instances, "UNREAD_QUIT_SECONDS", 20.0)

    with caplog.at_level(logging.DEBUG, logger=instances.__name__):
        for _ in range(3):
            _look(registration)
            clock[0] += bound / 4
        assert _quit_file(registration).exists(), "kept below the bound"
        assert len(refused) == 3, "one read a look"
        assert _lines(caplog) == [], "nothing logged below the bound"

        clock[0] += bound
        _look(registration)

    assert not _quit_file(registration).exists(), "removed past the bound"
    assert delivered == []
    assert len(_lines(caplog)) == 1, _lines(caplog)


def test_a_request_whose_removal_fails_is_delivered_at_the_look_that_removes_it(
    registration: instances.Registration,
    delivered: list[QuitRequest],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """As before this change: the file goes first, then the request is delivered. A removal
    that fails raises out of the look (the beat thread's loop logs one debug line for it, each
    look), nothing is delivered, and the next look reads the request again: it is delivered
    once, at the look whose removal succeeds."""
    asked = _ask(registration)
    _failing(monkeypatch, "unlink", times=2)

    with caplog.at_level(logging.DEBUG, logger=instances.__name__):
        _look(registration)
        _look(registration)
        assert delivered == [] and _quit_file(registration).exists(), "not removed: not yet"
        assert _lines(caplog) == ["a quit request could not be read"] * 2, "one line a look"

        _look(registration)

    assert delivered == [asked], "delivered once, at the look that removed it"
    assert not _quit_file(registration).exists()


#: Another rlx, in a process of its own: registered as ``sys.argv[2]`` of release
#: ``sys.argv[1]``, its first read of its quit request refused once as Windows refuses a file
#: being renamed into place; it quits once a request is delivered.
_BUSY_ONCE_STAND_IN = r"""
import pathlib, sys, threading
from dataclasses import replace
from aisquare.core import instances
instances.attached_kind = lambda env=None: sys.argv[2]  # its first beat keeps the kind it has
instances.POLL_SECONDS = instances.SERVICE_POLL_SECONDS = 0.02
_read, _refused = pathlib.Path.read_text, []
def _busy(self, *args, **kwargs):
    if self.suffix == ".quit" and not _refused:
        _refused.append(self)
        raise PermissionError(13, "Access is denied")
    return _read(self, *args, **kwargs)
pathlib.Path.read_text = _busy
me = replace(instances.describe_this_process(), version=sys.argv[1], kind=sys.argv[2])
with instances.gate():
    registration = instances.register(me)
asked = threading.Event()
registration.deliver_quits_to(lambda request: asked.set())
registration.start()
print("ready", flush=True)
asked.wait(30)
print("refused first:", len(_refused), flush=True)
registration.deregister()
"""

WAIT_S = 5.0
"""Each asker's wait here: a lost request runs it out; a kept one is read 0.02 s later."""


def _the_gate(other: instances.Instance, monkeypatch: pytest.MonkeyPatch) -> bool:
    registration = instance_gate.admit(ask=lambda question: True, interactive=True, wait_s=WAIT_S)
    return registration is not None


def _the_service_stop(other: instances.Instance, monkeypatch: pytest.MonkeyPatch) -> bool:
    return service_host.stop_service(timeout=WAIT_S)


def _a_window_for_the_home_move(other: instances.Instance, monkeypatch: pytest.MonkeyPatch) -> bool:
    monkeypatch.setattr(home_migration, "WINDOW_QUIT_SECONDS", WAIT_S)
    return home_migration._ask_window_to_quit(other.label)


@pytest.mark.parametrize(
    ("asker", "version", "kind"),
    [
        (_the_gate, "0.0.1", "ssh"),
        (_the_service_stop, "0.0.1", "service"),
        (_a_window_for_the_home_move, "0.0.1", "native"),
    ],
    ids=["the-gate", "the-service-stop", "a-window-for-the-home-move"],
)
def test_each_asker_is_answered_when_the_first_read_of_its_request_is_refused(
    asker: Callable[[instances.Instance, pytest.MonkeyPatch], bool],
    version: str,
    kind: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stand_in = subprocess.Popen(
        [sys.executable, "-c", _BUSY_ONCE_STAND_IN, version, kind],
        stdout=subprocess.PIPE,
        text=True,
    )
    reaped = threading.Thread(target=stand_in.wait, daemon=True)  # reaped: no zombie
    reaped.start()
    try:
        assert stand_in.stdout is not None and stand_in.stdout.readline().strip() == "ready"
        [other] = instances.live_instances()
        assert (other.pid, other.kind) == (stand_in.pid, kind)

        answered = asker(other, monkeypatch)

        reaped.join(10)
        out = stand_in.stdout.read()
    finally:
        stand_in.kill()
    assert "refused first: 1" in out, out
    assert answered, "the other rlx quit within the asker's wait"
