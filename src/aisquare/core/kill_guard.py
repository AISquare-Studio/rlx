"""What a fleet agent's shell may not run: a command that picks processes by name or pattern (PK1).

An agent stopping a helper of its own with ``pkill -f "<its path>" -n`` ended every other agent
on the machine: BSD ``pkill`` read the trailing ``-n`` as a second pattern, and every process of
the user whose command line held ``-n`` (each agent, each ``pytest -n 3``) was sent SIGTERM.

Two layers keep such a command from a fleet agent, and never from a person:

- the agent's own deny rules, :data:`DENY_RULES`, in every role's deny set
  (``harness.denied_for``): Claude Code matches them against the command as written, after it
  splits ``;`` / ``&&`` / ``|`` chains and ``$(...)`` and strips its own wrappers (``timeout``,
  ``time``, ``nice``, ``nohup``, ``stdbuf``, ``command``, ``builtin``, ``noglob``);
- this module, the ``PreToolUse`` hook every fleet launch of it carries (its ``--settings``:
  ``ClaudeCodeAdapter.tool_policy``), which reads the words a shell would run: through
  wrappers the rules do not strip (``env``, ``sudo``, ``xargs``, ``setsid``, ``flock``…), into
  ``sh -c`` / ``bash -lc`` strings, ``eval``, ``watch``, ``find -exec``, command and process
  substitutions, and heredocs fed to a shell.

Refused (:func:`refusal`): ``pkill`` and ``killall`` wherever they run; ``kill`` of ``-1``
(every process the user owns) or ``0`` (the caller's whole process group); ``kill`` of a
negative id, a process group, unless every process in it runs below the agent's own process
(:func:`_owns_group`); and ``kill`` handed pids that ``pgrep``, ``pidof``, ``ps`` or ``lsof``
picked (``kill $(pgrep -f x)``, ``pgrep x | xargs kill``). Allowed: ``kill <pid>``,
``kill $pid``, ``ps``, ``pgrep`` (it only reads), and the words anywhere else (``grep pkill``,
a file named ``pkill.txt``, ``echo skill``).

Not a sandbox: a program the agent writes and runs (an ``os.kill`` loop) is out of its sight.
It fails open: a payload it cannot read, or any error of its own, allows the command.

Import-light on purpose: run as ``python -P -m aisquare.core.kill_guard`` before every shell
command of every fleet agent, it imports the standard library alone (some 30 ms), never the
CLI (about a second).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

SAFE_WAY = "Stop your own processes by PID: kill <pid>, after checking its command line."
"""The one line every refusal ends with: the way that is never refused."""

DENY_RULES: tuple[str, ...] = (
    "Bash(pkill:*)",
    "Bash(killall:*)",
    "Bash(kill * -1)",
    "Bash(kill 0)",
    "Bash(kill * 0)",
)
"""The deny rules every fleet role launches with (``harness.denied_for``): ``pkill`` and
``killall`` in any form (the ``:*`` prefix every version reads), and ``kill`` of ``-1`` or
``0`` with any signal before it. A negative process group is this hook's alone: a rule
cannot tell the agent's own group, which the heavy-run rules have it kill, from another's."""

PID_ENV_FLAG = "--pid-env"
"""The hook's one option: the variable in which the agent hands its hooks its own pid
(``AgentCapabilities.pid_env``), the root of the processes that are its own."""

_PATTERN_KILLERS = frozenset({"pkill", "killall"})
_PID_PICKERS = frozenset({"pgrep", "pidof", "ps", "lsof"})
_SHELLS = frozenset(
    {"sh", "bash", "zsh", "dash", "ksh", "mksh", "ash", "yash", "fish", "csh", "tcsh", "busybox"}
)
#: Words a shell reads as its own grammar before a command, never as the command.
_RESERVED = frozenset(
    {"!", "{", "}", "if", "then", "else", "elif", "fi", "do", "done", "while", "until", "time"}
)
#: Words that open what is no command: a loop's list, a case's word.
_NO_COMMAND = frozenset({"for", "select", "case", "function", "esac", "in"})
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\[[^\]]*\])?\+?=")
_NUMBER = re.compile(r"^\d+$")
_GROUP = re.compile(r"^-(\d+)$")

#: Each wrapper that runs the rest of its words as a command: the options of its that take a
#: value as the next word, and how many words it reads before the command.
_WRAPPERS: dict[str, tuple[frozenset[str], int]] = {
    "timeout": (frozenset({"-s", "--signal", "-k", "--kill-after"}), 1),
    "gtimeout": (frozenset({"-s", "--signal", "-k", "--kill-after"}), 1),
    "nice": (frozenset({"-n", "--adjustment"}), 0),
    "nohup": (frozenset(), 0),
    "time": (frozenset(), 0),
    "command": (frozenset(), 0),
    "builtin": (frozenset(), 0),
    "exec": (frozenset({"-a"}), 0),
    "noglob": (frozenset(), 0),
    "stdbuf": (frozenset({"-i", "-o", "-e", "--input", "--output", "--error"}), 0),
    "sudo": (
        frozenset(
            # One string, not a list of literals: sudo's -r (an SELinux role) is spelled as an
            # agent's flag, which tests/test_no_agent_literals.py reads in string constants.
            "-u -g -C -D -h -p -r -t -U -T --user --group --chdir --prompt --role --type "  # noqa: SIM905
            "--other-user --close-from --host --command-timeout".split()
        ),
        0,
    ),
    "doas": (frozenset({"-u", "-C"}), 0),
    "setsid": (frozenset(), 0),
    "caffeinate": (frozenset({"-t", "-w"}), 0),
    "chronic": (frozenset(), 0),
    "unbuffer": (frozenset(), 0),
    "ionice": (frozenset({"-c", "-n", "-p", "-P", "-u", "--class", "--classdata"}), 0),
    "chrt": (frozenset({"-T", "-P", "-D"}), 1),
    "taskset": (frozenset(), 1),
    "xargs": (
        frozenset({"-a", "-d", "-E", "-I", "-J", "-L", "-n", "-P", "-R", "-S", "-s"})
        | {"--arg-file", "--delimiter", "--eof", "--replace", "--max-lines", "--max-args"}
        | {"--max-procs", "--max-chars", "--process-slot-var"},
        0,
    ),
}
_ENV_VALUED = frozenset({"-u", "--unset", "-C", "--chdir", "-P"})
_ENV_SPLIT = ("-S", "--split-string")
_FLOCK_VALUED = frozenset({"-w", "--timeout", "-E", "--conflict-exit-code"})
_WATCH_VALUED = frozenset({"-n", "--interval", "-q", "--equexit"})
_DEPTH = 8
"""How deep strings inside strings are read (``sh -c "bash -c '…'"``): past it, allowed."""


@dataclass
class _Word:
    """One word as the shell would pass it: quotes and escapes taken off, nothing expanded."""

    text: str = ""
    quoted: bool = False
    subs: list[str] = field(default_factory=list)
    """The bodies of the command substitutions in it (``$(…)``, backticks)."""


@dataclass
class _Command:
    """One simple command: its words, and what is fed to its input (heredocs, here-strings)."""

    words: list[_Word] = field(default_factory=list)
    feeds: list[str] = field(default_factory=list)


@dataclass
class _Script:
    """A command line read: its pipelines (each a list of commands), and every substitution
    body in it, each a script of its own."""

    pipelines: list[list[_Command]] = field(default_factory=lambda: [[_Command()]])
    nested: list[str] = field(default_factory=list)


def refusal(command: str, *, pid_env: str | None = None) -> str | None:
    """Why ``command`` may not run in a fleet agent's shell, in one line ending with
    :data:`SAFE_WAY`; ``None`` when it may. ``pid_env`` names the variable that holds the
    agent's own pid, the root of the process groups that are its own (:func:`_owns_group`)."""
    try:
        what = _verdict(command, depth=0, pid_env=pid_env)
    except Exception:  # never in the agent's way for a fault of its own: fail open
        return None
    if what is None:
        return None
    return f"rlx refused {what}: it can stop other agents' processes. {SAFE_WAY}"


def _verdict(text: str, *, depth: int, pid_env: str | None) -> str | None:
    if depth > _DEPTH or not text.strip():
        return None
    script = _parse(text)
    for body in script.nested:
        found = _verdict(body, depth=depth + 1, pid_env=pid_env)
        if found is not None:
            return found
    for pipeline in script.pipelines:
        picked = False
        for command in pipeline:
            found = _judge(command, picked=picked, depth=depth, pid_env=pid_env)
            if found is not None:
                return found
            picked = picked or _picks_pids(command.words)
    return None


# --- reading a command line ------------------------------------------------------------------


def _parse(text: str) -> _Script:
    """``text`` read as a POSIX shell reads it, far enough to find each command's words."""
    script = _Script()
    word: _Word | None = None
    target: str | None = None
    """What the next word is, when it is no argument: ``redirect``, ``heredoc``,
    ``heredoc-``, ``herestring``."""
    pending: list[tuple[str, bool, _Command]] = []
    i, n = 0, len(text)

    def command() -> _Command:
        return script.pipelines[-1][-1]

    def end_word() -> None:
        nonlocal word, target
        if word is None:
            return
        done, word = word, None
        if target == "redirect":
            target = None
            return
        if target in ("heredoc", "heredoc-"):
            pending.append((done.text, target == "heredoc-", command()))
            target = None
            return
        if target == "herestring":
            command().feeds.append(done.text)
            target = None
            return
        command().words.append(done)

    def new_command(*, piped: bool) -> None:
        end_word()
        if piped:
            script.pipelines[-1].append(_Command())
        else:
            script.pipelines.append([_Command()])

    def take(char: str, *, quoted: bool = False) -> None:
        nonlocal word
        if word is None:
            word = _Word()
        word.text += char
        word.quoted = word.quoted or quoted

    def substitution(body: str) -> None:
        nonlocal word
        if word is None:
            word = _Word()
        word.subs.append(body)
        word.text += "$(…)"
        script.nested.append(body)

    while i < n:
        char = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if char == "\\":
            if nxt == "\n":
                i += 2
                continue
            if nxt:
                take(nxt, quoted=True)
            i += 2
            continue
        if char == "'":
            close = text.find("'", i + 1)
            close = n if close < 0 else close
            take(text[i + 1 : close], quoted=True)
            i = close + 1
            continue
        if char == '"':
            i = _double_quoted(text, i + 1, take, substitution)
            take("", quoted=True)  # `""` is a word too, and every word it is in is quoted
            continue
        if char == "`":
            close = _backtick_end(text, i + 1)
            substitution(text[i + 1 : close])
            i = close + 1
            continue
        if char == "$" and nxt == "(":
            if text.startswith("$((", i):
                close = _closing(text, i + 3, opener="((", closer="))")
                take(text[i:close])
                i = close
                continue
            close = _closing(text, i + 2)
            substitution(text[i + 2 : close - 1])
            i = close
            continue
        if char == "$" and nxt == "{":
            close = _closing(text, i + 2, opener="{", closer="}")
            take(text[i:close])
            i = close
            continue
        if char in "<>" and nxt == "(":
            end_word()
            close = _closing(text, i + 2)
            script.nested.append(text[i + 2 : close - 1])
            i = close
            continue
        if char == "#" and word is None:
            while i < n and text[i] != "\n":
                i += 1
            continue
        if char in " \t":
            end_word()
            i += 1
            continue
        if char == "\n":
            new_command(piped=False)
            i += 1
            for delimiter, strip, owner in pending:
                body, i = _heredoc(text, i, delimiter, strip)
                owner.feeds.append(body)
            pending.clear()
            continue
        if char == ";":
            new_command(piped=False)
            i += 2 if nxt == ";" else 1
            continue
        if char == "|":
            if nxt == "|":
                new_command(piped=False)
                i += 2
            else:
                new_command(piped=True)
                i += 2 if nxt == "&" else 1
            continue
        if char == "&":
            if nxt == "&":
                new_command(piped=False)
                i += 2
            elif nxt == ">":
                end_word()
                target = "redirect"
                i += 3 if text.startswith("&>>", i) else 2
            else:
                new_command(piped=False)
                i += 1
            continue
        if char in "()":
            new_command(piped=False)
            i += 1
            continue
        if char in "<>":
            if word is not None and not word.quoted and _NUMBER.match(word.text):
                word = None  # the descriptor of `2>`, never a word
            end_word()
            if text.startswith("<<<", i):
                target, i = "herestring", i + 3
            elif text.startswith("<<-", i):
                target, i = "heredoc-", i + 3
            elif text.startswith("<<", i):
                target, i = "heredoc", i + 2
            else:
                target = "redirect"
                i += 1
                while i < n and text[i] in "<>&|":
                    i += 1
            continue
        take(char)
        i += 1
    end_word()
    return script


def _double_quoted(text: str, i: int, take: _Take, substitution: _Sub) -> int:
    """Read a double-quoted string from ``i`` (just after its quote); the index after it."""
    n = len(text)
    while i < n:
        char = text[i]
        if char == '"':
            return i + 1
        if char == "\\" and i + 1 < n:
            following = text[i + 1]
            if following in '"\\$`':
                take(following, quoted=True)
                i += 2
                continue
            if following == "\n":
                i += 2
                continue
        if char == "`":
            close = _backtick_end(text, i + 1)
            substitution(text[i + 1 : close])
            i = close + 1
            continue
        if char == "$" and text.startswith("$((", i):
            close = _closing(text, i + 3, opener="((", closer="))")
            take(text[i:close], quoted=True)
            i = close
            continue
        if char == "$" and text.startswith("$(", i):
            close = _closing(text, i + 2)
            substitution(text[i + 2 : close - 1])
            i = close
            continue
        take(char, quoted=True)
        i += 1
    return n


class _Take(Protocol):
    def __call__(self, char: str, *, quoted: bool = False) -> None: ...


class _Sub(Protocol):
    def __call__(self, body: str) -> None: ...


def _backtick_end(text: str, i: int) -> int:
    """The index of the backtick that closes the one before ``i`` (or the end)."""
    n = len(text)
    while i < n:
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == "`":
            return i
        i += 1
    return n


def _closing(text: str, i: int, *, opener: str = "(", closer: str = ")") -> int:
    """The index just past the ``closer`` that balances the ``opener`` before ``i``, quotes
    and nested openers skipped; the end of ``text`` when none does."""
    n, depth = len(text), 1
    while i < n:
        char = text[i]
        if char == "\\":
            i += 2
            continue
        if char == "'":
            close = text.find("'", i + 1)
            i = n if close < 0 else close + 1
            continue
        if char == '"':
            i = _skip_double(text, i + 1)
            continue
        if text.startswith(closer, i):
            depth -= 1
            i += len(closer)
            if depth == 0:
                return i
            continue
        if text.startswith(opener, i):
            depth += 1
            i += len(opener)
            continue
        i += 1
    return n


def _skip_double(text: str, i: int) -> int:
    """The index past the double quote that closes the string from ``i``."""
    n = len(text)
    while i < n:
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == '"':
            return i + 1
        if text.startswith("$(", i):
            i = _closing(text, i + 2)
            continue
        i += 1
    return n


def _heredoc(text: str, i: int, delimiter: str, strip: bool) -> tuple[str, int]:
    """A heredoc's body from ``i`` (the line after its operator's) to the line that is
    ``delimiter``, and the index after that line."""
    lines: list[str] = []
    n = len(text)
    while i < n:
        end = text.find("\n", i)
        end = n if end < 0 else end
        line = text[i:end]
        i = end + 1
        if (line.lstrip("\t") if strip else line) == delimiter:
            break
        lines.append(line)
    return "\n".join(lines), min(i, n)


# --- judging a command -----------------------------------------------------------------------


def _judge(command: _Command, *, picked: bool, depth: int, pid_env: str | None) -> str | None:
    """Why this simple command may not run, or ``None``. ``picked``: an earlier command of its
    pipeline prints pids it picked by name (``pgrep x | xargs kill``)."""
    words = command.words
    start = 0
    while start < len(words):
        word = words[start]
        if not word.quoted and (word.text in _RESERVED or _ASSIGNMENT.match(word.text)):
            start += 1
            continue
        break
    if start >= len(words):
        return None
    if not words[start].quoted and words[start].text in _NO_COMMAND:
        return None
    return _runs(words[start:], command.feeds, picked=picked, depth=depth, pid_env=pid_env)


def _program(word: str) -> str:
    """The program a command word runs, by its name: its path's last part, any case (macOS's
    file system finds ``PKILL``), a Windows shim's extension off."""
    name = word.rsplit("/", 1)[-1].lower()
    return name[:-4] if name.endswith(".exe") else name


def _runs(
    words: Sequence[_Word],
    feeds: Sequence[str],
    *,
    picked: bool,
    depth: int,
    pid_env: str | None,
) -> str | None:
    """Why the command ``words`` run may not run, through every wrapper in front of it."""
    through_xargs = False
    while words:
        name = _program(words[0].text)
        args = list(words[1:])
        if name in _PATTERN_KILLERS:
            return name
        if name == "kill":
            return _kill(args, from_pickers=picked and through_xargs, pid_env=pid_env)
        if name in _SHELLS:
            script = _shell_script(args)
            if script is not None:
                return _verdict(script, depth=depth + 1, pid_env=pid_env)
            if not any(not word.text.startswith(("-", "+")) for word in args):
                for feed in feeds:  # `bash <<EOF`, `sh -s <<< "…"`: the script is its input
                    found = _verdict(feed, depth=depth + 1, pid_env=pid_env)
                    if found is not None:
                        return found
            return None
        if name == "eval":
            return _verdict(" ".join(word.text for word in args), depth=depth + 1, pid_env=pid_env)
        if name == "find":
            return _find(args, depth=depth, pid_env=pid_env)
        if name == "watch":
            rest = _after_options(args, _WATCH_VALUED, 0)
            line = " ".join(word.text for word in rest)
            return _verdict(line, depth=depth + 1, pid_env=pid_env)
        if name == "flock":
            for at, word in enumerate(args):
                if word.text in ("-c", "--command") and at + 1 < len(args):
                    return _verdict(args[at + 1].text, depth=depth + 1, pid_env=pid_env)
            words = _after_options(args, _FLOCK_VALUED, 1)
            continue
        if name == "env":
            split = _env_split(args)
            if split is not None:
                return _verdict(split, depth=depth + 1, pid_env=pid_env)
            words = _after_options(args, _ENV_VALUED, 0)
            while words and not words[0].quoted and _ASSIGNMENT.match(words[0].text):
                words = words[1:]
            continue
        if name == "command" and any(word.text in ("-v", "-V") for word in args[:1]):
            return None  # it says what a name is, and runs nothing
        if name in _WRAPPERS:
            valued, positional = _WRAPPERS[name]
            through_xargs = through_xargs or name == "xargs"
            words = _after_options(args, valued, positional)
            continue
        return None
    return None


def _after_options(args: Sequence[_Word], valued: frozenset[str], positional: int) -> list[_Word]:
    """``args`` from the command a wrapper runs: past its options (each in ``valued`` with its
    value) and its ``positional`` words before the command."""
    at = 0
    while at < len(args):
        text = args[at].text
        if text == "--":
            at += 1
            break
        if text.startswith("-") and len(text) > 1:
            at += 2 if text in valued else 1
            continue
        break
    return list(args[at + positional :])


def _env_split(args: Sequence[_Word]) -> str | None:
    """The string ``env -S`` splits into its command, when it is given one."""
    for at, word in enumerate(args):
        text = word.text
        if text in _ENV_SPLIT and at + 1 < len(args):
            return args[at + 1].text
        if text.startswith("--split-string="):
            return text.partition("=")[2]
        if text.startswith("-S") and len(text) > 2:
            return text[2:]
        if not text.startswith("-"):
            return None
    return None


def _shell_script(args: Sequence[_Word]) -> str | None:
    """The string a shell runs with ``-c`` (``sh -c``, ``bash -lc``, ``zsh -xc``), or ``None``
    when it runs a file or its input."""
    commanded = False
    at = 0
    while at < len(args):
        text = args[at].text
        if text == "--":
            at += 1
            break
        if text in ("-o", "+o", "-O", "+O", "--rcfile", "--init-file"):
            at += 2
            continue
        if text.startswith("--"):
            at += 1
            continue
        if text[:1] in ("-", "+") and len(text) > 1:
            commanded = commanded or "c" in text[1:]
            at += 1
            continue
        break
    if commanded and at < len(args):
        return args[at].text
    return None


def _find(args: Sequence[_Word], *, depth: int, pid_env: str | None) -> str | None:
    """Why a ``find`` may not run: a command its ``-exec`` (``-execdir``, ``-ok``) would run."""
    at = 0
    while at < len(args):
        if args[at].text in ("-exec", "-execdir", "-ok", "-okdir"):
            end = at + 1
            while end < len(args) and args[end].text not in (";", "+"):
                end += 1
            found = _runs(args[at + 1 : end], (), picked=False, depth=depth, pid_env=pid_env)
            if found is not None:
                return found
            at = end
        at += 1
    return None


def _kill(args: Sequence[_Word], *, from_pickers: bool, pid_env: str | None) -> str | None:
    """Why this ``kill`` may not run: ``-1``, ``0``, a process group not the agent's own, or
    pids picked by name; ``None`` for pids it names."""
    if from_pickers:
        return "kill of pids that pgrep or ps picked by name"
    texts = [word.text for word in args]
    at = 0
    if texts[:1] and texts[0] in ("-l", "-L", "--list", "--table"):
        return None
    if texts[:1] and texts[0] in ("-s", "-n", "--signal"):
        at = 2
    elif texts[:1] and texts[0].startswith("-") and texts[0] != "--":
        at = 1
    if at < len(texts) and texts[at] == "--":
        at += 1
    for word in args[at:]:
        if any(_runs_a_picker(body) for body in word.subs):
            return "kill of pids that pgrep or ps picked by name"
        text = word.text
        if text == "-1":
            return "kill -1 (every process you own)"
        group = _GROUP.match(text)
        if text == "0" or (group is not None and int(group.group(1)) == 0):
            return "kill 0 (your whole process group)"
        if group is not None and not _owns_group(int(group.group(1)), pid_env):
            return f"kill of process group {group.group(1)}, which is not yours"
    return None


def _picks_pids(words: Sequence[_Word]) -> bool:
    """Whether this command prints pids it picked by name: ``pgrep``, ``pidof``, ``ps``, ``lsof``
    (through any wrapper)."""
    for word in words:
        if not word.quoted and (word.text in _RESERVED or _ASSIGNMENT.match(word.text)):
            continue
        name = _program(word.text)
        if name in _PID_PICKERS:
            return True
        if name in _WRAPPERS or name == "env":
            continue
        return False
    return False


def _runs_a_picker(body: str) -> bool:
    """Whether the substitution ``body`` runs a command that picks pids by name."""
    script = _parse(body)
    return any(_picks_pids(command.words) for pipeline in script.pipelines for command in pipeline)


# --- whose process group ---------------------------------------------------------------------


def _owns_group(pgid: int, pid_env: str | None) -> bool:
    """Whether every process in group ``pgid`` runs below the agent's own process (the pid in
    ``pid_env``, else this hook's parent): a group the agent started, which the heavy-run rules
    have it kill whole. A group with no process left is nobody's to harm. A process table that
    cannot be read owns nothing."""
    table = _process_groups()
    if table is None:
        return False
    root = _agent_root(pid_env)
    parents = {pid: ppid for pid, ppid, _ in table}
    members = [pid for pid, _, group in table if group == pgid]
    return all(_descends(pid, root, parents) for pid in members)


def _agent_root(pid_env: str | None) -> int:
    value = os.environ.get(pid_env, "").strip() if pid_env else ""
    return int(value) if value.isdigit() else os.getppid()


def _descends(pid: int, root: int, parents: dict[int, int]) -> bool:
    seen: set[int] = set()
    while pid not in seen and pid > 1:
        if pid == root:
            return True
        seen.add(pid)
        pid = parents.get(pid, 0)
    return False


def _process_groups() -> list[tuple[int, int, int]] | None:
    """Every process's pid, parent and group (``ps -A -o pid=,ppid=,pgid=``, which macOS, the
    BSDs and Linux's procps read alike); ``None`` when ``ps`` cannot be run."""
    try:
        done = subprocess.run(
            ["ps", "-A", "-o", "pid=,ppid=,pgid="],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            env={**os.environ, "LC_ALL": "C"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    rows: list[tuple[int, int, int]] = []
    for line in done.stdout.splitlines():
        parts = line.split()
        if len(parts) == 3 and all(part.isdigit() for part in parts):
            rows.append((int(parts[0]), int(parts[1]), int(parts[2])))
    return rows


# --- the hook --------------------------------------------------------------------------------


def decision(payload: object, *, pid_env: str | None = None) -> dict[str, object] | None:
    """The ``PreToolUse`` reply that refuses the tool call ``payload`` describes, or ``None``
    to let it run: any tool whose input carries a shell ``command`` (Bash, Monitor)."""
    if not isinstance(payload, dict):
        return None
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str):
        return None
    why = refusal(command, pid_env=pid_env)
    if why is None:
        return None
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": why,
        }
    }


def _pid_env(argv: Sequence[str]) -> str | None:
    for at, arg in enumerate(argv):
        if arg == PID_ENV_FLAG and at + 1 < len(argv):
            return argv[at + 1]
        if arg.startswith(PID_ENV_FLAG + "="):
            return arg.partition("=")[2]
    return None


def main(argv: Sequence[str] | None = None, *, stdin: str | None = None) -> int:
    """Read one hook payload, print the refusal if there is one; always exit 0."""
    try:
        raw = sys.stdin.read() if stdin is None else stdin
        reply = decision(json.loads(raw) if raw.strip() else None, pid_env=_pid_env(argv or []))
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
    except Exception:  # never in the agent's way for a fault of its own
        return 0
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv[1:]))
