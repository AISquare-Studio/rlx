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
_PLACE = re.compile(
    r"(?:~|\$HOME|\$\{HOME\}|[A-Za-z]:)?/(?:[^\s\"'`;|&<>()$*]*/)?" + _FOLDER + r"(?![\w.\-])"
)
_WORD = re.compile(r"[\w.\-]+")
#: A command that prints what it is given; ``ls`` and ``wc`` name a file and show none of it.
_READS = re.compile(
    r"(?:^|[\s;|&(`])(?:cat|head|tail|sed|awk|perl|grep|egrep|rg|less|more|bat|nl|diff|python3?)\b"
)
_WRITERS = r"(?:>>?|\btee\b|\bsed\s+-i|\bperl\s+-\S*i|\brm\b|\bmv\b|\bcp\b|\btouch\b)"
_EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit"})


def touched(name: str, tool_input: Any) -> list[tuple[str, MemoryKind]]:
    """Each fact the call ``name`` with ``tool_input`` opened or wrote, as ``(path, kind)``,
    once each; none for a call that names no memory folder, and never the index."""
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
    for place in dict.fromkeys(_PLACE.findall(command)):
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


def _written(command: str, fact: str) -> bool:
    """Whether ``command`` writes ``fact`` rather than reads it: a redirection, or a command
    that changes files, in front of its name in the same simple command."""
    name = re.escape(fact)
    return bool(re.search(_WRITERS + r"[^;|&\n<]*(?<![\w.\-])" + name + r"\b", command))


def _expanded(place: str) -> str:
    home = os.path.expanduser("~")
    for prefix in ("~", "${HOME}", "$HOME"):
        if place.startswith(prefix + "/"):
            return home + place[len(prefix) :]
    return place


def _facts(folder: str) -> frozenset[str]:
    """The names of the facts in ``folder``, without ``.md``: a listing, never a read."""
    with contextlib.suppress(OSError):
        return frozenset(
            entry.removesuffix(".md") for entry in os.listdir(folder) if entry.endswith(".md")
        )
    return frozenset()


__all__ = ["INDEX", "touched"]
