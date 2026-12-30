"""Whether one tool call is one a confined session may make (``AgentAdapter.confined_args``).

A session is confined to a few commands and a few files: *Your week*'s agent
(``services.share.maker``), which runs on the person's own account and so under their own
settings. What their settings allow every session, a ``Bash(open:*)`` or a ``Read(~/**)``, they
would allow this one too, so rlx is asked before each call and says no to the rest
(``aisquare hook held``). An adapter reads its agent's call and asks here about the words in it.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from pathlib import Path

_PLAIN = re.compile(r"(?: [A-Za-z0-9_./:=-]+)*")
"""What may follow a command's own words: more words, with nothing in them that a shell acts on.
No operator, quote, expansion, redirection or second line."""


def is_one_of_these_commands(line: object, commands: Sequence[str]) -> bool:
    """Whether ``line`` runs one of ``commands`` and nothing else."""
    if not isinstance(line, str):
        return False
    said = line.strip(" ")
    return any(
        said.startswith(command) and _PLAIN.fullmatch(said[len(command) :]) is not None
        for command in commands
    )


def is_one_of_these_files(named: object, files: Sequence[Path], cwd: object) -> bool:
    """Whether ``named``, as the agent spells a path in ``cwd``, is one of ``files`` itself: not a
    link in its place, which would be another file."""
    if not isinstance(named, str) or not named:
        return False
    target = Path(named)
    if not target.is_absolute():
        if not isinstance(cwd, str) or not cwd:
            return False
        target = Path(cwd) / target
    try:
        if target.is_symlink():
            return False
        real = os.path.normcase(target.resolve())
        return any(real == os.path.normcase(file.resolve()) for file in files)
    except (OSError, RuntimeError, ValueError):
        return False
