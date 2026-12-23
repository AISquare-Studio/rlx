"""Which of Claude Code's auto-memory facts a tool call opened or wrote (MS1, #179).

Claude Code loads the index (``MEMORY.md``) into every session and a fact's own file only when
the agent opens it, so the calls that open one are the only sign a fact is of use. The Stop
hook's reader (:mod:`claude_usage`) asks this of each call it already reads; nothing here reads a
fact, and nothing writes one.

Agents open facts in three ways, in this order of use (measured over 1,175 sessions): the
shell with the folder in a variable or after ``cd`` (``M=…/memory; cat $M/a.md``), the shell
with a fact's whole path, and ``Read``. The first names no path, so its words are looked up
among the files the folder holds.

On Windows (:func:`_memory_on_windows`, asked at each call) a path takes either slash, often both
in one (``C:\\Users\\me\\.claude\\projects\\C--repo\\memory/a.md``), its folders and files are the
same in any case, and Git Bash's ``/c/Users/…`` is drive C:. Elsewhere a path is read as before:
``/`` alone, as Claude Code writes it, where a ``\\`` in a shell's word is an escape.
"""

from __future__ import annotations

import contextlib
import os
import re
import sys
from typing import Any, NamedTuple

from aisquare.core.usage import MemoryKind

INDEX = "MEMORY.md"

#: A run of what a path may hold in a command: no blank, quote, separator or expansion.
_PATH_RUN = re.compile(r"[^\s\"'`;|&<>()$*]+")
#: Git Bash's spelling of a drive at a path's start (``/c/Users/…``), which Windows does not take.
_MSYS_DRIVE = re.compile(r"/([A-Za-z])(?=[/\\])")
_WORD = re.compile(r"[\w.\-]+")
#: A command that prints what it is given; ``ls`` and ``wc`` name a file and show none of it.
_READS = re.compile(
    r"(?:^|[\s;|&(`])(?:cat|head|tail|sed|awk|perl|grep|egrep|rg|less|more|bat|nl|diff|python3?)\b"
)
_WRITERS = r"(?:>>?|\btee\b|\bsed\s+-i|\bperl\s+-\S*i|\brm\b|\bmv\b|\bcp\b|\btouch\b)"
_EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit"})


class _FolderPatterns(NamedTuple):
    """The patterns for a path to a fact's folder: as Claude Code writes one, or as Windows."""

    place: re.Pattern[str]
    at: re.Pattern[str]
    #: A path's first separator.
    first: re.Pattern[str]
    #: What every command that names a fact's folder holds: the cheap test before any other.
    memory: re.Pattern[str]
    #: The variables a path may begin with for the home, without their ``$``.
    homes: tuple[str, ...]


def _folder_patterns(windows: bool) -> _FolderPatterns:
    """A fact's folder is ``projects/<key>/memory`` in an account's config dir, or the one
    directory the accounts share (``ClaudeSharedMemory``), whatever is before it.

    ``place`` is a whole path that ends in one. It is only ever matched against ONE path
    (``fullmatch``): searched for in a command, its optional run before the folder was tried again
    from every slash, and one long slash-dense word took seconds in the Stop hook (MS1 round 2,
    reviewer-ms1's finding 4). ``at`` is where one begins, after a slash: a lookahead, so folders
    that overlap are all seen, which :func:`_places` reads to find the same paths in one pass."""
    sep = r"[/\\]" if windows else "/"
    name = (r"[^/\\" if windows else "[^/") + r"\s\"'`;|&<>()$*]+"
    projects, memory, shared = (
        f"(?i:{word})" if windows else word for word in ("projects", "memory", "claude-shared")
    )
    folder = rf"(?:{projects}{sep}{name}{sep}{memory}|{shared}{sep}{memory}{sep}{name})"
    # Git Bash also hands an agent Windows' own home, as $USERPROFILE (C:\Users\me).
    homes = ("HOME", "{HOME}", "USERPROFILE", "{USERPROFILE}") if windows else ("HOME", "{HOME}")
    home = "|".join(re.escape("$" + variable) for variable in homes)
    place = rf"(?:~|{home}|[A-Za-z]:)?{sep}(?:[^\s\"'`;|&<>()$*]*{sep})?{folder}"
    return _FolderPatterns(
        place=re.compile(place + r"(?![\w.\-])"),
        at=re.compile(rf"(?<={sep})(?=({folder})(?![\w.\-]))"),
        first=re.compile(sep),
        memory=re.compile(sep + "memory", re.IGNORECASE if windows else 0),
        homes=homes,
    )


_POSIX = _folder_patterns(windows=False)
_WINDOWS = _folder_patterns(windows=True)
#: The whole path that ends in a fact's folder, as Claude Code writes one
#: (:func:`_folder_patterns`).
_PLACE = _POSIX.place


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


def _memory_on_windows() -> bool:
    """Whether paths are the same in any case, and ``/c/…`` is drive C:, as on Windows."""
    return sys.platform == "win32"


def _touched(name: str, tool_input: Any) -> list[tuple[str, MemoryKind]]:
    if not isinstance(tool_input, dict):
        return []
    fold = _memory_on_windows()
    if name == "Read" or name in _EDIT_TOOLS:
        path = tool_input.get("file_path")
        if not isinstance(path, str):
            return []
        folder, _, fact = path.replace("\\", "/").rpartition("/")
        patterns = _WINDOWS if fold else _POSIX
        if (
            _spelt_alike(fact, INDEX, fold)
            or not _is_fact_file(fact, fold)
            or not patterns.place.fullmatch(folder)
        ):
            return []
        return [(path, "open" if name == "Read" else "edit")]
    command = tool_input.get("command") if name == "Bash" else None
    if not isinstance(command, str) or not (_WINDOWS if fold else _POSIX).memory.search(command):
        return []
    return _in_command(command, fold)


def _spelt_alike(one: str, other: str, fold: bool) -> bool:
    return one.casefold() == other.casefold() if fold else one == other


def _is_fact_file(name: str, fold: bool) -> bool:
    return _spelt_alike(name[-3:], ".md", fold)


def _in_command(command: str, fold: bool) -> list[tuple[str, MemoryKind]]:
    found: dict[str, tuple[str, MemoryKind]] = {}
    reads = bool(_READS.search(command))

    def folded_key(name: str) -> str:
        """One spelling of a name or path: on Windows, in any case and with either slash."""
        return name.replace("\\", "/").casefold() if fold else name

    md, sep = ("(?i:md)", r"[/\\]") if fold else ("md", "/")
    for place in dict.fromkeys(_places(command, fold)):
        folder = _expanded(place, fold)
        # Each fact there, by its stem: the folder's own name for it is what is recorded, so a
        # fact named in another case on Windows is one fact, one row.
        facts = {folded_key(name[:-3]): name for name in _facts(folder, fold)}
        written = re.escape(place) + rf"[\"']?{sep}([\w.\-]+\.{md})\b"
        named = set(re.findall(written, command, re.IGNORECASE if fold else 0))
        for word in _WORD.findall(command):
            stem = word[:-3] if _is_fact_file(word, fold) else word
            own = facts.get(folded_key(stem))
            # A bare word is a fact's name only as a loop spells one (`for f in a-b c-d`): a
            # one-word file name is any word of any command.
            if own is not None and (word != stem or "-" in stem or "_" in stem):
                named.add(own)
        for spelt in sorted(named):
            fact = facts.get(folded_key(spelt[:-3]), spelt)
            path = f"{folder}/{fact}"
            if _spelt_alike(fact, INDEX, fold) or folded_key(path) in found:
                continue
            if _written(command, fact, fold=fold):
                found[folded_key(path)] = (path, "edit")
            elif reads:
                found[folded_key(path)] = (path, "open")
    return list(found.values())


def _places(command: str, fold: bool = False) -> list[str]:
    """Each path in ``command`` that ends in a fact's folder, in order: what
    ``_folder_patterns(fold).place.findall(command)`` finds, in one pass over it (``_PLACE``
    when not ``fold``).

    A path is a run of path characters. In one run, the place begins at its first slash (or the
    ``~``, home variable or drive just before it) and ends where its LAST folder does,
    as the pattern's greedy run before the folder took it; the run holds no other."""
    patterns = _WINDOWS if fold else _POSIX
    found = []
    for run in _PATH_RUN.finditer(command):
        start, end = run.span()
        folders = list(patterns.at.finditer(command, start, end))
        if not folders:
            continue
        last = folders[-1]
        first = patterns.first.search(command, start, end)
        assert first is not None  # a folder begins after one
        slash = first.start()
        begins = _prefixed(command, start, slash, patterns.homes)
        found.append(command[begins : last.start() + len(last[1])])
    return found


def _prefixed(command: str, start: int, slash: int, homes: tuple[str, ...]) -> int:
    """Where a path whose first slash is at ``slash`` begins, its run beginning at ``start``:
    at a home variable of ``homes`` (``$HOME``, ``${HOME}``: its ``$`` ends the run before it), a
    ``~`` or a drive."""
    head = command[start:slash]
    if head in homes and start > 0 and command[start - 1] == "$":
        return start - 1
    if head.endswith("~"):
        return slash - 1
    if len(head) >= 2 and head[-1] == ":" and head[-2].isascii() and head[-2].isalpha():
        return slash - 2
    return slash


def _written(command: str, fact: str, *, fold: bool = False) -> bool:
    """Whether ``command`` writes ``fact`` rather than reads it: a redirection, or a command
    that changes files, in front of its name in the same simple command. The name in any case
    with ``fold`` (Windows).

    One pass: searched as a writer followed by the name, every writer was followed to the end of
    its command, and a long one with many ``>`` took seconds (MS1 round 2). A writer's word
    inside the fact's own name (the ``rm`` of ``a-rm.md``) is no writer."""
    name = f"(?i:{re.escape(fact)})" if fold else re.escape(fact)
    scan = re.compile(
        r"(?P<end>[;|&\n<])|(?<![\w.\-])(?P<fact>" + name + r")\b|(?P<w>" + _WRITERS + ")"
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


def _expanded(place: str, fold: bool = False) -> str:
    """``place`` as the system opens it: the home for a ``~``, ``$HOME`` or ``${HOME}``, and on
    Windows (``fold``) for ``$USERPROFILE`` too, and drive C: for Git Bash's ``/c``."""
    home = os.path.expanduser("~")
    seps = ("/", "\\") if fold else ("/",)
    homes = (_WINDOWS if fold else _POSIX).homes
    for prefix in ("~", *(f"${variable}" for variable in homes)):
        if place.startswith(prefix) and place[len(prefix) : len(prefix) + 1] in seps:
            return home + place[len(prefix) :]
    drive = _MSYS_DRIVE.match(place) if fold else None
    if drive is not None:
        return f"{drive[1].upper()}:{place[2:]}"
    return place


def _facts(folder: str, fold: bool = False) -> frozenset[str]:
    """The names of the facts in ``folder`` (``.md``, in any case with ``fold``): a listing,
    never a read."""
    with contextlib.suppress(OSError, ValueError):  # ValueError: a NUL in the path
        return frozenset(entry for entry in os.listdir(folder) if _is_fact_file(entry, fold))
    return frozenset()


__all__ = ["INDEX", "touched"]
