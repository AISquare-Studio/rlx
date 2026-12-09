"""SH1: what the explainability outbox writes is this account's alone, whatever the umask.

A spooled record holds scrubbed prompt and note text. Written at the umask default (0644 in a
0755 folder), any other local account could read it: the CodeQL triage of #545, hardening
point 2. Every file the outbox writes is created 0600 by the ``open`` that makes it, before
its first byte, and every folder it creates is 0700.

POSIX file modes, skipped on Windows as ``test_atomic.py``'s are: there the bits mean only
"not read-only", and a file takes the DACL its folder hands down.
"""

from __future__ import annotations

import errno
import os
import sqlite3
import stat
import sys
import types
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from aisquare.core import outbox, paths
from aisquare.core.config import ExplainabilitySettings
from aisquare.services import explainability, explainability_ops


def _bits(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _spool() -> None:
    assert outbox.enqueue({"kind": "prompt", "text": "scrubbed prompt text"}) is not None
    assert len(list(outbox.queue_dir().glob("*.json"))) == 1


def _native() -> None:
    with outbox.retry_batch() as batch:
        assert batch.enqueue({"kind": "native_event"}, "event-1") is True
        # SQLite writes its rollback journal beside the receipts while the transaction
        # is open, and gives it the database file's bits.
        journals = list(outbox.root().glob("native-receipts.sqlite-*"))
        assert journals and {path.name: _bits(path) for path in journals} == {
            path.name: 0o600 for path in journals
        }
    assert (outbox.root() / "native-receipts.sqlite").is_file()
    assert len(list(outbox.queue_dir().glob("native-*.json"))) == 1


def _dead_letter() -> None:
    spooled = outbox.enqueue({"kind": "prompt", "text": "scrubbed prompt text"})
    assert spooled is not None
    claimed = outbox.claim(spooled)
    assert claimed is not None
    dead = outbox.mark_dead(claimed, "the gateway refused it")
    assert dead is not None and dead.parent == outbox.dead_dir()


def _sent_counter() -> None:
    for _ in range(2):  # the first creates the counter, the second rewrites it
        spooled = outbox.enqueue({"kind": "prompt"})
        assert spooled is not None
        claimed = outbox.claim(spooled)
        assert claimed is not None
        outbox.mark_sent(claimed)
    assert outbox.counts().sent == 2


def _last_error() -> None:
    outbox.report_failure(OSError(errno.ENOSPC, "fixture full disk"))
    assert (outbox.root() / "last-error.json").is_file()


def _join_log() -> None:
    """The board-session-to-Run join log, appended under the outbox's root."""
    for n in range(2):  # the first creates the log, the second appends to it
        assert explainability.record_join(session_id=f"board-{n}", pipeline_id=f"run-{n}") is None
    assert len(explainability.join_records()) == 2
    assert paths.explainability_joins_path().parent == outbox.root()


def _sdk_inbox() -> None:
    """The SDK's inbox, opened as its ``InboxWriter`` opens it (PyPI ``aisquare`` 1.3.0,
    ``aisquare/explainability/inbox.py``): ``sqlite3.connect`` where the variable says, WAL,
    ``CREATE TABLE IF NOT EXISTS``. It holds the spans on their way to the gateway."""
    sidecars: dict[str, int] = {}

    def init_from_env(**_: object) -> None:
        database = Path(os.environ[explainability.SDK_INBOX_ENV_VAR])
        connection = sqlite3.connect(database)
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("CREATE TABLE IF NOT EXISTS inbox (trace_id TEXT, payload TEXT)")
            connection.execute("INSERT INTO inbox VALUES ('trace-1', 'a span')")
            connection.commit()
            for sidecar in database.parent.glob(f"{database.name}-*"):  # the WAL and its index
                sidecars[sidecar.name] = _bits(sidecar)
        finally:
            connection.close()

    sdk = types.ModuleType(explainability.SDK_MODULE)
    sdk.init_from_env = init_from_env  # type: ignore[attr-defined]
    with pytest.MonkeyPatch.context() as patch:
        for name in (
            explainability.SDK_INBOX_ENV_VAR,
            explainability.GATEWAY_ENV_VAR,
            explainability.KEY_ENV_VAR,
        ):
            patch.setenv(name, "")  # so each is put back as it was, unset
        patch.delenv(explainability.SDK_INBOX_ENV_VAR)
        patch.setitem(sys.modules, explainability.SDK_MODULE, sdk)
        explainability._init_sdk("https://g.example", "fixture-key")
    assert sidecars and sidecars == {name: 0o600 for name in sidecars}
    assert (outbox.root() / "inbox.db").is_file()


WRITERS: dict[str, Callable[[], None]] = {
    "spool": _spool,
    "native-receipts": _native,
    "dead-letter": _dead_letter,
    "sent-counter": _sent_counter,
    "last-error": _last_error,
    "join-log": _join_log,
    "sdk-inbox": _sdk_inbox,
}


@pytest.fixture
def umask_022() -> Iterator[None]:
    """The common default, which leaves a new file 0644 and a new folder 0755."""
    previous = os.umask(0o022)
    try:
        yield
    finally:
        os.umask(previous)


@pytest.fixture
def creations(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Every file opened to be created under the outbox, with its bits the moment it opened:
    empty, before its first byte."""
    seen: dict[str, int] = {}
    real = os.open

    def spy(path: Any, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        fd = real(path, flags, mode, dir_fd=dir_fd)
        if flags & os.O_CREAT and outbox.root() in Path(os.fspath(path)).parents:
            seen[os.fspath(path)] = stat.S_IMODE(os.fstat(fd).st_mode)
        return fd

    monkeypatch.setattr(os, "open", spy)
    return seen


@pytest.fixture
def chmods(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every chmod of a path under the outbox: bits set after a write would be a window."""
    calls: list[str] = []
    for name in ("chmod", "fchmod", "lchmod"):
        real = getattr(os, name, None)
        if real is None:
            continue

        def spy(target: Any, *args: Any, _real: Any = real, **kwargs: Any) -> None:
            if isinstance(target, int) or outbox.root() in Path(os.fspath(target)).parents:
                calls.append(repr(target))
            _real(target, *args, **kwargs)

        monkeypatch.setattr(os, name, spy)
    return calls


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
@pytest.mark.parametrize("writer", list(WRITERS.values()), ids=list(WRITERS))
def test_each_outbox_writer_leaves_owner_only_files_and_folders(
    writer: Callable[[], None], umask_022: None
) -> None:
    writer()
    top = outbox.root()
    everything = [top, *top.rglob("*")]
    assert any(path.is_file() for path in everything)
    wider = {
        str(path.relative_to(top)): oct(_bits(path))
        for path in everything
        if _bits(path) != (0o700 if path.is_dir() else 0o600)
    }
    assert wider == {}


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
@pytest.mark.parametrize("writer", list(WRITERS.values()), ids=list(WRITERS))
def test_each_outbox_file_is_owner_only_before_its_first_byte(
    writer: Callable[[], None], umask_022: None, creations: dict[str, int], chmods: list[str]
) -> None:
    """Created restricted, never restricted afterwards: a file chmodded after its write held
    the text under the umask's bits until then, and for good if the writer died first."""
    writer()
    assert creations, "no file under the outbox was created by an open that sets its bits"
    assert {name: oct(bits) for name, bits in creations.items()} == {
        name: oct(0o600) for name in creations
    }
    assert chmods == []


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_the_doctors_probe_of_the_queue_leaves_its_folders_owner_only(umask_022: None) -> None:
    """``aisquare explainability doctor`` probes the queue with a write and a rename, and on
    a home no record was spooled to yet it is what creates the root and ``queue/``. They
    are 0700 as the spool's own writes make them, and the probe leaves nothing behind."""
    check = explainability_ops._check_outbox(ExplainabilitySettings(enabled=True, ship=True))
    assert check.status == "ok", check
    top = outbox.root()
    assert {str(path.relative_to(top)): oct(_bits(path)) for path in [top, *top.rglob("*")]} == {
        ".": oct(0o700),
        "queue": oct(0o700),
    }


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_a_writer_killed_mid_write_leaves_no_partial_and_the_next_write_lands(
    umask_022: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The staging file is this write's own: a failed rename removes it, and the retry of a
    native record (the same target name) creates a fresh one rather than opening it."""
    real = Path.replace

    def interrupted(self: Path, target: Any) -> Path:
        raise KeyboardInterrupt

    monkeypatch.setattr(Path, "replace", interrupted)
    with pytest.raises(KeyboardInterrupt):
        outbox.enqueue_retryable({"kind": "native_event"}, filename="native-fixture.json")
    assert list(outbox.queue_dir().iterdir()) == []

    monkeypatch.setattr(Path, "replace", real)
    landed = outbox.enqueue_retryable({"kind": "native_event"}, filename="native-fixture.json")
    assert landed is not None and _bits(landed) == 0o600
    assert [path.name for path in outbox.queue_dir().iterdir()] == ["native-fixture.json"]
