"""The tmux servers of one live test (``tests/live_tmux.py``), found and ended by pid: by the
test's own end, and by this file run as a process of its own, which outlives a test process that
is killed (a timeout, a gate's SIGTERM) and ends them then. Standard library alone: it is started
once a test."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time

KILL: int = getattr(signal, "SIGKILL", signal.SIGTERM)
"""SIGKILL, a name Windows' Python does not have."""


def servers(folder: str) -> dict[int, str]:
    """The tmux servers on a socket in ``folder``, by pid, each with its command line, which
    names the socket: so with or without the socket's file, once the folder is gone.

    A pane's process is one of them from tmux's fork for it to its exec: until then it has the
    server's command line. It is the test's own as well, and :func:`end` may end it."""
    listed = subprocess.run(
        ["/bin/ps", "-axww", "-o", "pid=,command="], capture_output=True, check=False
    ).stdout
    found: dict[int, str] = {}
    # Any process of the machine may have bytes that are no UTF-8 on its command line.
    for line in os.fsdecode(listed).splitlines():
        pid, _, command = line.strip().partition(" ")
        words = command.split()
        if (
            pid.isdigit()
            and len(words) > 2
            and os.path.basename(words[0].rstrip(":")) == "tmux"
            and words[1] == "-S"
            and os.path.dirname(words[2]) == folder
        ):
            found[int(pid)] = command
    return found


def end(folder: str) -> dict[int, str]:
    """End every one of :func:`servers`, each read again before it is signalled; those left."""
    for sign in (signal.SIGTERM, KILL):
        for pid in servers(folder):
            try:
                os.kill(pid, sign)
            except ProcessLookupError:
                continue
        deadline = time.monotonic() + 5
        while servers(folder):
            if time.monotonic() > deadline:
                break
            time.sleep(0.05)
        else:
            return {}
    return servers(folder)


if __name__ == "__main__":
    sys.stdin.read()  # nothing is ever sent: it ends with the test's process, however that ends
    sys.exit(1 if end(sys.argv[1]) else 0)
