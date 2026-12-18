"""What an rlx agent's shell may not run: a command that stops processes by name or pattern (PK1).

An agent stopping a helper of its own by pattern once matched far more than it meant to: the
tool read a trailing option as a second pattern, and every process of the user with that text in
its command line was sent SIGTERM, the other agents included.

Two layers keep such a command from the agents rlx starts (a fleet agent, ``rlx launch <role>``,
a session ``team spawn`` starts), and never from a person's own shell:

- the agent's deny rules, :data:`DENY_RULES`, in every role's deny set (``harness.denied_for``),
  which Claude Code matches against each command as it is written;
- this module, the ``PreToolUse`` hook those launches carry (``ClaudeCodeAdapter.tool_policy``),
  which reads the command line as a shell would, where a prefix rule cannot see.

Refused (:func:`refusal`): the programs that stop processes by name, pattern, user or file,
wherever the command line runs them; ``kill`` of every process the user owns, or of the caller's
whole group; ``kill`` of a process group that is not the agent's own (:func:`_owns_group`); a
command line that runs a program that picks processes and also kills anything it does not spell
out; and, failing closed, anything it cannot read where a program or a kill's target would be.
Allowed: ``kill <pid>``, the agent's own process groups, the pickers on their own, and every
mention of those names as an argument (a search, a commit message, a file's name).

A check, not a sandbox: what another interpreter runs is out of its sight, and rlx bringing back
the agents a signal ended (``services.revive``) is the backstop. A fault of its own (a bug, an
error) lets the command run, so it is never in every Bash call's way; the deny rules stand
either way.

Import-light: run as ``python -P -m aisquare.core.kill_guard`` before every shell command of
every agent, it imports the standard library alone (some 30 ms), never the CLI.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field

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

_PATTERN_KILLERS = frozenset({"pkill", "killall", "killall5", "skill"})
"""Programs that stop processes by name, pattern, user or terminal: refused wherever a command
line runs them. Named as an argument, they are a mention."""
_PID_PICKERS = frozenset({"pgrep", "pidof", "ps", "lsof", "fuser", "pstree", "top", "ss"})
"""Programs that print the pids of processes they pick: by name, user, file or port."""
_SHELLS = frozenset(
    {"sh", "bash", "zsh", "dash", "ksh", "mksh", "ash", "yash", "fish", "csh", "tcsh", "rbash"}
)
#: Words a shell reads as its own grammar before a command, never as the command.
_RESERVED = frozenset(
    {"!", "{", "}", "if", "then", "else", "elif", "fi", "do", "done", "while", "until"}
)
#: Words that open what is no command: a loop's list, a case's word.
_NO_COMMAND = frozenset({"for", "select", "case", "function", "esac", "in"})
_ASSIGNMENT = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)(\[[^\]]*\])?\+?=")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_PARAM_REF = re.compile(
    r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*|[!@*#?$0-9-])\}|([A-Za-z_][A-Za-z0-9_]*|[!@*#?$0-9-]))"
)
_SPECIAL_PARAMS = "!@*#?$-0123456789"
_PLAIN_BRACED = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[!@*#?$0-9-]")
_NUMBER = re.compile(r"^\d+$")
_SIGNED = re.compile(r"[+-]?\d+")
_OWN_JOB = frozenset({"$!", "-$!", "$$", "-$$"})
"""A kill's targets that are this shell's own: its last background job, or itself."""
_SUB = "$(…)"
_PROC_SUB = "<(…)"
_UNREAD_MARKS = (_SUB, _PROC_SUB, "${", "$((")

#: Each wrapper that runs the rest of its words as a command: its options that take a value
#: (the next word, or the rest of a cluster), and how many words it reads before the command.
_WRAPPERS: dict[str, tuple[frozenset[str], int]] = {
    "timeout": (frozenset({"-s", "--signal", "-k", "--kill-after"}), 1),
    "gtimeout": (frozenset({"-s", "--signal", "-k", "--kill-after"}), 1),
    "nice": (frozenset({"-n", "--adjustment"}), 0),
    "nohup": (frozenset(), 0),
    "time": (frozenset({"-f", "--format", "-o", "--output"}), 0),
    "command": (frozenset(), 0),
    "builtin": (frozenset(), 0),
    "exec": (frozenset({"-a"}), 0),
    "noglob": (frozenset(), 0),
    "nocorrect": (frozenset(), 0),
    "-": (frozenset(), 0),
    "repeat": (frozenset(), 1),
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
    "pkexec": (frozenset({"--user"}), 0),
    "setsid": (frozenset(), 0),
    "caffeinate": (frozenset({"-t", "-w"}), 0),
    "chronic": (frozenset(), 0),
    "unbuffer": (frozenset(), 0),
    "ionice": (frozenset({"-c", "-n", "-p", "-P", "-u", "--class", "--classdata"}), 0),
    "chrt": (frozenset({"-T", "-P", "-D"}), 1),
    "taskset": (frozenset(), 1),
    "chroot": (frozenset({"--userspec", "--groups"}), 1),
    "busybox": (frozenset(), 0),
    "toybox": (frozenset(), 0),
    "xargs": (
        frozenset({"-a", "-d", "-E", "-I", "-J", "-L", "-n", "-P", "-R", "-S", "-s"})
        | {"--arg-file", "--delimiter", "--eof", "--replace", "--max-lines", "--max-args"}
        | {"--max-procs", "--max-chars", "--process-slot-var"},
        0,
    ),
}
_FLOCK_VALUED = frozenset({"-w", "--timeout", "-E", "--conflict-exit-code"})
_WATCH_VALUED = frozenset({"-n", "--interval", "-q", "--equexit"})
_SU_VALUED = frozenset({"-s", "--shell", "-g", "--group", "-G", "--supp-group", "-w"})
#: Every name a program word in a glob or braces may not be able to reach: past one of these,
#: what runs is the guard's to read, which a pattern hides.
_GUARDED = frozenset(
    {*_PATTERN_KILLERS, *_SHELLS, *_WRAPPERS, "kill", "fuser", "eval", "source", ".", "trap"}
    | {"env", "find", "watch", "flock", "su", "runuser", "coproc"}
)
#: The programs that may follow a ``ps`` that reads one pid's group, as ``tr -d ' '`` does.
_FORMATTERS = frozenset({"tr", "sed", "awk", "cut", "head", "tail"})
_DEPTH = 8
"""How deep strings inside strings are read (``sh -c "bash -c '…'"``): past it, refused."""
_BRACE_LIMIT = 64


@dataclass
class _Word:
    """One word as the shell would pass it: quotes and escapes taken off, nothing expanded."""

    text: str = ""
    quoted: bool = False
    bare: list[bool] = field(default_factory=list)
    """For each character of :attr:`text`, whether it was outside quotes (a glob, a brace)."""
    subs: list[str] = field(default_factory=list)
    """The bodies of the command substitutions in it (``$(…)``, backticks)."""
    params: list[str] = field(default_factory=list)
    """The parameters it expands (``$name``, ``${name}``, ``$!``): its text keeps them."""
    braced: bool = False
    """It holds a ``${…}`` with an operator (``${x:-…}``): what that gives is not read."""
    arith: bool = False
    """It holds an arithmetic expansion (``$((…))``)."""
    procsub: bool = False
    """It is a process substitution (``<(…)``): a path to what a command prints."""

    def unread(self) -> bool:
        """Whether the shell would put in it what the guard cannot read: a command's output, an
        operator's result, arithmetic."""
        return bool(self.subs) or self.braced or self.arith or self.procsub

    def bare_any(self, chars: str) -> bool:
        return any(char in chars and bare for char, bare in zip(self.text, self.bare, strict=False))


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


@dataclass
class _Line:
    """What one command line does, across its pipelines and the scripts inside it."""

    pid_env: str | None
    picks: list[str] = field(default_factory=list)
    """The programs it runs that pick processes (:data:`_PID_PICKERS`)."""
    loose: bool = False
    """Whether it kills a target it does not spell out (``kill $p``, ``xargs kill``)."""
    names: dict[str, str | None] = field(default_factory=dict)
    """Its assignments, by name: the value it spells out, or ``None`` for one it cannot read."""


class _Refused(Exception):
    """A verdict: the line :func:`refusal` returns."""

    def __init__(self, said: str) -> None:
        super().__init__(said)
        self.said = said


def _stops(what: str) -> _Refused:
    return _Refused(f"rlx refused {what}: it can stop other agents' processes. {SAFE_WAY}")


def _unreadable(what: str) -> _Refused:
    return _Refused(
        f"rlx refused {what}, which it cannot read before it runs: spell it out. {SAFE_WAY}"
    )


def refusal(command: str, *, pid_env: str | None = None) -> str | None:
    """Why ``command`` may not run in an agent's shell, in one line ending with
    :data:`SAFE_WAY`; ``None`` when it may. ``pid_env`` names the variable that holds the
    agent's own pid, the root of the process groups that are its own (:func:`_owns_group`)."""
    line = _Line(pid_env)
    try:
        _verdict(command, line, depth=0)
    except _Refused as refused:
        return refused.said
    except Exception:  # never in the agent's way for a fault of its own: open
        return None
    if line.picks and line.loose:
        pickers = ", ".join(dict.fromkeys(line.picks))
        return _stops(f"a kill of processes that {pickers} chose").said
    return None


def _verdict(text: str, line: _Line, *, depth: int) -> None:
    """Read ``text`` as a command line into ``line``; raises :class:`_Refused`."""
    if not text.strip():
        return
    if depth > _DEPTH:
        raise _unreadable("a command nested deeper than it reads")
    script = _parse(text)
    for body in script.nested:
        _verdict(body, line, depth=depth + 1)
    for pipeline in script.pipelines:
        for at, command in enumerate(pipeline):
            _judge(command, line, depth=depth, upstream=pipeline[:at])


# --- reading a command line ------------------------------------------------------------------


def _parse(text: str) -> _Script:
    """``text`` read as a POSIX shell reads it, far enough to find each command's words."""
    script = _Script()
    word: _Word | None = None
    target: str | None = None
    """What the next word is, when it is no argument: ``redirect``, ``heredoc``,
    ``heredoc-``, ``herestring``."""
    pending: list[tuple[str, bool, _Command]] = []
    n = len(text)

    def command() -> _Command:
        return script.pipelines[-1][-1]

    def word_now() -> _Word:
        nonlocal word
        if word is None:
            word = _Word()
        return word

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

    def take(chars: str, *, quoted: bool = False) -> None:
        held = word_now()
        held.text += chars
        held.bare.extend([not quoted] * len(chars))
        held.quoted = held.quoted or quoted

    def substitution(body: str) -> None:
        held = word_now()
        held.subs.append(body)
        held.text += _SUB
        held.bare.extend([False] * len(_SUB))
        script.nested.append(body)

    def dollar(i: int, *, quoted: bool) -> int:
        """Read the expansion at ``text[i] == "$"``: the index after it, ``i`` for a plain
        dollar sign."""
        nxt = text[i + 1] if i + 1 < n else ""
        if text.startswith("$((", i):
            arith = _find_close(text, i + 3, opener="((", closer="))")
            body = text[i + 3 : arith - 2] if arith is not None else ""
            if arith is None or ";" in body or "\n" in body:
                close = _closing(text, i + 2)  # `$((cmd); cmd)`: a substitution of a subshell
                substitution(text[i + 2 : close - 1])
                return close
            take(text[i:arith], quoted=quoted)
            word_now().arith = True
            script.nested.append(text[i + 2 : arith - 1])  # and read as commands, which it may be
            return arith
        if nxt == "(":
            close = _closing(text, i + 2)
            substitution(text[i + 2 : close - 1])
            return close
        if nxt == "{":
            close = _closing(text, i + 2, opener="{", closer="}")
            body = text[i + 2 : close - 1]
            take(text[i:close], quoted=quoted)
            if _PLAIN_BRACED.fullmatch(body):
                word_now().params.append(body)
            else:
                word_now().braced = True
                script.nested.extend(_parse(body).nested)
            return close
        if nxt == "'" and not quoted:
            close, decoded = _ansi_c(text, i + 2)
            take(decoded, quoted=True)
            return close
        if nxt == '"' and not quoted:
            return double_quoted(i + 2)
        named = _NAME.match(text, i + 1)
        if named is not None:
            take("$" + named.group(), quoted=quoted)
            word_now().params.append(named.group())
            return named.end()
        if nxt and nxt in _SPECIAL_PARAMS:
            take("$" + nxt, quoted=quoted)
            word_now().params.append(nxt)
            return i + 2
        return i

    def double_quoted(i: int) -> int:
        """Read a double-quoted string from ``i`` (just after its quote); the index after it."""
        while i < n:
            char = text[i]
            if char == '"':
                take("", quoted=True)  # `""` is a word too, and every word it is in is quoted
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
            if char == "$":
                after = dollar(i, quoted=True)
                if after != i:
                    i = after
                    continue
            take(char, quoted=True)
            i += 1
        take("", quoted=True)
        return n

    i = 0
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
            i = double_quoted(i + 1)
            continue
        if char == "`":
            close = _backtick_end(text, i + 1)
            substitution(text[i + 1 : close])
            i = close + 1
            continue
        if char == "$":
            after = dollar(i, quoted=False)
            if after != i:
                i = after
                continue
            take(char)
            i += 1
            continue
        if char in "<>" and nxt == "(":
            end_word()
            close = _closing(text, i + 2)
            script.nested.append(text[i + 2 : close - 1])
            held = word_now()
            held.text, held.bare, held.procsub = _PROC_SUB, [False] * len(_PROC_SUB), True
            end_word()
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


_ANSI_ESCAPES = {
    "a": "\a",
    "b": "\b",
    "e": "\x1b",
    "E": "\x1b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "v": "\v",
    "\\": "\\",
    "'": "'",
    '"': '"',
    "?": "?",
}


def _ansi_c(text: str, i: int) -> tuple[int, str]:
    """A ``$'…'`` string from ``i`` (just after its quote), decoded as the shell decodes it;
    the index after its closing quote, and the text."""
    out: list[str] = []
    n = len(text)
    while i < n:
        char = text[i]
        if char == "'":
            return i + 1, "".join(out)
        if char != "\\" or i + 1 >= n:
            out.append(char)
            i += 1
            continue
        code = text[i + 1]
        i += 2
        if code in _ANSI_ESCAPES:
            out.append(_ANSI_ESCAPES[code])
        elif code in "01234567":
            digits = re.match(r"[0-7]{0,2}", text[i:])
            spelled = code + (digits.group() if digits else "")
            out.append(chr(int(spelled, 8)))
            i += len(spelled) - 1
        elif code in "xuU":
            width = {"x": 2, "u": 4, "U": 8}[code]
            digits = re.match(rf"[0-9A-Fa-f]{{1,{width}}}", text[i:])
            if digits:
                out.append(chr(min(int(digits.group(), 16), 0x10FFFF)))
                i += len(digits.group())
            else:
                out.append("\\" + code)
        elif code == "c" and i < n:
            out.append(chr(ord(text[i]) & 0x1F))
            i += 1
        else:
            out.append("\\" + code)
    return n, "".join(out)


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


def _find_close(text: str, i: int, *, opener: str = "(", closer: str = ")") -> int | None:
    """The index just past the ``closer`` that balances the ``opener`` before ``i``, quotes
    and nested openers skipped; ``None`` when none does."""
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
    return None


def _closing(text: str, i: int, *, opener: str = "(", closer: str = ")") -> int:
    """:func:`_find_close`, or the end of ``text`` when nothing closes it."""
    found = _find_close(text, i, opener=opener, closer=closer)
    return len(text) if found is None else found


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


def _brace_words(text: str, limit: int = _BRACE_LIMIT) -> list[str]:
    """``text`` with its brace expansions made (``{a,b}``, ``{1..3}``), as the shell makes
    them; ``[text]`` when it has none. At most ``limit`` words."""
    depth, start = 0, -1
    for at, char in enumerate(text):
        if char == "{":
            if depth == 0:
                start = at
            depth += 1
        elif char == "}" and depth:
            depth -= 1
            if depth or start < 0:
                continue
            body, head, tail = text[start + 1 : at], text[:start], text[at + 1 :]
            parts = _split_top(body)
            if len(parts) > 1:
                words: list[str] = []
                for part in parts:
                    words += _brace_words(head + part + tail, limit)
                    if len(words) >= limit:
                        break
                return words[:limit]
            ranged = re.fullmatch(r"(-?\d+)\.\.(-?\d+)", body)
            if ranged is not None:
                low, high = int(ranged.group(1)), int(ranged.group(2))
                step = 1 if high >= low else -1
                spread = range(low, high + step, step)[:limit]
                return [w for value in spread for w in _brace_words(head + str(value) + tail)][
                    :limit
                ]
            start = -1
    return [text]


def _split_top(body: str) -> list[str]:
    """``body`` split at the commas outside nested braces."""
    parts, depth, last = [], 0, 0
    for at, char in enumerate(body):
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append(body[last:at])
            last = at + 1
    parts.append(body[last:])
    return parts


# --- judging a command -----------------------------------------------------------------------


def _judge(command: _Command, line: _Line, *, depth: int, upstream: Sequence[_Command]) -> None:
    """Read one simple command into ``line``. ``upstream``: the commands before it in its
    pipeline, whose output is its input."""
    words = command.words
    start = 0
    while start < len(words):
        word = words[start]
        if not word.quoted and word.text in _RESERVED:
            start += 1
            continue
        assigned = _ASSIGNMENT.match(word.text) if word.bare[:1] == [True] else None
        if assigned is not None:
            literal = not (word.unread() or word.params)
            line.names[assigned.group(1)] = word.text[assigned.end() :] if literal else None
            start += 1
            continue
        break
    if start >= len(words):
        return
    if not words[start].quoted and words[start].text in _NO_COMMAND:
        return
    _runs(words[start:], command.feeds, line, depth=depth, upstream=upstream)


def _program(word: str) -> str:
    """The program a command word runs, by its name: its path's last part, any case (macOS's
    file system finds ``PKILL``), a Windows shim's extension off."""
    name = word.rsplit("/", 1)[-1].lower()
    return name[:-4] if name.endswith(".exe") else name


def _spelled_values(word: _Word, line: _Line) -> str:
    """``word``'s text with each parameter it expands that the line spells out, in its value."""
    if not word.params:
        return word.text

    def value(found: re.Match[str]) -> str:
        name = found.group(1) or found.group(2)
        known = line.names.get(name) if name in word.params else None
        return known if isinstance(known, str) else found.group()

    return _PARAM_REF.sub(value, word.text)


def _params_left(word: _Word, text: str) -> list[str]:
    """The parameters ``word`` expands still in ``text``: none the line spelled out."""
    if not word.params:
        return []
    found = (match.group(1) or match.group(2) for match in _PARAM_REF.finditer(text))
    return [name for name in found if name in word.params]


def _programs(word: _Word, line: _Line) -> list[str] | None:
    """The programs the command word ``word`` can run, by name (several where braces expand
    it); ``None`` for one a parameter from the environment names (``$PYTHON``). Raises where
    the shell would put in its name what the guard cannot read."""
    if word.braced or word.arith or word.procsub:
        raise _unreadable("a program name")
    text = _spelled_values(word, line)
    last = text.rsplit("/", 1)[-1]
    if _SUB in last:
        raise _unreadable("a program name")
    left = _params_left(word, last)
    if left:
        if any(name in line.names for name in left):  # the line set it, to what it cannot read
            raise _unreadable("a program name")
        return None
    if word.bare[:1] == [True] and text.startswith("="):
        text = text[1:]  # zsh's `=name`: the path of the program named
    texts = _brace_words(text) if word.bare_any("{") else [text]
    globbed = word.bare_any("*?[")
    names: list[str] = []
    for each in texts:
        name = _program(each)
        if globbed or len(texts) > 1:
            reached = sorted(guarded for guarded in _GUARDED if fnmatch.fnmatchcase(guarded, name))
            if reached:
                raise _unreadable(f"a program name that can be {reached[0]}")
        names.append(name)
    return names


def _runs(
    words: Sequence[_Word],
    feeds: Sequence[str],
    line: _Line,
    *,
    depth: int,
    upstream: Sequence[_Command],
) -> None:
    """Read the command ``words`` run into ``line``, through every wrapper in front of it."""
    through_xargs = False
    while words:
        if not words[0].quoted and words[0].text in _RESERVED:  # `coproc { …; }`, `! cmd`
            words = words[1:]
            continue
        names = _programs(words[0], line)
        args = list(words[1:])
        if names is None:  # a program the environment names: any script it is handed is read
            _scripts_handed(args, line, depth=depth)
            return
        name = names[0]
        if name in _PATTERN_KILLERS:
            raise _stops(name)
        if name == "fuser":
            if any(_has_letter(word.text, "k") or word.text == "--kill" for word in args):
                raise _stops("fuser -k")
            line.picks.append(name)
            return
        if name == "kill":
            _kill(args, line, from_input=through_xargs)
            return
        if name in _PID_PICKERS:
            if not (name == "ps" and _ps_by_pid(args)):
                line.picks.append(name)
            return
        if name in _SHELLS:
            _shell(args, feeds, line, depth=depth, upstream=upstream)
            return
        if name == "eval":
            if any(word.unread() or word.params for word in args):
                raise _unreadable("eval of what an expansion gives")
            _verdict(" ".join(word.text for word in args), line, depth=depth + 1)
            return
        if name in ("source", "."):
            if any(word.procsub or _from_input(word.text) for word in args[:1]):
                raise _unreadable("a script sourced from a command's output")
            return  # a file: out of sight, as every program's code is
        if name == "trap":
            if args and not args[0].text.startswith("-"):
                _script_word(args[0], line, depth=depth)
            return
        if name == "coproc":
            named = len(args) > 1 and args[1].text == "{" and not args[1].quoted
            words = args[1:] if named else args
            continue
        if name == "find":
            _find(args, line, depth=depth)
            return
        if name == "watch":
            rest = _after_options(args, _WATCH_VALUED, 0)
            if any(word.unread() for word in rest):
                raise _unreadable("a command watch is handed")
            _verdict(" ".join(word.text for word in rest), line, depth=depth + 1)
            return
        if name == "flock":
            for at, word in enumerate(args):
                if word.text in ("-c", "--command") and at + 1 < len(args):
                    _script_word(args[at + 1], line, depth=depth)
                    return
            words = _after_options(args, _FLOCK_VALUED, 1)
            continue
        if name in ("su", "runuser"):
            _su(args, line, depth=depth)
            return
        if name == "env":
            split, rest = _env(args)
            if split is not None:
                _script_word(split, line, depth=depth)
                return
            words = rest
            continue
        if name == "command" and any(word.text in ("-v", "-V") for word in args[:1]):
            return  # it says what a name is, and runs nothing
        if name in _WRAPPERS:
            valued, positional = _WRAPPERS[name]
            through_xargs = through_xargs or name == "xargs"
            words = _after_options(args, valued, positional)
            continue
        return


def _has_letter(text: str, letter: str) -> bool:
    """Whether the option word ``text`` is ``-<letter>``, or a cluster of short options with
    it (``-km``)."""
    return text.startswith("-") and not text.startswith("--") and letter in text[1:]


def _from_input(text: str) -> bool:
    return text in ("-", "/dev/stdin") or text.startswith("/dev/fd/")


def _after_options(args: Sequence[_Word], valued: frozenset[str], positional: int) -> list[_Word]:
    """``args`` from the command a wrapper runs: past its options (each in ``valued`` with its
    value, the next word's or a cluster's rest: ``-iu root``, ``-uroot``) and its
    ``positional`` words before the command."""
    at = 0
    while at < len(args):
        text = args[at].text
        if text == "--":
            at += 1
            break
        if text.startswith("--"):
            at += 2 if text in valued else 1
            continue
        if text.startswith("-") and len(text) > 1:
            step = 1
            for index in range(1, len(text)):
                if f"-{text[index]}" in valued:
                    step = 1 if index + 1 < len(text) else 2
                    break
            at += step
            continue
        break
    return list(args[at + positional :])


def _word_cut(word: _Word, text: str) -> _Word:
    """A word of the text ``text`` cut from ``word``, with what it holds."""
    return _Word(
        text=text,
        quoted=word.quoted,
        bare=[False] * len(text),
        subs=list(word.subs),
        params=list(word.params),
        braced=word.braced,
        arith=word.arith,
        procsub=word.procsub,
    )


def _env(args: Sequence[_Word]) -> tuple[_Word | None, list[_Word]]:
    """What ``env`` runs: the string its ``-S`` splits into a command, or the words of the
    command after its options and assignments."""
    at = 0
    while at < len(args):
        word = args[at]
        text = word.text
        if text == "--":
            at += 1
            break
        if text.startswith("--split-string="):
            return _word_cut(word, text.partition("=")[2]), []
        if text in ("-S", "--split-string"):
            return (args[at + 1] if at + 1 < len(args) else None), []
        if text.startswith("--"):
            at += 2 if text in ("--unset", "--chdir") else 1
            continue
        if text.startswith("-") and len(text) > 1:
            step = 1
            for index in range(1, len(text)):
                if text[index] == "S":
                    attached = text[index + 1 :]
                    if attached:
                        return _word_cut(word, attached), []
                    return (args[at + 1] if at + 1 < len(args) else None), []
                if text[index] in "uCP":
                    step = 1 if index + 1 < len(text) else 2
                    break
            at += step
            continue
        break
    rest = list(args[at:])
    while rest and rest[0].bare[:1] == [True] and _ASSIGNMENT.match(rest[0].text):
        rest = rest[1:]
    return None, rest


def _script_word(word: _Word, line: _Line, *, depth: int) -> None:
    """Read the script ``word`` hands a shell (``-c``, a trap's action, ``env -S``): refused
    when an expansion it cannot read would be part of it."""
    if word.unread():
        raise _unreadable("a script an expansion is part of")
    _verdict(word.text, line, depth=depth + 1)


def _shell_options(args: Sequence[_Word]) -> tuple[_Word | None, bool, list[_Word]]:
    """A shell's arguments read: the script it runs with ``-c`` (``--command``), whether it
    reads its script from its input (``-s``), and its operands."""
    commanded = from_input = False
    at = 0
    while at < len(args):
        text = args[at].text
        if text == "--":
            at += 1
            break
        if text in ("-o", "+o", "-O", "+O", "--rcfile", "--init-file", "-C", "--init-command"):
            at += 2
            continue
        if text == "--command":
            commanded = True
            at += 1
            break
        if text.startswith("--command="):
            return _word_cut(args[at], text.partition("=")[2]), False, []
        if text.startswith("--"):
            at += 1
            continue
        if text[:1] in ("-", "+") and len(text) > 1:
            commanded = commanded or "c" in text[1:]
            from_input = from_input or "s" in text[1:]
            at += 1
            continue
        break
    if commanded:
        return (args[at] if at < len(args) else None), False, []
    return None, from_input, list(args[at:])


def _shell(
    args: Sequence[_Word],
    feeds: Sequence[str],
    line: _Line,
    *,
    depth: int,
    upstream: Sequence[_Command],
) -> None:
    """Read what a shell runs: its ``-c`` script, its heredoc, or the script a pipeline prints
    into it. A script file is out of sight, as every program's code is."""
    for at, word in enumerate(args[:-1]):  # fish's init command runs before anything
        if word.text in ("-C", "--init-command"):
            _script_word(args[at + 1], line, depth=depth)
    script, from_input, operands = _shell_options(args)
    if script is not None:
        _script_word(script, line, depth=depth)
        return
    if operands and not from_input:
        if operands[0].procsub or _from_input(operands[0].text):
            raise _unreadable("a script a command prints into a shell")
        return
    for feed in feeds:  # `bash <<EOF`, `sh -s <<< "…"`: the script is its input
        _verdict(feed, line, depth=depth + 1)
    if feeds or not upstream:
        return
    printed = _piped_text(upstream)
    if printed is None:
        raise _unreadable("a script a command prints into a shell")
    _verdict(printed, line, depth=depth + 1)


def _piped_text(upstream: Sequence[_Command]) -> str | None:
    """What a pipeline's commands print, where it spells it out: one ``echo`` or ``printf`` of
    words with nothing to expand. ``None`` for anything else."""
    if len(upstream) != 1:
        return None
    words = upstream[0].words
    if not words or _program(words[0].text) not in ("echo", "printf"):
        return None
    if any(word.unread() or word.params for word in words):
        return None
    return " ".join(word.text for word in words[1:] if word.text not in ("-n", "-e", "-E"))


def _su(args: Sequence[_Word], line: _Line, *, depth: int) -> None:
    """Read the command ``su`` (``runuser``) is handed with ``-c``."""
    at = 0
    while at < len(args):
        text = args[at].text
        if text in ("-c", "--command", "--session-command") and at + 1 < len(args):
            _script_word(args[at + 1], line, depth=depth)
            return
        if text.startswith(("--command=", "--session-command=")):
            _script_word(_word_cut(args[at], text.partition("=")[2]), line, depth=depth)
            return
        at += 2 if text in _SU_VALUED else 1


def _scripts_handed(args: Sequence[_Word], line: _Line, *, depth: int) -> None:
    """For a program the environment names (``$SHELL``): any ``-c`` script it is handed, read
    as a shell's."""
    for at, word in enumerate(args[:-1]):
        short = _has_letter(word.text, "c") and len(word.text) <= 4
        if word.text in ("-c", "--command") or short:
            _script_word(args[at + 1], line, depth=depth)
            return


def _find(args: Sequence[_Word], line: _Line, *, depth: int) -> None:
    """Read the commands a ``find``'s ``-exec`` (``-execdir``, ``-ok``) would run."""
    at = 0
    while at < len(args):
        if args[at].text in ("-exec", "-execdir", "-ok", "-okdir"):
            end = at + 1
            while end < len(args) and args[end].text not in (";", "+"):
                end += 1
            _runs(args[at + 1 : end], (), line, depth=depth, upstream=())
            at = end
        at += 1


def _ps_by_pid(args: Sequence[_Word]) -> bool:
    """Whether this ``ps`` selects processes by pid alone (``-p <pid>``), which picks by no
    name: ``ps -o pgid= -p <pid>``, the heavy-run rules' read of a group."""
    by_pid = by_others = False
    at = 0
    while at < len(args):
        text = args[at].text
        if text in ("-p", "--pid", "-q", "--quick-pid"):
            by_pid, at = True, at + 2
            continue
        if text.startswith(("--pid=", "--quick-pid=")) or re.fullmatch(r"-[pq]\d[\d,]*", text):
            by_pid, at = True, at + 1
            continue
        if text.startswith("--"):
            at += 2 if text in ("--format", "--sort") else 1
            continue
        if text.startswith("-"):
            letters = re.match(r"-([^oOk]*)", text)
            selected = letters.group(1) if letters else ""
            by_others = by_others or bool(set(selected) & set("AeaxdNCuUgGts"))
            valued_next = len(text) == len(selected) + 2 and text[-1] in "oOk"  # `-o` alone
            at += 2 if valued_next else 1
            continue
        by_others = by_others or bool(set(text) & set("ax"))  # BSD's `aux`
        at += 1
    return by_pid and not by_others


# --- what a kill aims at -----------------------------------------------------------------------


def _kill(args: Sequence[_Word], line: _Line, *, from_input: bool) -> None:
    """Read a ``kill``: refused for ``-1``, ``0``, a group not the agent's own, or what it cannot
    read; a target it does not spell out (from ``xargs``, a parameter) is noted in ``line``."""
    if from_input:
        line.loose = True
    texts = [word.text for word in args]
    at = 0
    if texts[:1] and texts[0] in ("-l", "-L", "--list", "--table"):
        return
    if texts[:1] and texts[0] in ("-s", "-n", "--signal"):
        at = 2
    elif texts[:1] and texts[0].startswith("-") and texts[0] != "--":
        at = 1
    if at < len(texts) and texts[at] == "--":
        at += 1
    for word in args[at:]:
        _kill_target(word, line)


def _kill_target(word: _Word, line: _Line) -> None:
    if word.procsub or word.braced or word.arith or word.bare_any("*?["):
        raise _unreadable("a kill of a target an expansion gives")
    text = _spelled_values(word, line)
    if word.subs:
        if text.strip() == "-" + _SUB and len(word.subs) == 1:
            _group_read(word.subs[0], line)  # `-$(ps -o pgid= -p <pid>)`
            return
        if text.lstrip().startswith("-"):
            raise _unreadable("a kill of a process group a command prints")
        line.loose = True
        return
    if _params_left(word, text):
        if text.strip() in _OWN_JOB:
            return
        if text.lstrip().startswith("-"):
            raise _unreadable("a kill of a process group a parameter holds")
        line.loose = True
        return
    for each in _brace_words(text) if word.bare_any("{") else [text]:
        _kill_number(each.strip().rstrip("-").strip(), line)


def _kill_number(text: str, line: _Line) -> None:
    """A kill's spelled-out target: refused for ``-1``, ``0`` and a group not the agent's own;
    a pid, a job (``%1``) or anything else (which ``kill`` refuses) passes."""
    if not _SIGNED.fullmatch(text):
        return
    value = int(text)
    if value == -1:
        raise _stops("kill -1 (every process you own)")
    if value == 0:
        raise _stops("kill 0 (your whole process group)")
    if value < 0 and not _owns_group(-value, line.pid_env):
        raise _stops(f"kill of process group {-value}, which is not yours")


def _group_read(body: str, line: _Line) -> None:
    """A kill of the group ``$(body)`` prints: read when ``body`` is a ``ps`` of one pid's group
    (``ps -o pgid= -p <pid>``, then at most a formatter such as ``tr -d ' '``); the group of a
    job this shell started (``$!``) is its own."""
    script = _parse(body)
    pipelines = [pipeline for pipeline in script.pipelines if any(c.words for c in pipeline)]
    if script.nested or len(pipelines) != 1:
        raise _unreadable("a kill of a process group a command prints")
    first, *rest = pipelines[0]
    words = first.words
    if not words or _program(words[0].text) != "ps" or not _ps_by_pid(words[1:]):
        raise _unreadable("a kill of a process group a command prints")
    if not any("pgid" in word.text for word in words) or any(
        not c.words or _program(c.words[0].text) not in _FORMATTERS for c in rest
    ):
        raise _unreadable("a kill of a process group a command prints")
    pid = _pid_asked(words[1:])
    if pid in _OWN_JOB:
        return
    if pid is None or not pid.isdigit():
        raise _unreadable("a kill of a process group a command prints")
    group = _group_of(int(pid))
    if group is not None:
        _kill_number(str(-group), line)


def _pid_asked(args: Sequence[_Word]) -> str | None:
    """The one pid a ``ps -p`` asks for, as written."""
    for at, word in enumerate(args):
        text = word.text
        if text in ("-p", "--pid", "-q", "--quick-pid"):
            return args[at + 1].text.strip() if at + 1 < len(args) else None
        if text.startswith(("--pid=", "--quick-pid=")):
            return text.partition("=")[2].strip()
        if re.fullmatch(r"-[pq]\d+", text):
            return text[2:]
    return None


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


def _group_of(pid: int) -> int | None:
    """The process group of ``pid``; ``None`` for no such process, or no table."""
    for each, _, group in _process_groups() or []:
        if each == pid:
            return group
    return None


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
    for row in done.stdout.splitlines():
        parts = row.split()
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
