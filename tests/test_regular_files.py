"""A settings or marker file that is a pipe or a folder is refused at once, never waited on."""

from __future__ import annotations

import contextlib
import os
import stat
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from aisquare.core import agents, parsed_files, regular_files
from aisquare.core import claude_sharing as sharing
from tests.fsperms import can_symlink

KINDS = ["folder"] if sys.platform == "win32" else ["folder", "pipe"]


def put_no_file(path: Path, kind: str) -> None:
    """What no reader may wait on, at ``path``."""
    path.unlink(missing_ok=True)
    if sys.platform != "win32" and kind == "pipe":
        os.mkfifo(path)
    else:
        path.mkdir()


def in_time(call: Callable[[], Any], *pipes: Path, limit_s: float = 10.0) -> Any:
    """``call()``'s answer or error, failing the test when it has not come in ``limit_s``: a
    call that waits on one of ``pipes`` is let go by writing to it, so no thread stays."""
    answers: list[Any] = []

    def run() -> None:
        try:
            answers.append((call(), None))
        except BaseException as exc:
            answers.append((None, exc))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(limit_s)
    waited = thread.is_alive()
    for _ in range(50):
        if not thread.is_alive():
            break
        for pipe in pipes:
            if sys.platform != "win32" and pipe.exists() and stat.S_ISFIFO(pipe.stat().st_mode):
                with contextlib.suppress(OSError):  # nobody reads it just now
                    os.close(os.open(pipe, os.O_WRONLY | os.O_NONBLOCK))
        thread.join(0.1)
    assert not waited, "it waited on a file that is none"
    answer, error = answers[0]
    if error is not None:
        raise error
    return answer


@pytest.fixture(params=KINDS)
def no_file(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Path]:
    path = tmp_path / "settings.json"
    put_no_file(path, request.param)
    yield path


def test_a_regular_file_is_read_as_it_is_and_a_missing_one_is_missing(tmp_path: Path) -> None:
    path = tmp_path / "a"
    path.write_bytes(b"one\r\ntwo\x1a\n")
    assert regular_files.read_regular(path) == b"one\r\ntwo\x1a\n"
    if can_symlink():
        (tmp_path / "link").symlink_to(path)
        assert regular_files.read_regular(tmp_path / "link") == path.read_bytes()
    with pytest.raises(FileNotFoundError):
        regular_files.read_regular(tmp_path / "none")


@pytest.mark.parametrize(
    "read",
    [
        pytest.param(regular_files.read_regular, id="read_regular"),
        pytest.param(agents.read_settings, id="hook-writers"),
        pytest.param(agents.settings_for_write, id="settings_for_write"),
        pytest.param(lambda path: sharing.read_settings(path, "it"), id="sharing"),
        pytest.param(lambda path: parsed_files.parsed(path, parsed_files.json_object), id="parsed"),
        pytest.param(parsed_files.read_signed, id="markers"),
    ],
)
def test_every_settings_reader_refuses_what_is_no_file_in_words(
    no_file: Path, read: Callable[[Path], Any]
) -> None:
    with pytest.raises((OSError, ValueError, sharing.SharingError), match="not a regular file"):
        in_time(lambda: read(no_file), no_file)


@pytest.mark.skipif(sys.platform == "win32", reason="needs named pipes")
def test_a_pipe_put_there_after_the_check_is_not_waited_on_either(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "settings.json"
    path.write_text("{}", encoding="utf-8")
    checks: list[os.stat_result] = []
    real = regular_files.refuse_unless_regular

    def swapped(info: os.stat_result, where: Path) -> None:
        real(info, where)
        if not checks:  # it was a file when it was asked about
            put_no_file(path, "pipe")
        checks.append(info)

    monkeypatch.setattr(regular_files, "refuse_unless_regular", swapped)
    with pytest.raises(OSError, match="not a regular file"):
        in_time(lambda: regular_files.read_regular(path), path)


def test_a_folder_the_system_will_not_open_is_still_said_in_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows refuses to open a folder at all, with "Permission denied": the same words there,
    and a file that may not be read keeps its own."""
    real = os.open

    def as_on_windows(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if os.path.isdir(path) or os.path.basename(path) == "locked":
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, flags, *args, **kwargs)

    (tmp_path / "locked").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(os, "open", as_on_windows)
    with pytest.raises(OSError, match="not a regular file"):
        regular_files.open_regular(tmp_path, asked=True)
    with pytest.raises(PermissionError, match="Permission denied"):
        regular_files.open_regular(tmp_path / "locked")
