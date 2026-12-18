"""Reading a file a person or another program put there, which may be no file at all.

A named pipe opens only when somebody writes to it, so a plain ``open`` of one waits without
end; a device can do the same. :func:`read_regular` reads a regular file, through a link, and
refuses anything else at once, in words.
"""

from __future__ import annotations

import errno
import io
import os
import stat
from pathlib import Path
from typing import BinaryIO, Final

NOT_REGULAR: Final = "it is not a regular file"

_FLAGS: Final = (
    os.O_RDONLY
    | getattr(os, "O_NONBLOCK", 0)  # a pipe put there since the check opens at once
    | getattr(os, "O_NOCTTY", 0)
    | getattr(os, "O_BINARY", 0)
)


def open_regular(path: Path, *, asked: bool = False) -> BinaryIO:
    """``path`` open for reading its bytes, as ``path.open("rb")`` opens it, when it is a regular
    file: asked before it is opened, and again of what was opened. ``OSError`` otherwise, whose
    words are :data:`NOT_REGULAR` for a pipe, a folder, a socket or a device. ``asked``: by the
    caller, of a stat of its own (:func:`refuse_unless_regular`), or it opens a file of rlx's
    own; the open waits on nothing either way."""
    if not asked:
        refuse_unless_regular(os.stat(path), path)
    try:
        descriptor = os.open(path, _FLAGS)
    except PermissionError:  # how Windows refuses to open a folder
        refuse_unless_regular(os.stat(path), path)
        raise
    try:
        refuse_unless_regular(os.fstat(descriptor), path)
        return os.fdopen(descriptor, "rb")
    except BaseException:
        os.close(descriptor)
        raise


def read_regular(path: Path) -> bytes:
    """The bytes of the regular file at ``path`` (:func:`open_regular`)."""
    with open_regular(path) as handle:
        return handle.read()


def read_regular_text(path: Path) -> str:
    """The UTF-8 text of the regular file at ``path``, its line ends read as
    ``path.read_text`` reads them."""
    with io.TextIOWrapper(open_regular(path), encoding="utf-8") as handle:
        return handle.read()


def refuse_unless_regular(info: os.stat_result, path: Path) -> None:
    """``OSError`` (:data:`NOT_REGULAR`) unless ``info``, ``path``'s stat, is a regular file's."""
    if not stat.S_ISREG(info.st_mode):
        code = errno.EISDIR if stat.S_ISDIR(info.st_mode) else errno.EINVAL
        raise OSError(code, NOT_REGULAR, str(path))
