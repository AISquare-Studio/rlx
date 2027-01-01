"""Two names of one folder exchanged in one step: nobody ever finds either of them missing.

macOS's ``renamex_np(RENAME_SWAP)`` and Linux's ``renameat2(RENAME_EXCHANGE)``, which Python has
no name for. Not every file system can: :func:`can_exchange` tries it.
"""

from __future__ import annotations

import ctypes
import errno
import os
import sys
import tempfile
from pathlib import Path


def exchange(one: Path, other: Path) -> None:
    """``one`` is what ``other`` was, and the other way round. Raises ``OSError`` with nothing
    changed."""
    a, b = os.fsencode(one), os.fsencode(other)
    libc = ctypes.CDLL(None, use_errno=True)
    failed: int
    try:
        if sys.platform == "darwin":
            failed = libc.renamex_np(a, b, ctypes.c_uint(0x02))
        elif sys.platform == "linux":
            here = ctypes.c_int(-100)  # AT_FDCWD: both paths are whole
            failed = libc.renameat2(here, a, here, b, ctypes.c_uint(0x02))
        else:
            raise OSError(errno.ENOTSUP, os.strerror(errno.ENOTSUP), str(one))
    except AttributeError as exc:  # a C library without it
        raise OSError(errno.ENOTSUP, os.strerror(errno.ENOTSUP), str(one)) from exc
    if failed:
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number), str(one))


def can_exchange(folder: Path) -> bool:
    """Whether a folder and a link in ``folder`` can be exchanged, by trying."""
    try:
        with tempfile.TemporaryDirectory(prefix=".rlx-try-", dir=folder) as made:
            real, link = Path(made, "real"), Path(made, "link")
            real.mkdir()
            link.symlink_to("elsewhere")
            exchange(real, link)
            return real.is_symlink() and link.is_dir()
    except OSError:
        return False
