"""Which of Claude Code's auto-memory facts a tool call opened or wrote (MS1, #179).

Claude Code loads the index (``MEMORY.md``) into every session and a fact's own file only when
the agent opens it, so the calls that open one are the only sign a fact is of use. The Stop
hook's reader (:mod:`claude_usage`) asks this of each call it already reads; nothing here reads a
fact, and nothing writes one.

Agents open facts in three ways, in this order of use (measured over 1,175 sessions): the
shell with the folder in a variable or after ``cd`` (``M=…/memory; cat $M/a.md``), the shell
with a fact's whole path, and ``Read``. The first names no path, so its words are looked up
among the files the folder holds.
"""

from __future__ import annotations

import contextlib
import os
import re
from typing import Any

from aisquare.core.usage import MemoryKind

INDEX = "MEMORY.md"

#: A fact's folder: ``projects/<key>/memory`` in an account's config dir, or the one directory
#: the accounts share (``ClaudeSharedMemory``), whatever is before it.
_FOLDER = r"(?:projects/[^/\s\"'`;|&<>()$*]+/memory|claude-shared/memory/[^/\s\"'`;|&<>()$*]+)"
#: A whole path that ends in a fact's folder. Only ever matched against ONE path
#: (``fullmatch``): searched for in a command, its optional run before the folder was tried again
#: from every slash, and one long slash-dense word took seconds in the Stop hook (MS1 round 2,
#: reviewer-ms1's finding 4). :func:`_places` finds the same paths in one pass.
_PLACE = re.compile(
    r"(?:~|\$HOME|\$\{HOME\}|[A-Za-z]:)?/(?:[^\s\"'`;|&<>()$*]*/)?" + _FOLDER + r"(?![\w.\-])"
)
#: A run of what a path may hold in a command: no blank, quote, separator or expansion.
_PATH_RUN = re.compile(r"[^\s\"'`;|&<>()$*]+")
#: Where a fact's folder begins, after a slash: a lookahead, so folders that overlap are all seen.
_FOLDER_AT = re.compile(r"(?<=/)(?=(" + _FOLDER + r")(?![\w.\-]))")
_WORD = re.compile(r"[\w.\-]+")
#: A command that prints what it is given; ``ls`` and ``wc`` name a file and show none of it.
_READS = re.compile(
    r"(?:^|[\s;|&(`])(?:cat|head|tail|sed|awk|perl|grep|egrep|rg|less|more|bat|nl|diff|python3?)\b"
)
_WRITERS = r"(?:>>?|\btee\b|\bsed\s+-i|\bperl\s+-\S*i|\brm\b|\bmv\b|\bcp\b|\btouch\b)"
_EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit"})


def touched(name: str, tool_input: Any) -> list[tuple[str, MemoryKind]]:
    """Each fact the call ``name`` with ``tool_input`` opened or wrote, as ``(path, kind)``,
    once each; none for a call that names no memory folder, and never the index.

    Never raises: a call it cannot read (a path the system refuses, say, with a NUL in it) is
    one that touched nothing. Raised, it cost the whole turn's usage record, and the next Stop
    read the same bytes and failed the same way (MS1 round 2, reviewer-ms1's finding 3)."""
    try:
        return _touched(name, tool_input)
    except Exception:  # the record of memory use never costs the usage record
        return []


def _touched(name: str, tool_input: Any) -> list[tuple[str, MemoryKind]]:
    if not isinstance(tool_input, dict):
        return []
    if name == "Read" or name in _EDIT_TOOLS:
        path = tool_input.get("file_path")
        if not isinstance(path, str):
            return []
        folder, _, fact = path.replace("\\", "/").rpartition("/")
        if fact == INDEX or not fact.endswith(".md") or not _PLACE.fullmatch(folder):
            return []
        return [(path, "open" if name == "Read" else "edit")]
    command = tool_input.get("command") if name == "Bash" else None
    if not isinstance(command, str) or "/memory" not in command:
        return []
    return _in_command(command)


def _in_command(command: str) -> list[tuple[str, MemoryKind]]:
    found: dict[str, MemoryKind] = {}
    reads = bool(_READS.search(command))
    for place in dict.fromkeys(_places(command)):
        folder = _expanded(place)
        facts = _facts(folder)
        named = set(re.findall(re.escape(place) + r"[\"']?/([\w.\-]+\.md)\b", command))
        for word in _WORD.findall(command):
            stem = word.removesuffix(".md")
            # A bare word is a fact's name only as a loop spells one (`for f in a-b c-d`): a
            # one-word file name is any word of any command.
            if stem in facts and (word != stem or "-" in stem or "_" in stem):
                named.add(f"{stem}.md")
        for fact in sorted(named - {INDEX}):
            if _written(command, fact):
                found[f"{folder}/{fact}"] = "edit"
            elif reads:
                found[f"{folder}/{fact}"] = "open"
    return list(found.items())


def _places(command: str) -> list[str]:
    """Each path in ``command`` that ends in a fact's folder, in order: what
    ``_PLACE.findall(command)`` finds, in one pass over it.

    A path is a run of path characters. In one run, the place begins at its first slash (or the
    ``~``, ``$HOME``, ``${HOME}`` or drive just before it) and ends where its LAST folder does,
    as the pattern's greedy run before the folder took it; the run holds no other."""
    found = []
    for run in _PATH_RUN.finditer(command):
        start, end = run.span()
        folders = list(_FOLDER_AT.finditer(command, start, end))
        if not folders:
            continue
        last = folders[-1]
        slash = command.index("/", start, end)
        found.append(command[_prefixed(command, start, slash) : last.start() + len(last[1])])
    return found


def _prefixed(command: str, start: int, slash: int) -> int:
    """Where a path whose first slash is at ``slash`` begins, its run beginning at ``start``:
    at a ``$HOME`` or ``${HOME}`` (whose ``$`` ends the run before it), a ``~`` or a drive."""
    head = command[start:slash]
    if head in ("HOME", "{HOME}") and start > 0 and command[start - 1] == "$":
        return start - 1
    if head.endswith("~"):
        return slash - 1
    if len(head) >= 2 and head[-1] == ":" and head[-2].isascii() and head[-2].isalpha():
        return slash - 2
    return slash


def _written(command: str, fact: str) -> bool:
    """Whether ``command`` writes ``fact`` rather than reads it: a redirection, or a command
    that changes files, in front of its name in the same simple command.

    One pass: searched as a writer followed by the name, every writer was followed to the end of
    its command, and a long one with many ``>`` took seconds (MS1 round 2). A writer's word
    inside the fact's own name (the ``rm`` of ``a-rm.md``) is no writer."""
    scan = re.compile(
        r"(?P<end>[;|&\n<])|(?<![\w.\-])(?P<fact>"
        + re.escape(fact)
        + r")\b|(?P<w>"
        + _WRITERS
        + ")"
    )
    writing = False
    for found in scan.finditer(command):
        if found.lastgroup == "end":
            writing = False
        elif found.lastgroup == "w":
            writing = True
        elif writing:
            return True
    return False


def _expanded(place: str) -> str:
    home = os.path.expanduser("~")
    for prefix in ("~", "${HOME}", "$HOME"):
        if place.startswith(prefix + "/"):
            return home + place[len(prefix) :]
    return place


def _facts(folder: str) -> frozenset[str]:
    """The names of the facts in ``folder``, without ``.md``: a listing, never a read."""
    with contextlib.suppress(OSError, ValueError):  # ValueError: a NUL in the path
        return frozenset(
            entry.removesuffix(".md") for entry in os.listdir(folder) if entry.endswith(".md")
        )
    return frozenset()


__all__ = ["INDEX", "touched"]
