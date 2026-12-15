"""#99: what a brain's first requests would pay for is paid before it says hello.

rlxd starts a brain again that answers a ``usage`` later than 2 s, and gives its hello 30. A
fresh process's first ``usage`` is many times its second, so on a loaded machine one that was
started again missed the same deadline, and the next one too.
"""

from __future__ import annotations

import io
import json
import sqlite3
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

from aisquare.core import paths, store
from aisquare.core.store import store_session
from aisquare.services import brain
from tests.test_brain import HELLO, _request


class _Recorded(io.BytesIO):
    """The brain's stdout, each frame's ``type`` added to ``order`` as it is written."""

    def __init__(self, order: list[str]) -> None:
        super().__init__()
        self.order = order

    def write(self, data: Any) -> int:
        self.order += [json.loads(line)["type"] for line in bytes(data).splitlines()]
        return super().write(data)


@pytest.fixture
def order(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What a brain did, in order: its frames, ``baseline``, and each ``usage`` it read."""
    seen: list[str] = []
    real = brain.take_baseline

    def baseline() -> None:
        seen.append("baseline")
        real()

    monkeypatch.setattr(brain, "take_baseline", baseline)
    return seen


def _serve(
    order: list[str], *frames: Mapping[str, Any], usage: Callable[[], None] = lambda: None
) -> int:
    def read(params: Mapping[str, Any]) -> dict[str, Any]:
        order.append("usage")
        usage()
        return {"accounts": []}

    raw = b"".join(json.dumps(frame).encode() + b"\n" for frame in frames)
    methods = {**brain.METHODS, "usage": read}
    return brain.serve(brain.Channel(io.BytesIO(raw), _Recorded(order)), methods)


def _made() -> None:
    """The home's store, as any rlx command makes it."""
    with store_session():
        pass


def _files(home: Path) -> dict[str, int]:
    return {str(p.relative_to(home)): p.lstat().st_mtime_ns for p in home.rglob("*")}


def test_the_cold_work_is_done_before_the_hello(order: list[str]) -> None:
    """The baseline first, so what the read leaves in rlx's modules is no hook's to start from."""
    _made()
    assert _serve(order, HELLO, _request(1, "usage")) == 0
    assert order == ["baseline", "usage", "hello", "accepted", "usage", "reply"]


def test_a_home_with_no_store_is_left_with_none(order: list[str]) -> None:
    """``usage`` makes the store: never at a brain's start, which nobody asked anything of. The
    baseline is taken all the same."""
    home = paths.ensure_home()
    before = _files(home)
    assert not paths.db_path().exists(), "the premise"
    assert _serve(order, HELLO) == 0
    assert order == ["baseline", "hello"]
    assert _files(home) == before


def test_an_older_store_is_not_upgraded_by_a_brains_start(order: list[str]) -> None:
    _made()
    with sqlite3.connect(paths.db_path()) as db:
        db.execute("PRAGMA journal_mode = DELETE")
        db.execute(f"PRAGMA user_version = {store.SCHEMA_VERSION - 1}")
    db.close()
    assert _serve(order, HELLO) == 0
    assert order == ["baseline", "hello"]


def test_with_a_store_the_real_read_writes_nothing(order: list[str]) -> None:
    _made()
    home = paths.aisquare_home()
    before = {name: at for name, at in _files(home).items() if not name.endswith(("-shm", "-wal"))}
    raw = json.dumps(HELLO).encode() + b"\n"
    assert brain.serve(brain.Channel(io.BytesIO(raw), _Recorded(order))) == 0
    after = {name: at for name, at in _files(home).items() if not name.endswith(("-shm", "-wal"))}
    assert after == before and order == ["baseline", "hello"]


def test_a_read_that_fails_costs_the_warmth_and_not_the_hello(
    order: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    _made()

    def broken() -> None:
        raise OSError("the disk is gone")

    assert _serve(order, HELLO, _request(1, "ping"), usage=broken) == 0
    assert order == ["baseline", "usage", "hello", "accepted", "reply"]
    assert "the first usage was not read: OSError: the disk is gone" in capsys.readouterr().err


def test_an_rlxd_it_does_not_speak_to_is_refused_before_any_of_it(order: list[str]) -> None:
    _made()
    assert _serve(order, {**HELLO, "protocol": 99}) == 3
    assert order == ["refused"]


@pytest.mark.parametrize(
    ("written", "current"),
    [
        (None, False),
        (b"", False),
        (b"SQLite format 3\0" + bytes(44) + (10_000).to_bytes(4, "big"), True),
        (b"SQLite format 3\0" + bytes(48), False),
        (b"something else\0\0" + bytes(44) + (10_000).to_bytes(4, "big"), False),
    ],
    ids=["no file", "an empty one", "a later schema", "no schema yet", "not a store"],
)
def test_a_store_is_known_current_by_its_header(
    tmp_path: Path, written: bytes | None, current: bool
) -> None:
    path = tmp_path / "rlx.db"
    if written is not None:
        path.write_bytes(written)
    assert store.is_current(path) is current


def test_a_store_just_made_is_current(tmp_path: Path) -> None:
    """Once its write-ahead log is folded in, as the last connection's close does."""
    assert not store.is_current(paths.db_path())
    _made()
    assert store.is_current(paths.db_path())
