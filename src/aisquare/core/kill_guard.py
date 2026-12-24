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
Allowed: ``kill <pid>``, the agent's own jobs and process groups (``$!``, kept in a variable or
not), the pickers on their own, every mention of those names as an argument (a search, a
commit message, a file's name), and the setup a version manager or a shell hook documents
(``eval "$(fnm env)"``, :data:`_SETUP`), as its own docs write it.

Failing closed holds for those two places alone, so everyday shell must be read as what it is
(:class:`_ShellText`): a ``case``'s patterns, ``[[ … ]]``, an array's words, arithmetic and a
heredoc's text are no commands, though a substitution inside one is. A guard that refuses those
refuses what agents write all day, and some of what their own rules ask them to.

``[fleet] kill_guard = false`` (:data:`SWITCH`) leaves both layers out of the agents that start
after it. Nothing here reads it: an agent's hook stays as its launch wrote it, and refuses to
turn it.

A check, not a sandbox: a net for an agent's mistakes, not a wall against a person. Out of its
sight, by design:

- what a script's file runs, unless the same command line writes that file, from a heredoc or an
  ``echo``, and then runs it by its name: one written by an earlier command, by a block, moved
  first, or given to a shell as its input is not read;
- what another interpreter (Python, Perl, ``make``), another machine, or another program's own
  server runs, what a runner it does not know is handed (``uv run``), and what an alias stands for;
- a command handed on by two of the line's functions in turn, and picked pids that went through a
  function and then a file, or, in a script it reads, through either;
- a shell's rarer short forms: zsh's condition with its command and no braces, a descriptor
  given by name, a parameter's flags that run its text, arithmetic that evaluates a name's;
- pids a program copies to a file of its own choosing, and a program's name read from a file;
- words split where the line itself says words split, and names the shell fills unasked;
- a name built up by way of another and back, or lengthened only on a condition.

rlx bringing back the agents a signal ended (``services.revive``) is the backstop. A fault of its
own (a bug, an error) refuses the command and says so: what it has not read, it does not let run.

Import-light: run as ``python -P -m aisquare.core.kill_guard`` before every shell command of
every agent, it imports the standard library alone (some 30 ms), never the CLI.
"""

from __future__ import annotations

import contextlib
import fnmatch
import functools
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace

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

SWITCH = "fleet.kill_guard"
"""The setting that leaves both layers out of the agents that start after it is turned off
(``harness.denied_for``, ``tool_policy``). Only the owner sets it, never an agent."""

PID_ENV_FLAG = "--pid-env"
"""The hook's one option: the variable in which the agent hands its hooks its own pid
(``AgentCapabilities.pid_env``), the root of the processes that are its own."""

_PATTERN_KILLERS = frozenset({"pkill", "killall", "killall5", "skill"})
"""Programs that stop processes by name, pattern, user or terminal: refused wherever a command
line runs them. Named as an argument, they are a mention."""
_PID_PICKERS = frozenset(
    {"pgrep", "pidof", "ps", "lsof", "fuser", "pstree", "top", "ss", "netstat"}
)
"""Programs that print the pids of processes they pick: by name, user, file or port."""
_SHELLS = frozenset(
    {"sh", "bash", "zsh", "dash", "ksh", "mksh", "ash", "yash", "fish", "csh", "tcsh", "rbash"}
)
#: The shells that take what follows an ``o`` in its cluster as the option's name
#: (``-oerrexit``), and the next word only after an ``o`` that ends it; the others never do.
_NAME_ATTACHED = frozenset({"zsh", "ksh", "mksh", "yash"})
#: Words a shell reads as its own grammar before a command, never as the command.
_RESERVED = frozenset(
    {"!", "{", "}", "if", "then", "else", "elif", "fi", "do", "done", "while", "until"}
)
_LOOPS = frozenset({"for", "select", "foreach"})
_REPEATS = _LOOPS | {"while", "until", "repeat"}
#: Words a ``(`` may follow with no space between and still open a subshell or a pattern; after
#: any other, it is zsh's, in a file name's pattern (``**/*.(py|sh)``).
_BEFORE_GROUP = _RESERVED | {"time", "in", "esac", "coproc", "always"}
#: Words that open what is no command: a case's word, and what is left of one.
_NO_COMMAND = frozenset({"case", "esac", "in"})
#: Commands whose arguments are assignments (``export X=1``), and those that fill the names
#: they are given from their input.
_DECLARES = frozenset({"export", "local", "declare", "typeset", "readonly"})
_READS = frozenset({"read", "mapfile", "readarray"})
_ASSIGNMENT = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)(\[[^\]]*\])?(\+?)=")
_ARRAY_OPENS = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\[[^\]]*\])?\+?=")
_SUBSCRIPT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\[[^\]]*")
_SUBSCRIPT_END = re.compile(r"[^\]\n]*\](?=\+?=)")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_SPECIAL_PARAMS = "!@*#?$-0123456789"
#: ``${name}``, ``${name[…]}``, and the operators that give the name's own value
#: (``${name:?…}``) or another word (``${name:-word}``, ``${name:+word}``).
_BRACED = re.compile(
    r"([A-Za-z_][A-Za-z0-9_]*|[!@*#?$0-9-])(\[[^\]]*\])?(?:(:?[-=?+])(.*))?", re.DOTALL
)
#: A parameter that is an argument: ``$1``, ``"$@"``, ``${@:2}`` (named ``@+1``). In a function's
#: body it is kept with the function's name before it: what each call of it gives.
_ARGUMENT = re.compile(r"[1-9@*]")
_SHIFTED = re.compile(r"([@*]):(\d+)(?::\d+)?")
_ZSH_FLAGS = re.compile(r"^[=~^]{1,2}(?=[A-Za-z_@*])")
#: A parameter that names a shell: the environment's, or the shell's own name for itself or for
#: the last word before (``$_``). ``$0`` of a ``-c`` script is what its command line gives it.
_SHELL_PARAM = re.compile(r"(^|_)(SHELL|(BA|Z|DA|K)?SH)$|^(ZSH_NAME|ZSH_ARGZERO|_|(sh\(-c\) )?0)$")
_NUMBER = re.compile(r"^\d+$")
_SIGNED = re.compile(r"[+-]?\d+")
_PID_LIST = re.compile(r"[\d,\ue000-\uf8ff]+")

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
    "arch": (frozenset({"-e", "-d"}), 0),
    "script": (frozenset({"-t", "-T", "-F"}), 1),
    "ionice": (frozenset({"-c", "-n", "-p", "-P", "-u", "--class", "--classdata"}), 0),
    "chrt": (frozenset({"-T", "-P", "-D"}), 1),
    "taskset": (frozenset(), 1),
    "chroot": (frozenset({"--userspec", "--groups"}), 1),
    "busybox": (frozenset(), 0),
    "toybox": (frozenset(), 0),
}
#: The wrappers that take the command's arguments from their input.
_FEEDERS: dict[str, frozenset[str]] = {
    "xargs": frozenset({"-a", "-d", "-E", "-I", "-J", "-L", "-n", "-P", "-R", "-S", "-s"})
    | {"--arg-file", "--delimiter", "--eof", "--replace", "--max-lines", "--max-args"}
    | {"--max-procs", "--max-chars", "--process-slot-var"},
    "parallel": frozenset({"-a", "-C", "-d", "-I", "-j", "-L", "-N", "-n", "-P", "-S", "-s"})
    | {"--arg-file", "--colsep", "--delimiter", "--jobs", "--joblog", "--max-args", "--results"}
    | {"--delay", "--retries", "--timeout", "--tmpdir", "--workdir", "--env", "--sshlogin"},
}
#: rlx by each of its names, the words of its own wrapper (``rlx fleet gate -- <command>``, which
#: every agent puts before a heavy run), and what takes a value among the options on the way.
_RLX = frozenset({"rlx", "relax", "asq", "aisquare"})
_GATE = ("fleet", "gate")
_GATE_VALUED = frozenset({"--wait", "--min-free-mb", "--profile"})
_FLOCK_VALUED = frozenset({"-w", "--timeout", "-E", "--conflict-exit-code"})
_WATCH_VALUED = frozenset({"-n", "--interval", "-q", "--equexit"})
_SU_VALUED = frozenset({"-s", "--shell", "-g", "--group", "-G", "--supp-group", "-w"})
#: Every name a program word in a glob or braces may not be able to reach: past one of these,
#: what runs is the guard's to read, which a pattern hides.
_GUARDED = frozenset(
    {*_PATTERN_KILLERS, *_SHELLS, *_WRAPPERS, *_FEEDERS, "kill", "fuser", "eval", "source", "."}
    | {"trap", "env", "find", "watch", "flock", "su", "runuser", "coproc"}
)
#: The programs that may follow a ``ps`` that reads one pid's group, as ``tr -d ' '`` does.
_FORMATTERS = frozenset({"tr", "sed", "awk", "cut", "head", "tail"})
#: What is written there, no command reads back.
_NO_FILES = frozenset({"/dev/null", "/dev/stderr", "/dev/stdout", "/dev/tty"})
#: Programs that print what a file holds, with how many words they need to name one, and those
#: that only pass it on.
_FILE_READERS = {"cat": 1, "head": 1, "tail": 1, "sed": 2, "awk": 2, "cut": 2, "grep": 2, "jq": 2}
_FILTERS = _FILE_READERS.keys() | {"tr", "sort", "uniq"}
#: Programs that print what they work out, never a pid something else keeps.
_CALCULATORS = frozenset({"expr", "bc", "dc", "seq", "jot"})
_IN_A_SHELL = r"(?:bash|zsh)"
_ENV_INIT = rf"init -(?: --no-rehash)?(?: {_IN_A_SHELL})?"
_SETUP: dict[str, re.Pattern[str]] = {
    tool: re.compile(words)
    for tool, words in {
        "brew": r"shellenv(?: (?:bash|zsh|sh))?",
        "conda": r"shell\.(?:bash|zsh|posix) hook",
        "direnv": rf"(?:hook|export) {_IN_A_SHELL}",
        "fnm": rf"env(?: (?:--shell[ =]{_IN_A_SHELL}|--use-on-cd|--corepack-enabled"
        r"|--resolve-engines|--version-file-strategy[ =]recursive))*",
        "goenv": _ENV_INIT,
        "jenv": _ENV_INIT,
        "mamba": r"shell hook (?:-s |--shell[ =])(?:bash|zsh|posix)",
        "micromamba": r"shell hook (?:-s |--shell[ =])(?:bash|zsh|posix)",
        "mise": rf"activate(?: (?:{_IN_A_SHELL}|--shims|--quiet|-q|--no-hook-env))*"
        rf"|(?:hook-)?env -s {_IN_A_SHELL}",
        "nodenv": _ENV_INIT,
        "opam": r"env",
        "phpenv": _ENV_INIT,
        "pixi": r"shell-hook",
        "pyenv": rf"{_ENV_INIT}|init --path|virtualenv-init -",
        "rbenv": _ENV_INIT,
    }.items()
}
"""The version managers and shell hooks whose documentation has a shell ``eval`` what they print,
each with the words it documents for that (:func:`_sets_a_tool_up`). nvm, asdf, rustup and
SDKMAN document a file to source or a folder for the ``PATH``, which need no line here."""
_SETUP_FOLDERS = frozenset(
    {"/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/home/linuxbrew/.linuxbrew/bin"}
    | {"~/.local/bin"}
)
"""The folders those tools are documented to be in, beside each one's own (``~/.pyenv/bin``)."""
_CONDA_FOLDERS = frozenset(
    {"~/miniconda3/bin", "~/anaconda3/bin", "~/miniforge3/bin", "/opt/conda/bin"}
    | {"/opt/miniconda3/bin", "/opt/anaconda3/bin"}
)
_FOLDERS_OF: dict[str, frozenset[str]] = {
    "conda": _CONDA_FOLDERS,
    "mamba": _CONDA_FOLDERS,
    "fnm": frozenset({"~/.fnm", "~/.local/share/fnm"}),
}
_REMAKES_A_SHELL = frozenset(
    "alias autoload bind bindkey coproc disable emulate enable fc float function functions "  # noqa: SIM905
    "getln getopts hash history integer private rehash sched set setopt shopt trap unalias "
    "unfunction unhash unsetopt vared zcompile zformat zle zmodload zparseopts zpty "
    "zregexparse zstyle".split()
)
"""What changes how a shell reads or runs the commands after it, or fills a name out of sight."""
_READ_AT_START = frozenset({"BASH_ENV", "ENV", "ZDOTDIR", "SHELLOPTS", "BASHOPTS"})
"""The names a shell takes its options or a file to run from."""
_FILLS_INSIDE = re.compile(r"\$\{(?:[\s|]|[^}=]{0,200}=|[^}=]{200})")
"""``${name:=word}``, bash's ``${ command; }``, which runs in the shell itself, and any too long
to be a name's own."""
_PLAIN_VALUE = re.compile(r"[\w./:~+,@%= -]*")
"""A folder, a list of them, a version, an option: no character a shell reads as its own."""
_DEPTH = 8
"""How deep strings inside strings are read (``sh -c "bash -c '…'"``): past it, refused."""
_GRAMMAR_WORDS = 16
"""How many words into a command the grammar that opens it (``case``, ``for``) is looked for."""
_NESTING = 40
"""How deep substitutions are read inside one another: past it, refused."""
_BRACE_LIMIT = 64
_SECONDS = 2.0
"""The most processor time one command is read for, some ten times what the longest real ones
take: past it, refused. The hook's own timeout would let the command run."""
_APART = re.compile(r"[\s;&<>]")
_EMPTY = re.compile(r"\([ \t]*\)")
_EMPTY_ANYHOW = re.compile(r"\(\s*\)")
_PLAIN = re.compile(r"[^\\'\"`$<>#\s;|&()]+")
_PLAIN_QUOTED = re.compile(r'[^\\"`$]+')
"""Text with nothing in it for the shell to read, outside quotes and inside them."""
_VALUES = 256
"""The most values a word with parameters is read as: past it, refused."""
_LONGEST = 262_144
"""The most characters a value joined from others may have: past it, it is a hole that nothing is
known of (:data:`_GROWN`), and so is whatever it is joined to."""
_JOINED = 16_000_000
"""The most characters all joining together may make, some fifteen times the most a real command
was seen to take: past it, refused. It bounds the memory reading takes, on every system."""
WATCH_SECONDS = 5.0
"""How long the hook's process may take, whatever it does: past it, it refuses (:func:`_watch`).
Half of what Claude Code gives it, after which the command would run."""
_MEMORY = 512 * 1024 * 1024
"""The most memory reading may take, where the system says how much it took."""

# What a word holds that the shell fills in when it runs: one private-use character of the
# word's text stands for each (so a split, a strip or a path's last part keeps it whole), by its
# index in `_Word.holes`.
_FIRST_HOLE, _LAST_HOLE = "\ue000", "\uf8ff"
_HOLES = re.compile(f"[{_FIRST_HOLE}-{_LAST_HOLE}]")
_PIECES = re.compile(f"{_HOLES.pattern}|[^{_FIRST_HOLE}-{_LAST_HOLE}]+")
"""A word's parts: each expansion, and the text between."""
_NAMES_A_KILLER = re.compile(rf"\b({'|'.join(sorted(_PATTERN_KILLERS))}|kill|fuser)\b")
_PARAM, _SUB, _UNREAD, _FILED = "parameter", "substitution", "unread", "filed"
_PROCESS = "process substitution"
_GROWN = "grown"
"""A value past what is read (:data:`_LONGEST`): refused as a program, in a script, as a target."""
_SCRIPT_OF_A_SHELL = "sh(-c)"
"""What a ``-c`` script is kept as where a function's name is: it has arguments of its own."""


@dataclass(frozen=True)
class _Hole:
    """One expansion in a word: a parameter by ``name`` (with the word that stands in for it,
    ``${name:-word}``), a command substitution by its ``body`` (and the ``name`` of the variable
    it came through, if it did), or one whose result the guard does not read (an operator,
    arithmetic, ``<(…)``, a name a command fills)."""

    kind: str
    name: str = ""
    body: str = ""
    default: _Word | None = None
    many: bool = False
    """It can give any number of words though it is quoted, none among them (``"$@"``)."""
    keeps: bool = False
    """Its name keeps the word that stood in for it (``${name:=word}``)."""
    within: str = ""
    """The function a substitution is in, whose arguments its ``$1`` is."""


@dataclass
class _Word:
    """One word as the shell would pass it: quotes and escapes taken off, nothing expanded."""

    text: str = ""
    quoted: bool = False
    bare: list[bool] = field(default_factory=list)
    """For each character of :attr:`text`, whether it was outside quotes (a glob, a brace, an
    expansion whose value is split)."""
    holes: list[_Hole] = field(default_factory=list)
    elements: list[_Word] | None = None
    """The words of the array it assigns (``name=(…)``)."""

    def add_text(self, chars: str, *, quoted: bool) -> None:
        self.text += chars
        self.bare.extend([not quoted] * len(chars))
        self.quoted = self.quoted or quoted

    def add_hole(self, hole: _Hole, *, quoted: bool) -> None:
        if len(self.holes) > ord(_LAST_HOLE) - ord(_FIRST_HOLE):
            raise _TooMany(_unreadable("a word of that many expansions").said)
        self.text += chr(ord(_FIRST_HOLE) + len(self.holes))
        self.bare.append(not quoted)
        self.quoted = self.quoted or quoted
        self.holes.append(hole)

    def joined(self, other: _Word) -> _Word:
        """This word and ``other`` after it, as one."""
        _Clock.still_reading(len(self.text))
        both = _Word(self.text, self.quoted, [*self.bare], [*self.holes])
        both.add_word(other)
        return both

    def add_word(self, other: _Word) -> None:
        _Clock.still_reading(len(other.text))
        either = self.quoted or other.quoted
        if not _HOLES.search(other.text):
            self.text += other.text
            self.bare += other.bare
        else:
            for at, char in enumerate(other.text):
                hole = other.hole_of(char)
                quoted = not (at < len(other.bare) and other.bare[at])
                if hole is not None:
                    self.add_hole(hole, quoted=quoted)
                else:
                    self.add_text(char, quoted=quoted)
        self.quoted = either

    def hole_of(self, char: str) -> _Hole | None:
        return self.holes[ord(char) - ord(_FIRST_HOLE)] if _HOLES.match(char) else None

    def expansions(self, text: str | None = None) -> list[_Hole]:
        """The expansions in ``text``, a part of this word's (all of it by default)."""
        found = map(self.hole_of, _HOLES.findall(self.text if text is None else text))
        return [hole for hole in found if hole is not None]

    def part(self, start: int, end: int | None = None) -> _Word:
        return _Word(self.text[start:end], self.quoted, self.bare[start:end], self.holes)

    def bare_is(self, text: str) -> bool:
        """Whether this is the word ``text`` with nothing quoted: what a shell reads as its own."""
        return not self.quoted and self.text == text

    def bare_any(self, chars: str) -> bool:
        return any(char in chars and bare for char, bare in zip(self.text, self.bare, strict=False))

    def source(self) -> str:
        """This word as a script would spell it, for a shell it is handed to (``sh -c``)."""
        return _HOLES.sub(lambda found: _hole_source(self.hole_of(found.group())), self.text)


class _Unkept(_Word):
    """Where text is read only for what it runs: nothing of it is kept."""

    def add_text(self, chars: str, *, quoted: bool) -> None:
        return None

    def add_hole(self, hole: _Hole, *, quoted: bool) -> None:
        return None


def _hole_source(hole: _Hole | None) -> str:
    if hole is None:
        return ""
    name = hole.name.rpartition(" ")[2]
    if hole.kind == _PARAM and hole.default is None:
        if name[:2] in ("@+", "*+"):
            return f"${{{name[0]}:{int(name[2:]) + 1}}}"
        return "$" + name if name in _SPECIAL_PARAMS else f"${{{name}}}"
    if hole.kind == _PARAM and hole.default is not None:
        stands = f"{name}:-" if name else "_:+"
        return f"${{{stands}{hole.default.source()}}}"
    if hole.kind == _SUB:  # what a command gave a name is read through the name again
        return f"${{{name}}}" if name == hole.name and _NAME.fullmatch(name) else "$(:)"
    return "${_%_}"


@dataclass(frozen=True)
class _Feed:
    """What the line itself feeds a command's input: a here-string's ``word`` (or what a ``<
    <(…)`` prints, as one), or a heredoc's ``text``, which the shell ``expands`` unless its
    delimiter is quoted."""

    text: str = ""
    word: _Word | None = None
    expands: bool = False
    within: str = ""

    def as_word(self) -> _Word:
        if self.word is not None:
            return self.word
        read = _Word(quoted=True)
        if self.expands:
            _ShellText(self.text).read_quoted(0, read, _Bodies(self.within), whole=True)
        else:
            read.add_text(self.text, quoted=True)
        return read

    def spelled_out(self) -> bool:
        if self.word is not None:
            return not self.word.expansions()
        return not self.expands or ("$" not in self.text and "`" not in self.text)


@dataclass
class _Command:
    """One simple command: its words, and what is fed to its input (heredocs, here-strings)."""

    words: list[_Word] = field(default_factory=list)
    feeds: list[_Feed] = field(default_factory=list)
    within: str = ""
    """The function of the line whose body it is in."""
    writes: list[_Word] = field(default_factory=list)
    reads: list[str] = field(default_factory=list)
    """The files its output goes to (``> f``) and its input comes from (``< f``)."""


@dataclass
class _Bodies:
    """The substitution bodies of a script, each a script of its own, with the function each is
    in: ``$1`` is that function's argument, and no other's."""

    within: str = ""
    """The function being read now."""
    found: list[tuple[str, str]] = field(default_factory=list)

    def append(self, body: str) -> None:
        self.found.append((self.within, body))

    def extend(self, bodies: Iterable[str]) -> None:
        self.found.extend((self.within, body) for body in bodies)

    def scoped(self, name: str) -> str:
        """The parameter ``name`` as this function's own, when it is one of its arguments."""
        own = _ARGUMENT.match(name) or (name == "0" and self.within == _SCRIPT_OF_A_SHELL)
        return f"{self.within} {name}" if self.within and own else name


@dataclass
class _Script:
    """A command line read: its pipelines (each a list of commands), every substitution body in
    it, and the functions it defines."""

    pipelines: list[list[_Command]] = field(default_factory=lambda: [[_Command()]])
    nested: _Bodies = field(default_factory=_Bodies)
    functions: set[str] = field(default_factory=set)
    defines: bool = False
    """Whether it defines one, by any spelling (:attr:`functions` has those whose body is read), or
    may: a ``(`` right after a word, which in a pattern of zsh's can run a command too."""


@dataclass
class _Line:
    """What one command line does, across its pipelines and the scripts inside it. It is read
    twice: first for the names it assigns anywhere (``gathering``), then to judge it, so a name
    reads the same before and after the line that sets it (``trap 'kill $P' EXIT; …; P=$!``)."""

    pid_env: str | None
    gathering: bool = False
    picks: list[str] = field(default_factory=list)
    """The programs it runs that pick processes (:data:`_PID_PICKERS`)."""
    loose: bool = False
    """Whether it kills a target it does not spell out (``kill $p``, ``xargs kill``), but for a
    pid a file or a job keeps."""
    picking: set[str] = field(default_factory=set)
    """The substitutions' bodies that run one of them: what they print is picked."""
    spilled: bool = False
    """Whether it writes picked pids to a file (``pgrep x > f``): by way of a copy or another
    spelling, any file may then hold them."""
    written: set[str] = field(default_factory=set)
    """The files it writes what only may be picked to (a loop's output): those alone may."""
    scripts: dict[str, list[_Word]] = field(default_factory=dict)
    """What it writes to each file and spells out, by the file's name: a script, where the line
    runs that file (:func:`_runs_written`)."""
    runs: dict[str, list[Sequence[_Word]]] = field(default_factory=dict)
    """The arguments it runs each file with, by the file's name."""
    scripts_read: set[str] = field(default_factory=set)
    """The files it wrote that were read by now: once each is enough."""
    of_a_file: bool = False
    """Whether it is such a file's own text: refused for what it is sure to stop alone."""
    in_functions: list[tuple[list[_Command], bool]] = field(default_factory=list)
    """The pipelines in functions, and whether each runs a picker: what they write is looked at
    again once every call is read, which says what their arguments are."""
    fed: int = 0
    """How many ``xargs`` (``parallel``) the command being read is inside of."""
    names: dict[str, list[_Word]] = field(default_factory=dict)
    """Every value it gives each name: assignments, a loop's words, a command that fills it."""
    building: dict[str, list[_Word]] = field(default_factory=dict)
    """What each name may hold at this point: what ``NAME+=…`` is joined to."""
    arrays: dict[str, list[list[_Word]]] = field(default_factory=dict)
    """The words of each array it makes, by name; a function's ``"$@"``, by call."""
    resolved: dict[str, list[_Word] | None] = field(default_factory=dict)
    """What each name can be, its own names filled in, once worked out (``None``: being so)."""
    running: frozenset[str] = frozenset()
    """The names whose values the command being read is run from."""
    functions: set[str] = field(default_factory=set)
    """The functions it defines, and how many arguments each shifts away (:attr:`shifts`)."""
    shifts: dict[str, int] = field(default_factory=dict)
    altered: bool = False
    """Whether it may change what a tool's setup prints (:func:`_sets_a_tool_up`): anywhere, a
    function, an alias, a trap, an option of the shell; ahead of what is being judged, a loop."""
    handed: list[tuple[str, _Word]] = field(default_factory=list)
    """The values that must be plain for one: what each name was assigned ahead of what is being
    judged, in turn, and with no name all that ``export`` and its like, or ``env``, are given."""
    within: str = ""
    """The function the command being judged is in."""


class _Refused(Exception):
    """A verdict: the line :func:`refusal` returns."""

    def __init__(self, said: str) -> None:
        super().__init__(said)
        self.said = said


class _TooMany(_Refused):
    """Of a word of more values (:data:`_VALUES`) or expansions than are read."""


class _Spent(_Refused):
    """Of a command that took all the time or joining there is: the one refusal that ends the
    reading wherever it is, also while it only gathers names."""


class _Stopped(_Refused):
    """Of a command that is sure to stop what it did not start, not of one that is not read."""

    def __init__(self, what: str) -> None:
        super().__init__(f"rlx refused {what}: it can stop other agents' processes. {SAFE_WAY}")
        self.what = what


def _stops(what: str) -> _Stopped:
    return _Stopped(what)


def _unreadable(what: str) -> _Refused:
    return _Refused(
        f"rlx refused {what}, which it cannot read before it runs: spell it out. {SAFE_WAY}"
    )


def _faulted(fault: Exception) -> str:
    """The refusal of a command the guard itself failed on: what it has not read, it does not let
    run. It names the fault, so one of the guard's own making is found."""
    return (
        f"rlx refused this command: its kill guard failed reading it ({type(fault).__name__}). "
        f"Say it in simpler pieces. {SAFE_WAY}"
    )


class _Clock:
    """The processor time left to read one command (:data:`_SECONDS`), and the characters that
    may still be joined for it (:data:`_JOINED`)."""

    ends = float("inf")
    joins = _JOINED

    @classmethod
    def still_reading(cls, joining: int = 0) -> None:
        cls.joins -= joining
        if cls.joins < 0 or time.process_time() > cls.ends:
            raise _Spent(_unreadable("a command this long or this tangled").said)


def refusal(command: str, *, pid_env: str | None = None) -> str | None:
    """Why ``command`` may not run in an agent's shell, in one line ending with
    :data:`SAFE_WAY`; ``None`` when it may. ``pid_env`` names the variable that holds the
    agent's own pid, the root of the process groups that are its own (:func:`_owns_group`)."""
    text = _HOLES.sub("\ufffd", command)
    _Clock.ends, _Clock.joins = time.process_time() + _SECONDS, _JOINED
    try:
        _read_through(text, _Line(pid_env), depth=0)
    except _Refused as refused:
        return refused.said
    except Exception as fault:
        return _faulted(fault)
    finally:
        _Clock.ends = float("inf")
    return None


def _read_through(
    text: str, line: _Line, *, depth: int, calls: Iterable[Sequence[_Word]] = ()
) -> None:
    """Read ``text`` into ``line``, which may know names by now: for the names it gives, once more
    where it has functions, now that all they do is known, and then to judge it. ``calls``: the
    arguments it is run with, each time."""
    names, arrays, scripts = line.names, line.arrays, line.scripts
    line.gathering = True
    for again in (False, True):
        if again and not line.functions:
            break
        line.names = {name: [*values] for name, values in names.items()}
        line.arrays = {name: [*values] for name, values in arrays.items()}
        line.scripts = {name: [*written] for name, written in scripts.items()}
        line.building, line.resolved, line.runs, line.picks = {}, {}, {}, []
        for args in calls:
            _called_with(line, "", args)
        _verdict(text, line, depth=depth)
    for pipeline, picked in line.in_functions:
        _notes_writes(pipeline, line, picked=picked)
    line.gathering = False
    _verdict(text, line, depth=depth)
    if line.picks and line.loose:
        pickers = ", ".join(dict.fromkeys(line.picks))
        raise _stops(f"a kill of processes that {pickers} chose")


def _verdict(text: str, line: _Line, *, depth: int, within: str | None = None) -> None:
    """Read ``text`` as a command line into ``line``; raises :class:`_Refused`. ``within``: the
    function it is in, by default the one being judged."""
    if not text.strip():
        return
    if depth > _DEPTH:
        raise _unreadable("a command nested deeper than it reads")
    around = line.within
    script = _script_of(text, around if within is None else within)
    line.functions |= script.functions
    line.altered |= script.defines or _FILLS_INSIDE.search(text.replace("\\\n", "")) is not None
    try:
        ahead = line.altered, line.handed
        if not line.gathering:  # read before what stands ahead of it, whose shell it leaves as is
            line.altered, line.handed = True, []
        for inside, body in script.nested.found:
            picked = len(line.picks)
            _verdict(body, line, depth=depth + 1, within=inside)
            if len(line.picks) > picked:
                line.picking.add(body)
        if not line.gathering:
            line.altered, line.handed = ahead
        for pipeline in script.pipelines:
            picked = len(line.picks)
            for at, command in enumerate(pipeline):
                line.within = command.within
                try:
                    _judge(command, line, depth=depth, upstream=pipeline[:at])
                except _Refused as refused:
                    sure = not line.of_a_file or isinstance(refused, _Stopped)
                    if isinstance(refused, _Spent) or (sure and not line.gathering):
                        raise
            if line.gathering:
                _notes_writes(pipeline, line, picked=len(line.picks) > picked)
                if any(command.within for command in pipeline):
                    line.in_functions.append((pipeline, len(line.picks) > picked))
    finally:
        line.within = around


# --- reading a command line ------------------------------------------------------------------


@functools.lru_cache(maxsize=512)
def _script_of(text: str, within: str = "") -> _Script:
    """``text`` read as a POSIX shell (bash, zsh) reads it, far enough to find each command.
    ``within``: the function it is in."""
    return _ShellText(text).read_script(0, within=within)[0]


class _ShellText:
    """One text being read as shell source. A substitution is read by the same grammar as the
    line around it, so a ``)`` in a heredoc, a comment or a ``case`` pattern inside it never
    ends it early; where each one ends is kept (:attr:`_ends`), so each is read once."""

    def __init__(self, text: str, nesting: int = 0) -> None:
        self.text = text
        self.nesting = nesting
        self._ends: dict[int, int | None] = {}

    def substitution_end(self, start: int) -> int:
        """The index past the ``)`` that closes the ``$(`` (``<(``) whose body starts at
        ``start``; the end of the text when nothing does."""
        if start not in self._ends:
            if self.nesting >= _NESTING:
                raise _unreadable("substitutions nested deeper than it reads")
            self.nesting += 1
            try:
                self._ends[start] = self.read_script(start, closing=True)[1]
            finally:
                self.nesting -= 1
        end = self._ends[start]
        return len(self.text) if end is None else end

    def read_script(
        self, i: int, *, closing: bool = False, listing: bool = False, within: str = ""
    ) -> tuple[_Script, int | None]:
        """The commands from ``i``; with ``closing``, up to the ``)`` that closes them, and the
        index past it (``None``: none does). ``listing``: an array's words, where no word opens
        a ``case``, a condition or an array."""
        text, n = self.text, len(self.text)
        script = _Script(nested=_Bodies(within))
        script.pipelines[0][0].within = within
        word: _Word | None = None
        target: str | None = None
        """What the next word is, when it is no argument: ``herestring``, ``write``, ``read``,
        or ``nowhere`` for where errors go or a descriptor's copy."""
        pending: list[tuple[str, bool, bool, _Command]] = []
        """Each heredoc whose body is to come: its delimiter, whether that was quoted, whether
        its lines lose their tabs, and the command it feeds."""
        parens = braces = cases = 0
        naming: str | None = None
        """A function just named, whose body is next."""
        functions: list[tuple[str, str, int]] = []
        """Each function whose body is being read: the one around it, and the ``{`` or ``(`` (by
        its depth) that opened it."""
        pattern = condition = False
        """Reading a ``case``'s pattern, or inside ``[[ … ]]``: never commands."""
        extglob = 0

        def command_now() -> _Command:
            return script.pipelines[-1][-1]

        def words_so_far() -> list[_Word]:
            """The command being read, past the grammar in front of it; all of it once it is too
            long to be the start of a ``case`` or a loop."""
            words = command_now().words
            return words if len(words) > _GRAMMAR_WORDS else _past_grammar(words)

        def end_word() -> None:
            nonlocal word, target, cases, pattern, condition, naming
            if word is None:
                return
            done, word = word, None
            if target is not None:
                kept = command_now()
                printed = [hole for hole in done.expansions() if hole.kind == _PROCESS]
                if target == "read" and printed:  # `< <(…)`: fed what a command prints
                    done = _Word()
                    done.add_hole(replace(printed[0], kind=_SUB), quoted=False)
                    target = "herestring"
                if target == "herestring":
                    kept.feeds.append(_Feed(word=done))
                elif target != "nowhere":
                    if target == "write":
                        kept.writes.append(done)
                    else:
                        kept.reads.append(done.source())
                target = None
                return
            before = command_now().words
            if done.bare_is("{") and before and _ends_a_block(before):
                new_command(piped=False)  # zsh's `if [[ … ]] { … }`, `{ … } always { … }`
            elif done.bare_is("}") and braces and before and not (listing or condition):
                new_command(piped=False)  # zsh's `{ … }`, with no `;` before its end
            if done.bare_is("function") and not (listing or condition or _past_grammar(before)):
                script.defines = True
            command_now().words.append(done)
            if listing:
                return
            if condition:
                condition = not done.bare_is("]]")
                return
            if done.bare_is("{") or done.bare_is("}"):
                brace(done.text)
            naming = None if done.text != "{" else naming
            words = words_so_far()
            if len(words) == 1 and done.bare_is("[["):
                condition = True
            elif len(words) == 1 and done.bare_is("esac") and cases:
                cases -= 1
            elif len(words) == 3 and words[0].bare_is("case") and done.bare_is("in"):
                cases += 1
                pattern = True
                new_command(piped=False)

        def brace(mark: str) -> None:
            """Follow a ``{`` in a command's place, or the ``}`` of one: where a function's body
            starts and ends."""
            nonlocal braces, naming
            words = command_now().words
            if mark == "{" and not _past_grammar(words):
                braces += 1
                for at, each in enumerate(words[:-1]):
                    if each.bare_is("function"):
                        naming = words[at + 1].text
                opens("{", braces)
            elif mark == "}" and braces:
                closes("{", braces)
                braces -= 1

        def opens(mark: str, depth: int) -> None:
            nonlocal naming
            if naming is not None:
                functions.append((script.nested.within, mark, depth))
                script.functions.add(naming)
                script.nested.within = command_now().within = naming
                naming = None

        def closes(mark: str, depth: int) -> None:
            if functions and functions[-1][1:] == (mark, depth):
                script.nested.within = functions.pop()[0]

        def new_command(*, piped: bool) -> None:
            end_word()
            fresh = _Command(within=script.nested.within)
            if piped:
                script.pipelines[-1].append(fresh)
            else:
                script.pipelines.append([fresh])

        while i < n:
            _Clock.still_reading()
            char = text[i]
            nxt = text[i + 1] if i + 1 < n else ""
            if word is not None and char in " \t<>|&;()" and _SUBSCRIPT.fullmatch(word.text):
                # `a[1<<2]=5`: an element's place, read as arithmetic
                rest = _SUBSCRIPT_END.match(text, i)
                if rest is not None and all(map(_is_assignment, words_so_far())):
                    script.nested.extend(_quoted_bodies(rest.group(), self.nesting))
                    word.add_text(rest.group(), quoted=False)
                    i = rest.end()
                    continue
            if char in "<>" and nxt == "(":
                end_word()
                close = self.substitution_end(i + 2)
                script.nested.append(text[i + 2 : close - 1])
                word = _Word()
                word.add_hole(
                    _Hole(_PROCESS, body=text[i + 2 : close - 1], within=script.nested.within),
                    quoted=False,
                )
                end_word()
                i = close
                continue
            if pattern and char in " \t\n|();&<>#":
                # `esac` where a pattern would start ends the case; any other word here is one.
                if word is not None and word.bare_is("esac") and not command_now().words:
                    pattern = False
                    end_word()
                    continue
                if char == "(" and word is not None:
                    extglob += 1
                elif char == ")" and extglob:
                    extglob -= 1
                elif char == ")":
                    end_word()
                    command_now().words.clear()
                    pattern = False
                    new_command(piped=False)
                elif char == "#" and word is None:
                    i = _line_end(text, i)
                    continue
                elif word is not None:
                    end_word()
                i += 1
                continue
            if condition and char in "()|&<>;" and not (word is not None and word.bare_is("]]")):
                word = word or _Word()
                word.add_text(char, quoted=False)
                i += 1
                continue
            if char == "\\":
                if nxt and nxt != "\n":
                    word = word or _Word()
                    word.add_text(nxt, quoted=True)
                i += 2
                continue
            if char in "'\"`$":
                held = word or _Word()
                after = self._quote_or_expansion(i, held, script.nested)
                if after != i:
                    word, i = held, after
                    continue
            if char == "#" and word is None and not condition:
                i = _line_end(text, i)
                continue
            if char in " \t":
                end_word()
                i += 1
                continue
            if char == "\n":
                end_word()
                words = words_so_far()
                if not condition and not (len(words) == 2 and words[0].bare_is("case")):
                    new_command(piped=False)
                i += 1
                for delimiter, quoted, strip, owner in pending:
                    body, i = _heredoc(text, i, delimiter, strip, closing=closing)
                    within_now = script.nested.within
                    owner.feeds.append(_Feed(body, expands=not quoted, within=within_now))
                    if not quoted:
                        script.nested.extend(_quoted_bodies(body, self.nesting))
                pending.clear()
                continue
            if char == ";":
                new_command(piped=False)
                clause = re.compile(r";;&|;;|;&|;\|").match(text, i)
                pattern = clause is not None and cases > 0
                i = clause.end() if clause is not None else i + 1
                continue
            if char == "|":
                new_command(piped=nxt != "|")
                i += 2 if nxt and nxt in "|&" else 1
                continue
            if char == "&":
                if nxt == ">":
                    end_word()
                    target = "write"
                    i += 3 if text.startswith("&>>", i) else 2
                    continue
                new_command(piped=False)
                i += 2 if nxt and nxt in "&!|" else 1  # zsh's `&!` and `&|` end one too
                continue
            if (
                char == "("
                and word is not None
                and not (_ARRAY_OPENS.fullmatch(word.text) or _EMPTY.match(text, i))
            ):
                if not word.quoted and word.text in _BEFORE_GROUP:
                    end_word()  # `if(`, `in(`: as with a space between
                    continue
                script.defines = True
                close = self.substitution_end(i + 1)
                if self._ends[i + 1] is None or _APART.search(text, i, close):
                    # It closes nothing, or holds what no pattern does: commands, all of it.
                    end_word()
                    continue
                if word.bare_is("="):  # zsh's `=(…)`: a file of what a command prints
                    script.nested.append(text[i + 1 : close - 1])
                else:
                    script.nested.extend(_quoted_bodies(text[i + 1 : close - 1], self.nesting))
                word.add_text(text[i:close], quoted=False)
                i = close
                continue
            if char == "(":
                if not listing:
                    past = self._group_opens(i, word, words_so_far(), script)
                    if past is not None:
                        if word is None or word.elements is None:
                            if not text[i + 1 : past - 1].strip():
                                # `name()`: what a function is called, no command
                                called = word or command_now().words[-1]
                                word, naming, script.defines = None, called.text, True
                                command_now().words.clear()
                            elif command_now().words[-1:] and not text.startswith("((", i):
                                new_command(piped=False)  # zsh's `for x (…)`: its body is next
                            word = None
                        i = past
                        continue
                if _EMPTY_ANYHOW.match(text, i):  # zsh's `f g() …`, and its `() …`
                    script.defines = True
                held_name = naming
                new_command(piped=False)
                parens += 1
                naming = held_name
                opens("(", parens)
                i += 1
                continue
            if char == ")":
                if closing and parens == 0:
                    end_word()
                    return script, i + 1
                end_word()
                closes("(", parens)
                parens = max(0, parens - 1)
                new_command(piped=False)
                i += 1
                continue
            if char in "<>":
                errors = word is not None and word.bare_is("2")
                if word is not None and not word.quoted and _NUMBER.match(word.text):
                    word = None  # the descriptor of `2>`, never a word
                end_word()
                target, i = _redirection(text, i)
                if target == "write" and (errors or re.compile(r"(?<=&)[\d-]").match(text, i)):
                    target = "nowhere"
                if target in ("heredoc", "heredoc-"):
                    delimiter, quoted, i = _delimiter(text, i)
                    pending.append((delimiter, quoted, target == "heredoc-", command_now()))
                    target = None
                continue
            word = word or _Word()
            plain = _PLAIN.match(text, i)
            run = plain.group() if plain is not None else char
            word.add_text(run, quoted=False)
            i += len(run)
        end_word()
        return script, None

    def _group_opens(
        self, i: int, word: _Word | None, words: Sequence[_Word], script: _Script
    ) -> int | None:
        """What the ``(`` at ``i`` opens when it is no subshell: an array's words (kept on
        ``word``), a zsh loop's, an arithmetic command, or the ``()`` of a function. The index
        past it; ``None`` for a subshell."""
        text = self.text
        loop = len(words) == 2 and not words[0].quoted and words[0].text in _LOOPS
        array = word is not None and not word.quoted and _ARRAY_OPENS.fullmatch(word.text)
        if array or (word is None and loop):
            listed, end = self.read_script(
                i + 1, closing=True, listing=True, within=script.nested.within
            )
            if end is None:  # no array after all: bash drops the line and reads the next
                script.nested.append(text[_line_end(text, i) :])
                return None
            script.nested.found.extend(listed.nested.found)
            found = [
                each for pipeline in listed.pipelines for one in pipeline for each in one.words
            ]
            if word is not None:
                word.elements = found
            else:
                script.pipelines[-1][-1].words.extend([_Word("in"), *found])
            return end
        if word is None and text.startswith("((", i) and len(words) <= 1:
            end = self._arithmetic_end(i + 2)
            if end is not None and (not words or words[0].text in _LOOPS):
                script.nested.extend(_quoted_bodies(text[i + 2 : end - 2], self.nesting))
                return end
        named = len(words) == (1 if word is None else 0)
        empty = _EMPTY.match(text, i)
        return empty.end() if named and empty is not None else None

    def _arithmetic_end(self, start: int) -> int | None:
        """The index past the ``))`` that closes the ``((`` before ``start``; ``None`` when what
        closes it is no such pair, which makes it a subshell's first parenthesis."""
        text, n, depth, i = self.text, len(self.text), 2, start
        while i < n:
            if not i % 256:
                _Clock.still_reading()
            if text[i] == "\\":
                i += 2
                continue
            if text.startswith("$(", i) and not text.startswith("$((", i):
                i = self.substitution_end(i + 2)
                continue
            if text[i] == "(":
                depth += 1
            elif text[i] == ")":
                depth -= 1
                if depth == 1:
                    return i + 2 if text.startswith("))", i) else None
            i += 1
        return None

    def _quote_or_expansion(self, i: int, held: _Word, nested: _Bodies) -> int:
        """Read the quote, backquote or ``$`` at ``i`` into ``held``, every body it runs into
        ``nested``: the index after it, ``i`` for a dollar sign of its own."""
        text, n = self.text, len(self.text)
        char = text[i]
        if char == "'":
            close = text.find("'", i + 1)
            close = n if close < 0 else close
            held.add_text(text[i + 1 : close], quoted=True)
            return close + 1
        if char == '"':
            return self.read_quoted(i + 1, held, nested)
        if char == "`":
            return self._backquoted(i, held, nested, quoted=False)
        return self._dollar(i, held, nested, quoted=False)

    def read_quoted(self, i: int, held: _Word, nested: _Bodies, *, whole: bool = False) -> int:
        """Read double-quoted text from ``i`` into ``held``: the index past its closing quote.
        ``whole``: all of the text, whose double quotes are its own (a heredoc's body)."""
        text, n = self.text, len(self.text)
        held.quoted = True  # `""` is a word too
        while i < n:
            _Clock.still_reading()
            char = text[i]
            if char == '"' and not whole:
                return i + 1
            if char == "\\" and i + 1 < n and text[i + 1] in '"\\$`\n':
                if text[i + 1] != "\n":
                    held.add_text(text[i + 1], quoted=True)
                i += 2
                continue
            after = i
            if char == "`":
                after = self._backquoted(i, held, nested, quoted=True)
            elif char == "$":
                after = self._dollar(i, held, nested, quoted=True)
            if after != i:
                i = after
                continue
            plain = _PLAIN_QUOTED.match(text, i)
            run = plain.group() if plain is not None else char
            held.add_text(run, quoted=True)
            i += len(run)
        return n

    def _backquoted(self, i: int, held: _Word, nested: _Bodies, *, quoted: bool) -> int:
        close = _backtick_end(self.text, i + 1)
        body = re.sub(r"\\([`$\\])", r"\1", self.text[i + 1 : close])
        nested.append(body)
        held.add_hole(_Hole(_SUB, body=body, within=nested.within), quoted=quoted)
        return close + 1

    def _dollar(self, i: int, held: _Word, nested: _Bodies, *, quoted: bool) -> int:
        """Read the expansion at ``text[i] == "$"``."""
        text, n = self.text, len(self.text)
        nxt = text[i + 1] if i + 1 < n else ""
        if text.startswith("$((", i):
            end = self._arithmetic_end(i + 3)
            if end is not None:
                nested.extend(_quoted_bodies(text[i + 3 : end - 2], self.nesting))
                held.add_hole(_Hole("arithmetic"), quoted=quoted)
                return end
        if nxt == "[" and "]" in text[i:]:  # `$[1<<2]`, the old spelling of `$((…))`
            close = text.index("]", i) + 1
            nested.extend(_quoted_bodies(text[i + 2 : close - 1], self.nesting))
            held.add_hole(_Hole("arithmetic"), quoted=quoted)
            return close
        if nxt == "(":
            close = self.substitution_end(i + 2)
            body = text[i + 2 : close - 1]
            nested.append(body)
            held.add_hole(_Hole(_SUB, body=body, within=nested.within), quoted=quoted)
            return close
        if nxt == "{":
            close = self._brace_end(i + 2, quoted=quoted)
            hole = self._braced(text[i + 2 : close - 1], nested, quoted=quoted)
            held.add_hole(hole, quoted=quoted)
            return close
        if nxt == "'" and not quoted:
            close, decoded = _ansi_c(text, i + 2)
            held.add_text(decoded, quoted=True)
            return close
        if nxt == '"' and not quoted:
            return self.read_quoted(i + 2, held, nested)
        named = _NAME.match(text, i + 1)
        if named is not None:
            held.add_hole(_Hole(_PARAM, named.group()), quoted=quoted)
            return named.end()
        if nxt and nxt in _SPECIAL_PARAMS:
            held.add_hole(_Hole(_PARAM, nested.scoped(nxt), many=nxt in "@*"), quoted=quoted)
            return i + 2
        return i

    def _brace_end(self, i: int, *, quoted: bool) -> int:
        """The index past the ``}`` that closes the ``${`` before ``i``."""
        text, n = self.text, len(self.text)
        while i < n:
            if not i % 256:
                _Clock.still_reading()
            char = text[i]
            if char == "}":
                return i + 1
            if char == "\\":
                i += 2
            elif char == "'" and not quoted:
                close = text.find("'", i + 1)
                i = n if close < 0 else close + 1
            elif char == '"':
                i = self.read_quoted(i + 1, _Unkept(), _Bodies())
            elif char == "`":
                i = _backtick_end(text, i + 1) + 1
            elif text.startswith("$(", i) or (not quoted and text[i : i + 2] in ("<(", ">(")):
                i = self.substitution_end(i + 2)
            elif text.startswith("${", i):
                i = self._brace_end(i + 2, quoted=quoted)
            else:
                i += 1
        return n

    def _braced(self, body: str, nested: _Bodies, *, quoted: bool) -> _Hole:
        """What ``${body}`` gives: a parameter, with the word that stands in for it when it has
        one, or a result that is not read (``${x%.*}``, ``${#x}``)."""
        if not quoted:  # `${x:-<(…)}`
            inner = _ShellText(body, self.nesting + 1)
            for opened in re.finditer(r"[<>]\(", body):
                start = opened.span()[1]
                nested.append(body[start : inner.substitution_end(start) - 1])
        body = _ZSH_FLAGS.sub("", body)  # `${=name}`: the name's own value, split
        found = _SHIFTED.fullmatch(body)
        if found is not None:
            away = max(0, int(found.group(2)) - 1)
            name = found.group(1) + (f"+{away}" if away else "")
            return _Hole(_PARAM, nested.scoped(name), many=True)
        found = _BRACED.fullmatch(body)
        if found is None:
            nested.extend(_quoted_bodies(body, self.nesting))
            return _Hole("operator")
        name, index, operator, rest = found.groups()
        many = name in ("@", "*") or index in ("[@]", "[*]")
        nested.extend(_quoted_bodies(index or "", self.nesting))
        if not operator or operator.endswith("?") or not rest:
            nested.extend(_quoted_bodies(rest or "", self.nesting))
            return _Hole(_PARAM, nested.scoped(name), many=many)
        if self.nesting >= _NESTING:
            raise _unreadable("substitutions nested deeper than it reads")
        default = _Word()
        _ShellText(rest, self.nesting + 1).read_quoted(0, default, nested, whole=True)
        if rest[:1] == rest[-1:] and rest[:1] in ("'", '"') and len(rest) > 1:
            default = default.part(1, -1)
        # `${name:+word}` gives the word or nothing, never the name's value.
        return _Hole(
            _PARAM,
            "" if operator.endswith("+") else nested.scoped(name),
            default=default,
            keeps=operator.endswith("="),
        )


def _quoted_bodies(text: str, nesting: int) -> list[str]:
    """The bodies of the substitutions a shell runs in ``text``, read as it reads the inside of
    double quotes: an unquoted heredoc's body, arithmetic, an operator's word."""
    if nesting >= _NESTING:
        raise _unreadable("substitutions nested deeper than it reads")
    nested = _Bodies()
    if "$" in text or "`" in text:
        _ShellText(text, nesting + 1).read_quoted(0, _Unkept(), nested, whole=True)
    return [body for _, body in nested.found]


def _line_end(text: str, i: int) -> int:
    end = text.find("\n", i)
    return len(text) if end < 0 else end


def _ends_a_block(words: Sequence[_Word]) -> bool:
    """Whether a ``{`` after ``words`` opens zsh's next block: after ``]]``, ``}`` or ``}
    always``."""
    last = words[-2] if words[-1].bare_is("always") and len(words) > 1 else words[-1]
    return last.bare_is("}") or (last is words[-1] and last.bare_is("]]"))


def _delimiter(text: str, i: int) -> tuple[str, bool, int]:
    """A heredoc's delimiter from ``i``, as it is written (a shell expands nothing in it), its
    quotes off; whether it had any; and the index after it."""
    while i < len(text) and text[i] in " \t":
        i += 1
    said: list[str] = []
    quoted = False
    while i < len(text) and text[i] not in " \t\n;|&()<>":
        if text[i] in "'\"":
            close = text.find(text[i], i + 1)
            close = len(text) if close < 0 else close
            said.append(text[i + 1 : close])
            quoted, i = True, close + 1
        elif text[i] == "\\":
            said.append(text[i + 1 : i + 2])
            quoted, i = True, i + 2
        elif text[i] == "`" or text.startswith("$(", i):  # no more than its text, either
            close = text.find("`" if text[i] == "`" else ")", i + 1)
            close = len(text) if close < 0 else close + 1
            said.append(text[i:close])
            i = close
        else:
            said.append(text[i])
            i += 1
    return "".join(said), quoted, i


def _redirection(text: str, i: int) -> tuple[str, int]:
    """What the redirection at ``i`` makes of the next word, and the index past its operator."""
    if text.startswith("<<<", i):
        return "herestring", i + 3
    if text.startswith("<<-", i):
        return "heredoc-", i + 3
    if text.startswith("<<", i):
        return "heredoc", i + 2
    start = i
    while i < len(text) and text[i] in "<>&|":
        i += 1
    return "write" if ">" in text[start:i] else "read", i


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


def _heredoc(
    text: str, i: int, delimiter: str, strip: bool, *, closing: bool = False
) -> tuple[str, int]:
    """A heredoc's body from ``i`` (the line after its operator's) to the line that is
    ``delimiter``, and the index after that line. ``closing``: inside a substitution, whose
    ``)`` may follow the delimiter on its line."""
    lines: list[str] = []
    n = len(text)
    while i < n:
        end = text.find("\n", i)
        end = n if end < 0 else end
        line = text[i:end]
        shown = line.lstrip("\t") if strip else line
        if shown == delimiter:
            return "\n".join(lines), min(end + 1, n)
        if closing and shown.startswith(delimiter + ")"):
            return "\n".join(lines), i + len(line) - len(shown) + len(delimiter)
        i = end + 1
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


# --- what a word can be ----------------------------------------------------------------------


def _filled(word: _Word, line: _Line) -> list[_Word]:
    """``word`` with each parameter the line gives a value in that value: one word for each it
    can be. A parameter from the environment stays one."""
    ways = [_Word(quoted=word.quoted)]
    most = _LONGEST + len(word.text)
    for found in _PIECES.finditer(word.text):
        hole = word.hole_of(found.group())
        each = [word.part(*found.span())]
        if hole is not None and hole.kind == _PARAM:
            each = _hole_values(hole, line, quoted=not word.bare[found.start()])
        elif hole is not None and hole.kind == _SUB and len(word.text) == 1:
            printed = _printed_words(hole) or []
            each = [one for name in printed for one in _filled(name, line)] or each
        _Clock.still_reading()
        if len(ways) * len(each) > _VALUES:
            raise _TooMany(_unreadable("a word of that many values").said)
        if len(each) > 1:
            ways = [way.joined(_Word()) for way in ways for _ in each]
        ways = [_grows(way, each[at % len(each)], most) for at, way in enumerate(ways)]
    return ways


def _grows(word: _Word, other: _Word, most: int) -> _Word:
    """``word`` with ``other`` put after it: past ``most`` characters, or past the expansions a
    word is read with, one hole nothing is known of (:data:`_GROWN`), and so with one of those."""
    grown = _is_grown(word) or _is_grown(other)
    if not grown and len(word.text) + len(other.text) <= most:
        try:
            word.add_word(other)
            return word
        except _TooMany:
            pass
    return _grown()


def _grown() -> _Word:
    word = _Word()
    word.add_hole(_Hole(_GROWN), quoted=False)
    return word


def _is_grown(word: _Word) -> bool:
    return len(word.text) == 1 and any(hole.kind == _GROWN for hole in word.expansions())


def _hole_values(hole: _Hole, line: _Line, *, quoted: bool = False) -> list[_Word]:
    """What the parameter ``hole`` can be: each value the line gives its name (itself when none
    does, ``quoted`` as it stands), and the word that stands in for it."""
    values = list(_name_values(hole.name, line)) if hole.name else [_Word()]
    if not values:
        itself = _Word()
        itself.add_hole(replace(hole, default=None), quoted=quoted)
        values = [itself]
    if hole.default is not None:
        values = _each_once([*values, *_filled(hole.default, line)])
    return values


def _name_values(name: str, line: _Line) -> list[_Word]:
    """What the line gives ``name``, worked out once; nothing while it is being worked out, as a
    name that names itself is."""
    if name in line.resolved:
        return line.resolved[name] or []
    known = list(line.names.get(name, ()))
    for array in line.arrays.get(name, ()):
        known += array
    if not known:
        return []
    line.resolved[name] = None
    try:
        values = _each_once(
            [_through(name, way) for value in known for way in _filled(value, line)]
        )
    except _Refused:
        del line.resolved[name]
        raise
    line.resolved[name] = values
    return values


def _each_once(values: Iterable[_Word]) -> list[_Word]:
    once = {
        (value.text, *((hole.kind, hole.name, hole.body) for hole in value.expansions())): value
        for value in values
    }
    return list(once.values())


def _through(name: str, word: _Word) -> _Word:
    """``word`` as the value of ``name``: what a command gave it, it has through that name."""
    if any(hole.kind == _SUB for hole in word.holes):
        word = word.part(0)
        word.holes = [replace(one, name=name) if one.kind == _SUB else one for one in word.holes]
    return word


def _split(word: _Word) -> list[_Word]:
    """The words an unquoted expansion's value is split into."""
    _Clock.still_reading()
    return [word.part(*found.span()) for found in re.finditer(r"\S+", word.text)]


def _printed_words(hole: _Hole) -> list[_Word] | None:
    """The words a substitution prints one of, where it only looks a program up among names
    it spells out (``command -v python3 || which python``, ``ls -d .venv/bin/python | head -1``);
    ``None`` for anything else."""
    script = _script_of(hole.body, hole.within)
    found: list[_Word] = []
    for pipeline in script.pipelines:
        for at, command in enumerate(pipeline):
            if not command.words:
                continue
            program, *args = command.words
            if at:
                if program.text not in ("head", "tail"):
                    return None
                continue
            if program.text not in ("command", "which", "type", "ls", "echo", "printf"):
                return None
            options = ("-n", "-e", "-E") if program.text in ("echo", "printf") else ("-",)
            found += [word for word in args if not word.text.startswith(options)]
    return found or None


def _command_words(
    word: _Word, line: _Line, seen: frozenset[str] = frozenset()
) -> list[list[_Word]]:
    """The words the command word ``word`` can be: itself, or each value its parameters have
    (``$PY``, ``$RUN`` for ``RUN="env X=1 python"``, ``"${cmd[@]}"``, a function's ``"$@"``),
    split as the shell splits it. Only the first is a program."""
    holes = word.expansions()
    if not any(hole.kind in (_PARAM, _SUB) for hole in holes):
        return [[word]]
    name = holes[0].name
    if len(word.text) == 1 and holes[0].default is None and name in line.arrays:
        if name in seen:
            return [[word]]
        ways: list[list[_Word]] = []
        for array in line.arrays[name]:
            _Clock.still_reading()
            heads: list[list[_Word]] = [[]]
            if array:
                heads = _command_words(_through(name, array[0]), line, seen | {name})
            ways += [[*head, *array[1:]] for head in heads]
        return ways
    return [_split(way) for way in _filled(word, line)]


def _program(word: str) -> str:
    """The program a command word runs, by its name: its path's last part, any case (macOS's
    file system finds ``PKILL``), a Windows shim's extension off."""
    name = word.rsplit("/", 1)[-1].lower()
    return name[:-4] if name.endswith(".exe") else name


def _file_of_its_own(folder: str) -> bool:
    """Whether ``folder``, a command word up to its last ``/``, is spelled out as no folder of
    programs (``./``, ``scripts``, ``"$dir/tests"``): what it holds is a file of the line's
    own, however its name is written."""
    last = folder.rstrip("/").rsplit("/", 1)[-1]
    return bool(folder) and last not in ("bin", "sbin", "") and not _HOLES.search(last)


def _may_name_one(hole: _Hole) -> bool:
    """Whether a program's name may come from ``hole``: the environment, or a variable a command
    filled (``prog=$(sed … entry)``), unless that command itself names a program that kills."""
    if hole.kind == _SUB and hole.name:
        return _NAMES_A_KILLER.search(hole.body) is None
    return hole.kind == _PARAM


def _splits_after_a_name(word: _Word) -> bool:
    """Whether the shell may split ``word`` at an expansion outside quotes, right after the name
    of a program the guard reads (``pkill${IFS}x``): the expansions before it count as nothing.
    One with more of a path after it is part of that path (``env$N/bin/python``), but for IFS."""
    for found in _HOLES.finditer(word.text):
        hole = word.hole_of(found.group())
        in_a_path = "/" in word.text[found.end() :] and hole is not None and hole.name != "IFS"
        if word.bare[found.start()] and not in_a_path:
            folder, _, name = word.text[: found.start()].rpartition("/")
            named = _HOLES.sub("", name).lower() in _GUARDED | _PID_PICKERS
            if named and not _file_of_its_own(folder):
                return True
    return False


def _programs(word: _Word) -> list[str] | None:
    """The programs the command word ``word`` can run, by name (several where braces expand it);
    ``None`` for one a variable names (``$PYTHON``) or a file of the line's own. Raises where what
    the shell would put in its name, which the guard cannot read, can make it one it guards."""
    if _splits_after_a_name(word):
        raise _unreadable("a program name")
    folder, _, last = word.text.rpartition("/")
    holes = word.expansions(last)
    if holes:  # `${x}pkill`: what is spelled out says which programs it can be
        glued = bool(_HOLES.sub("", last))
        if (glued or not all(map(_may_name_one, holes))) and not _file_of_its_own(folder):
            unread = _HOLES.sub("*", last).lower()
            if any(fnmatch.fnmatchcase(guarded, unread) for guarded in _GUARDED):
                raise _unreadable("a program name")
        return None
    text = word.text
    if word.bare[:1] == [True] and text.startswith("="):
        text = text[1:]  # zsh's `=name`: the path of the program named
    texts = _brace_words(text) if word.bare_any("{") else [text]
    globbed = word.bare_any("*?[(") and not _file_of_its_own(folder)
    names: list[str] = []
    for each in texts:
        name = re.sub(r"\(.*\)", "*", _program(each)) if globbed else _program(each)
        if globbed or len(texts) > 1:
            reached = sorted(guarded for guarded in _GUARDED if fnmatch.fnmatchcase(guarded, name))
            if reached:
                raise _unreadable(f"a program name that can be {reached[0]}")
        names.append(name)
    return names


# --- judging a command -----------------------------------------------------------------------


def _past_grammar(words: Sequence[_Word]) -> list[_Word]:
    """``words`` from the command they run: past what a shell reads as grammar in front of one
    (``do``, ``{``, ``function name``, ``time``, ``for x do``)."""
    at, n = 0, len(words)

    def bare(index: int, *texts: str) -> bool:
        return index < n and not words[index].quoted and words[index].text in texts

    while at < n:
        if bare(at, *_RESERVED) or (bare(at, "always") and at and bare(at - 1, "}")):
            at += 1
        elif bare(at, "function"):  # and its name, or zsh's several: `function f { …; }`
            near = range(at + 1, min(n, at + _GRAMMAR_WORDS))
            at = next((index for index in near if bare(index, "{")), at + 2)
        elif bare(at, "time") and not (at + 1 < n and words[at + 1].text.startswith("-")):
            at += 1
        elif (bare(at, "time") and bare(at + 1, "-p")) or (bare(at, "repeat") and at + 1 < n):
            at += 2
        elif bare(at, "coproc") and (bare(at + 1, "{") or bare(at + 2, "{")):
            at += 1 if bare(at + 1, "{") else 2
        elif bare(at, *_LOOPS) and bare(at + 2, "do"):
            at += 3
        else:
            break
    return list(words[at:])


def _judge(command: _Command, line: _Line, *, depth: int, upstream: Sequence[_Command]) -> None:
    """Read one simple command into ``line``. ``upstream``: the commands before it in its
    pipeline, whose output is its input."""
    for word in command.words:
        for hole in word.expansions():
            if hole.keeps and hole.default is not None:  # `: ${name:=word}`
                _gives_name(line, hole.name, [hole.default])
    for at, word in enumerate(command.words[:_GRAMMAR_WORDS]):
        if not word.quoted and word.text in _LOOPS and at + 1 < len(command.words):
            after = [each.text for each in command.words[at + 2 : at + 3]]
            if line.gathering and after in ([], ["do"]):
                # `for x do`, `for x; do`: over the arguments it is given
                given = _parameter(_argument(line, "@"), many=True)
                _gives_name(line, command.words[at + 1].text, [given])
            break
    words = _past_grammar(command.words)
    opening = command.words[: len(command.words) - len(words) + 1]
    if not line.gathering and any(word.bare_is(loop) for word in opening for loop in _REPEATS):
        line.altered = True
    while words and _assigns(words[0], line):
        words = words[1:]
    if not words:
        return
    if not words[0].quoted and words[0].text in _NO_COMMAND:
        return
    if not words[0].quoted and words[0].text in _LOOPS:
        if len(words) > 2 and words[2].bare_is("in"):
            _gives_name(line, words[1].text, words[3:] or [_Word()])
        return
    if line.gathering:
        _notes_scripts(command, line, upstream)
    _runs(words, command.feeds, line, depth=depth, upstream=upstream)


def _argument(line: _Line, name: str, within: str | None = None) -> str:
    """The name ``line`` keeps the argument ``name`` by, in the function being judged."""
    return _Bodies(line.within if within is None else within).scoped(name)


def _called_with(line: _Line, within: str, args: Sequence[_Word]) -> None:
    """Give the function ``within`` its arguments, as one call of it does: each by its place and
    all together, from the first and from each it may have shifted to."""
    if not line.gathering:
        return
    given = list(args)
    if line.fed:  # and what `xargs` adds to them
        added = _Word()
        added.add_hole(_Hole(_UNREAD), quoted=False)
        given.append(added)
    line.resolved.clear()
    for away in range(min(line.shifts.get(within, 0), len(given), 9) + 1):
        rest = given[away:]
        for key in "@*":
            line.arrays.setdefault(_argument(line, key, within), []).append(rest)
            for more in range(1, min(len(rest), 9)):
                name = _argument(line, f"{key}+{more}", within)
                line.arrays.setdefault(name, []).append(rest[more:])
        for place, word in enumerate(rest[:9], start=1):
            _gives_name(line, _argument(line, str(place), within), [word])


def _assigns(word: _Word, line: _Line) -> bool:
    """Whether ``word`` is an assignment, whose value ``line`` then has."""
    found = _ASSIGNMENT.match(word.text) if word.bare[:1] == [True] else None
    if found is None:
        return False
    name, index, more = found.groups()
    if not line.gathering:
        line.handed.append((name, word.part(found.end())))
        line.altered |= word.elements is not None or index is not None
    line.altered |= name in _READ_AT_START
    if word.elements is not None:
        if line.gathering:
            arrays = line.arrays.setdefault(name, [])
            if more and arrays:
                arrays[-1] = [*arrays[-1], *word.elements]
            else:
                arrays.append(list(word.elements))
            line.resolved.clear()
    elif line.gathering:
        value = word.part(found.end())
        before = line.building.get(name, [])
        if more and index is None:
            value = _Word().joined(_parameter(name)).joined(value)
        if before and any(hole.name == name for hole in value.expansions()):
            # `NAME+=…`, `NAME="$NAME …"`: each value it may have had, and this after it
            longer = [_with_name(value, name, each) for each in before]
            line.building[name] = []
            _gives_name(line, name, longer)
        else:
            _gives_name(line, name, [value])
    return True


def _is_assignment(word: _Word) -> bool:
    return word.bare[:1] == [True] and _ASSIGNMENT.match(word.text) is not None


def _parameter(name: str, *, many: bool = False) -> _Word:
    word = _Word()
    word.add_hole(_Hole(_PARAM, name, many=many), quoted=False)
    return word


def _with_name(word: _Word, name: str, value: _Word) -> _Word:
    """``word`` with ``value`` for each ``$name`` in it."""
    made = _Word(quoted=word.quoted)
    for found in _PIECES.finditer(word.text):
        hole = word.hole_of(found.group())
        named = hole is not None and hole.name == name and hole.default is None
        piece = value if named else word.part(*found.span())
        made = _grows(made, piece, _LONGEST + len(word.text))
    return made


def _gives_name(line: _Line, name: str, values: Sequence[_Word]) -> None:
    if line.gathering:
        line.names.setdefault(name, []).extend(values)
        line.building.setdefault(name, []).extend(values)
        line.resolved.clear()


def _runs(
    words: Sequence[_Word],
    feeds: Sequence[_Feed],
    line: _Line,
    *,
    depth: int,
    upstream: Sequence[_Command],
) -> None:
    """Read the command ``words`` run into ``line``, as each command its first word can be."""
    if not words:
        return
    ways = _command_words(words[0], line, line.running)
    running = line.running  # `set -- env "$@"; "$@" make`: the list in itself is not read again
    line.running = running | {hole.name for hole in words[0].expansions()}
    try:
        for way in ways:
            _runs_one([*way, *words[1:]], feeds, line, depth=depth, upstream=upstream)
    finally:
        line.running = running
    left = [way[1:] for way in ways if _may_be_nothing(words[0], way)]
    for after in [way for way in left if way] + [[]] * (not all(left)):
        _runs([*after, *words[1:]], feeds, line, depth=depth, upstream=upstream)


def _may_be_nothing(word: _Word, way: Sequence[_Word]) -> bool:
    """Whether the shell may drop the first word of ``way``, which the command word ``word`` can
    be, and run the one after it: expansions and nothing else (``$x pkill``, ``"$@" pkill``)."""
    if not way or not way[0].text or _HOLES.sub("", way[0].text):
        return False
    quoted = word.quoted if len(way) == 1 else way[0].quoted
    return not quoted or any(hole.many for hole in way[0].expansions())


def _runs_one(
    words: Sequence[_Word],
    feeds: Sequence[_Feed],
    line: _Line,
    *,
    depth: int,
    upstream: Sequence[_Command],
) -> None:
    """Read one command into ``line``, through the wrapper in front of it when it has one."""
    if not words:
        return
    _Clock.still_reading()

    def rest(after: Sequence[_Word]) -> None:
        if line.fed and not after:  # `xargs env`: what its input says is the program
            raise _unreadable("a program its input names")
        while after and _assigns(after[0], line):  # `time A=1 make`, `sudo A=1 make`
            after = after[1:]
        _runs(after, feeds, line, depth=depth, upstream=upstream)

    if not words[0].quoted and words[0].text in _RESERVED:  # `coproc { …; }`, `time ! cmd`
        return rest(words[1:])
    args = list(words[1:])
    if "/" in words[0].text or words[0].expansions():  # not one found on the PATH
        _runs_written(words[0], args, line, depth=depth, by="program")
    names = _programs(words[0])
    if words[0].text in line.functions:
        _called_with(line, words[0].text, args)
    if not _REMAKES_A_SHELL.isdisjoint(names or ()):
        line.altered = True
    elif not line.gathering:
        first = [word for word in args[:1] if word.expansions() or word.text.startswith("-")]
        fills = _READS if not first else _READS | {"printf", "print"}  # `printf -v NAME …`
        line.altered |= names is None or not fills.isdisjoint(names)
    if names is None:
        if any(_SHELL_PARAM.search(hole.name) for hole in words[0].expansions()):
            for shell in ("bash", "zsh"):  # `$SHELL`, `$0`: each reads its options its own way
                _shell(shell, args, feeds, line, depth=depth, upstream=upstream)
        return None
    for name in names:
        if name in _PATTERN_KILLERS:
            raise _stops(name)
    name = names[0]
    if line.fed and name == "{}":
        raise _unreadable("a program its input names")
    if name == "kill":
        _kill(args, line)
    elif name == "fuser" and any(
        _has_letter(word.text, "k") or word.text == "--kill" for word in args
    ):
        raise _stops("fuser -k")
    elif name in _PID_PICKERS:
        own_children = line.of_a_file and name == "pgrep" and [a.text for a in args[:-1]] == ["-P"]
        if not own_children and not _asks_by_pid(name, args):
            line.picks.append(name)
    elif name in _SHELLS:
        _shell(name, args, feeds, line, depth=depth, upstream=upstream)
    elif name == "eval":
        _eval(_past_dashes(args), line, depth=depth)
    elif name in ("source", "."):
        args = _past_dashes(args)
        if any(_is_process(word) or _from_input(word.text) for word in args[:1]):
            raise _unreadable("a script sourced from a command's output")
        for file in args[:1]:
            _runs_written(file, (), line, depth=depth)
            line.altered |= any(written in line.scripts for written in _file_names(file, line))
    elif name in _DECLARES:
        _hands(args, line)
        for word in args:
            _assigns(word, line)
    elif name in _READS:
        values = _read_values(feeds, upstream)
        for word in args:
            if _NAME.fullmatch(word.text):
                _gives_name(line, word.text, values)
    elif name == "set":
        if args and (args[0].text == "--" or args[0].text[:1] not in ("-", "+")):
            _called_with(line, line.within, _past_dashes(args))
    elif name == "shift" and line.gathering:
        away = int(args[0].text) if args and args[0].text.isdigit() else 1
        line.shifts[line.within] = line.shifts.get(line.within, 0) + away
    elif name == "printf":
        if len(args) > 1 and args[0].text == "-v":
            _gives_name(line, args[1].text, args[2:])
    elif name == "trap":
        args = _past_dashes(args)
        if args and not args[0].text.startswith("-"):
            _script_word(args[0], line, depth=depth)
    elif name == "coproc":
        named = len(args) > 1 and args[1].bare_is("{")
        rest(args[1:] if named else args)
    elif name == "find":
        _find(args, line, depth=depth)
    elif name == "watch":
        _script_of_words(_after_options(args, _WATCH_VALUED, 0), line, depth=depth)
    elif name == "flock":
        handed = _option_value(args, ("-c", "--command"))
        if handed is not None:
            _script_word(handed, line, depth=depth)
        else:
            rest(_after_options(args, _FLOCK_VALUED, 1))
    elif name in ("su", "runuser", "script", "emulate") and _su(args, line, depth=depth):
        pass  # the command its -c was handed
    elif name == "env":
        split, after = _env(args)
        _hands(args[: len(args) - len(after)], line)
        if split is not None:
            _script_word(split, line, depth=depth)
        else:
            rest(after)
    elif name == "command" and any(word.text in ("-v", "-V") for word in args[:1]):
        pass  # it says what a name is, and runs nothing
    elif name in _FEEDERS:
        _feeds_a_command(name, args, feeds, line, depth=depth, upstream=upstream)
    elif name in _WRAPPERS:
        valued, positional = _WRAPPERS[name]
        rest(_after_options(args, valued, positional))
    elif name in _RLX:
        gated = _gated(args)
        if gated is not None:
            rest(gated)
        elif _turns_the_guard(args, line):
            raise _Refused(
                "rlx refused a change to the kill guard's switch: only the owner sets it, in a "
                f"terminal outside the agents' sessions. {SAFE_WAY}"
            )
    return None


def _turns_the_guard(args: Sequence[_Word], line: _Line) -> bool:
    """Whether rlx's ``args`` are ``config set`` or ``config unset`` of the guard's own switch
    (:data:`SWITCH`): no other command's words are filled in."""
    for verbs in (("config",), ("set", "unset")):
        args = _after_options(args, _GATE_VALUED, 0)
        if not args or args[0].text not in verbs:
            return False
        args = args[1:]
    key = _after_options(args, _GATE_VALUED, 0)[:1]
    return any(way.text == SWITCH for word in key for way in _filled(word, line))


def _gated(args: Sequence[_Word]) -> list[_Word] | None:
    """The command ``rlx fleet gate`` runs, from rlx's ``args``; ``None`` for any other of rlx's
    commands. Its options for all of them (``--json``) may stand before each word."""
    for word in _GATE:
        args = _after_options(args, _GATE_VALUED, 0)
        if not args or args[0].text != word:
            return None
        args = args[1:]
    return _after_options(args, _GATE_VALUED, 0)


def _past_dashes(args: Sequence[_Word]) -> list[_Word]:
    return list(args[1:] if args and args[0].text == "--" else args)


def _read_values(feeds: Sequence[_Feed], upstream: Sequence[_Command]) -> list[_Word]:
    """What ``read`` may fill a name with, and ``xargs`` hand on: each word of the input the line
    spells out (``<<< "$P"``, ``echo 1 |``), or one that is not read."""
    texts = [feed.as_word() for feed in feeds] or (_piped_text(upstream) if upstream else None)
    if not texts:
        unread = _Word()
        kind = "worked out" if _prints_its_own(upstream) else _UNREAD
        unread.add_hole(_Hole(kind), quoted=False)
        return [unread]
    return [one for text in texts for one in _split(text)]


def _is_process(word: _Word) -> bool:
    return any(hole.kind == _PROCESS for hole in word.expansions())


def _has_letter(text: str, letter: str) -> bool:
    """Whether the option word ``text`` is ``-<letter>``, or a cluster of short options with
    it (``-km``)."""
    return text.startswith("-") and not text.startswith("--") and letter in text[1:]


def _from_input(text: str) -> bool:
    return text in ("-", "/dev/stdin") or text.startswith("/dev/fd/")


def _option_value(args: Sequence[_Word], names: Sequence[str]) -> _Word | None:
    """The word after the first of the options ``names`` in ``args``."""
    for at, word in enumerate(args[:-1]):
        if word.text in names:
            return args[at + 1]
    return None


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
            return word.part(len("--split-string=")), []
        if text in ("-S", "--split-string"):
            return (args[at + 1] if at + 1 < len(args) else None), []
        if text.startswith("--"):
            at += 2 if text in ("--unset", "--chdir") else 1
            continue
        if text.startswith("-") and len(text) > 1:
            step = 1
            for index in range(1, len(text)):
                if text[index] == "S":
                    if index + 1 < len(text):
                        return word.part(index + 1), []
                    return (args[at + 1] if at + 1 < len(args) else None), []
                if text[index] in "uCP":
                    step = 1 if index + 1 < len(text) else 2
                    break
            at += step
            continue
        break
    rest = list(args[at:])
    while rest and "=" in rest[0].text:  # any such word is one to env: `"$NAME"=1` too
        rest = rest[1:]
    return None, rest


def _script_word(word: _Word, line: _Line, *, depth: int, within: str | None = None) -> None:
    """Read the script ``word`` hands a shell (``-c``, a trap's action, ``env -S``), once for each
    value the line gives what it expands: a shell reads ``"$CMD"`` as the script it holds. Any
    other expansion is left where it stands: refused only where one names a program or a kill.
    With too many values to read together, its names stay, and each value that is more than a
    word is read by itself."""
    try:
        ways = _filled(word, line)
    except _TooMany:
        named = [hole for hole in word.expansions() if hole.kind == _PARAM]
        values = [value for hole in named for value in _hole_values(hole, line)]
        more = re.compile(r"\S\s+\S|[;&|]")
        ways = [word, *(way for way in values if _is_grown(way) or more.search(way.text))]
    for way in ways:
        _verdict(way.source(), line, depth=depth + 1, within=within)


def _script_of_words(words: Sequence[_Word], line: _Line, *, depth: int) -> None:
    """Read ``words`` as the one script a command joins them into (``watch``)."""
    joined = _Word()
    for word in words:
        joined = joined.joined(word).joined(_Word(" ", bare=[True]))
    _script_word(joined, line, depth=depth)


def _eval(args: Sequence[_Word], line: _Line, *, depth: int) -> None:
    """Read what ``eval`` runs, each parameter in the value the line gives it: refused when an
    expansion it cannot read would be part of it, but for a tool's documented setup
    (:func:`_sets_a_tool_up`)."""
    if not line.gathering and _sets_a_tool_up(args, line):
        return
    ways = [_Word()]
    for word in args:
        ways = [way.joined(one) for way in ways for one in _filled(word, line)]
        ways = [way.joined(_Word(" ", bare=[True])) for way in ways[: _VALUES + 1]]
    for way in ways:
        if way.expansions() or len(ways) > _VALUES:
            raise _unreadable("eval of what an expansion gives")
        _verdict(way.text, line, depth=depth + 1)


def _hands(words: Sequence[_Word], line: _Line) -> None:
    """Note what ``export`` and its like, or ``env``, is given: each word a ``NAME=value`` whose
    name is spelled out, or :attr:`_Line.altered`."""
    for word in words:
        found = _ASSIGNMENT.match(word.text)
        if found is None or not all(word.bare[: found.end()]) or word.elements is not None:
            line.altered = True
        else:
            line.altered |= found.group(2) is not None or found.group(1) in _READ_AT_START
            line.handed.append(("", word.part(found.end())))


def _sets_a_tool_up(args: Sequence[_Word], line: _Line) -> bool:
    """Whether what ``eval`` is given is one substitution and nothing else, in it one command and
    nothing else, and that command a tool's setup as its documentation writes it: its name, alone
    or in a folder it is documented to be in, and its own words for it (:data:`_SETUP`), none of
    them quoted or put in by an expansion. Only on a line that leaves its shell as it is and
    gives plain values (:attr:`_Line.altered`, :attr:`_Line.handed`), and that writes neither a
    file of the tool's name nor one that names a program that kills."""
    hole = args[0].hole_of(args[0].text) if len(args) == 1 and len(args[0].text) == 1 else None
    if hole is None or hole.kind != _SUB or hole.name or line.fed or line.altered:
        return False
    program, _, words = re.sub(r"[ \t]+", " ", hole.body.strip(" \t")).partition(" ")
    folder, _, tool = program.rpartition("/")
    documented = _SETUP.get(tool)
    if documented is None or documented.fullmatch(words) is None:
        return False
    home = os.path.expanduser("~")  # an agent writes its own out in full
    folder = "~" + folder.removeprefix(home) if folder.startswith(f"{home}/") else folder
    folders = _SETUP_FOLDERS | _FOLDERS_OF.get(tool, frozenset()) | {f"~/.{tool}/bin"}
    written = [word.text for said in line.scripts.values() for word in said]
    return (
        (program == tool or folder in folders)
        and tool not in line.scripts
        and not any(map(_NAMES_A_KILLER.search, written))
        and _gives_plain_values(line)
    )


def _gives_plain_values(line: _Line) -> bool:
    """Whether each of :attr:`_Line.handed` is written out: plain words and folders
    (:data:`_PLAIN_VALUE`), the person's home, ``PATH``, and names given such a value before."""
    known = {"HOME", "PATH"}
    for name, value in sorted(line.handed, key=lambda given: not given[0]):
        if not _PLAIN_VALUE.fullmatch(_HOLES.sub("", value.text)):
            return False
        for hole in value.expansions():
            if hole.kind != _PARAM or hole.name not in known or hole.default is not None:
                return False
        known.add(name)
    return True


def _feeds_a_command(
    name: str,
    args: Sequence[_Word],
    feeds: Sequence[_Feed],
    line: _Line,
    *,
    depth: int,
    upstream: Sequence[_Command],
) -> None:
    """Read the command ``xargs`` (``parallel``) runs over its input: with each word of an input
    the line spells out; else a ``kill`` in it aims at what the input says. A shell in it reads
    no script from there."""
    words = _after_options(args, _FEEDERS[name], 0)
    if name == "xargs" and not words:  # it only prints what it reads
        return None
    place = _replaced_by_input(name, args[: len(args) - len(words)])
    listed: list[_Word] = []
    if name == "parallel":
        at = next((at for at, word in enumerate(words) if word.text[:3] == ":::"), len(words))
        words, listed = words[:at], words[at + 1 :]
        if not words and not listed and upstream:  # each line of its input is a command
            return _runs_input(upstream, line, depth=depth)
    given = listed or _read_values(feeds, upstream)
    if not listed and not feeds and upstream and _kept_in_a_file([upstream], line):
        kept = _Word()
        kept.add_hole(_Hole(_FILED), quoted=False)
        given = [kept]
    if given and not any(hole.kind == _UNREAD for word in given for hole in word.expansions()):
        if place is None:
            _runs([*words, *given], (), line, depth=depth, upstream=())
            return None
        for each in given[:_VALUES]:
            put = [_with_input(word, place, each) for word in words] if words else [each]
            if name == "parallel" and len(put) == 1:
                _script_word(put[0], line, depth=depth)
            else:
                _runs(put, (), line, depth=depth, upstream=())
                if name == "parallel":  # with no place for it, it goes last
                    _runs([*put, each], (), line, depth=depth, upstream=())
        return None
    line.fed += 1
    try:
        if name == "parallel" and len(words) == 1:
            _script_word(words[0], line, depth=depth)
        elif words:
            _runs(words, (), line, depth=depth, upstream=())
    finally:
        line.fed -= 1
    return None


def _replaced_by_input(name: str, options: Sequence[_Word]) -> str | None:
    """The text each word of the input is put in place of (``xargs -I{}``), if any is."""
    for at, word in enumerate(options):
        for option in ("-I", "-J"):
            if word.text == option and at + 1 < len(options):
                return options[at + 1].text
            if word.text.startswith(option) and len(word.text) > 2:
                return word.text[2:]
        if word.text.startswith(("-i", "--replace")):
            return word.text.removeprefix("-i").removeprefix("--replace").lstrip("=") or "{}"
    return "{}" if name == "parallel" else None


def _with_input(word: _Word, place: str, given: _Word) -> _Word:
    """``word`` with ``given`` in every ``place``."""
    made, rest = _Word(quoted=word.quoted), word
    while place and place in rest.text:
        at = rest.text.index(place)
        made = made.joined(rest.part(0, at)).joined(given)
        rest = rest.part(at + len(place))
    return made.joined(rest)


def _shell_options(
    name: str, args: Sequence[_Word]
) -> tuple[_Word | None, bool, bool, list[_Word]]:
    """The shell ``name``'s arguments read: the script it runs with ``-c`` (``--command``),
    whether it reads its script from its input (``-s``), whether it runs none of it (``-n``),
    and its operands. Each ``o`` (``O``) of a cluster takes a word of its own wherever it stands
    (``-euo pipefail``, ``-oeu pipefail``), but for the shells of :data:`_NAME_ATTACHED`."""
    commanded = from_input = checks = False
    at = 0
    while at < len(args):
        text = args[at].text
        if text == "--":
            at += 1
            break
        if text in ("--rcfile", "--init-file") or (
            name == "fish" and text in ("-C", "--init-command")
        ):
            at += 2
            continue
        if text == "--command":
            commanded = True
            at += 1
            break
        if text.startswith("--command="):
            return args[at].part(len("--command=")), False, False, []
        if text.startswith("--"):
            at += 1
            continue
        if text[:1] not in ("-", "+"):
            break
        at += 1
        for index, letter in enumerate(text[1:], start=1):
            if letter in "oO":
                if name in _NAME_ATTACHED:
                    if letter == "O":  # no more than an option of its own here
                        continue
                    if index + 1 < len(text):
                        break
                    following = args[at].text[:1] if at < len(args) else ""
                    if name != "zsh" and following in ("-", "+"):  # ksh's with no name
                        continue
                at += 1
            commanded = commanded or letter == "c"
            if letter == "s" and (text[0] == "-" or name not in _NAME_ATTACHED):
                from_input = True
            if letter == "n":
                checks = text[0] == "-"
    if commanded:
        script = args[at] if at < len(args) else None
        return script, from_input, checks, list(args[at + 1 :])
    return None, from_input, checks, list(args[at:])


def _shell(
    name: str,
    args: Sequence[_Word],
    feeds: Sequence[_Feed],
    line: _Line,
    *,
    depth: int,
    upstream: Sequence[_Command],
) -> None:
    """Read what a shell runs: its ``-c`` script, its heredoc, or the script a pipeline prints
    into it. A script file is out of sight, as every program's code is, but for one this line
    writes (:func:`_runs_written`)."""
    before = _option_value(args, ("-C", "--init-command")) if name == "fish" else None
    if before is not None:  # run before anything
        _script_word(before, line, depth=depth)
    script, from_input, checks, operands = _shell_options(name, args)
    if script is not None:
        if operands or line.fed:  # `sh -c '"$0" …' name`, named by its input under `xargs`
            named = operands[0] if operands else _Word()
            if not operands:
                named.add_hole(_Hole(_UNREAD), quoted=False)
            _gives_name(line, _argument(line, "0", _SCRIPT_OF_A_SHELL), [named])
        if operands[1:] or line.fed:  # `sh -c '… "$1"' name argument`
            _called_with(line, _SCRIPT_OF_A_SHELL, operands[1:])
        _script_word(script, line, depth=depth, within=_SCRIPT_OF_A_SHELL)
        if not from_input:
            return  # and with -s too, dash then runs its input
    if checks:  # `bash -n`: it reads the script and runs none of it
        return
    if operands and not from_input:
        if _is_process(operands[0]) or _from_input(operands[0].text):
            raise _unreadable("a script a command prints into a shell")
        if name == "ksh" and re.search(r"\s", operands[0].text):  # no file: run as a command
            _script_word(operands[0], line, depth=depth)
        _runs_written(operands[0], operands[1:], line, depth=depth)
        return
    for feed in feeds:  # `bash <<EOF`, `sh -s <<< "…"`: the script is its input
        _script_word(feed.as_word(), line, depth=depth)
    if not feeds and upstream:
        _runs_input(upstream, line, depth=depth)


def _runs_input(upstream: Sequence[_Command], line: _Line, *, depth: int) -> None:
    """Read the script ``upstream`` prints into a shell: refused unless the line spells it out."""
    printed = _piped_text(upstream)
    if printed is None:
        raise _unreadable("a script a command prints into a shell")
    for script in printed:
        _script_word(script, line, depth=depth)


def _piped_text(upstream: Sequence[_Command]) -> list[_Word] | None:
    """What a pipeline's commands print, where its last one spells it out and reads nothing from
    the others (:func:`_printed_by`). ``None`` for anything else."""
    said = _printed_by(upstream[-1]) if upstream else None
    if said is None or (not upstream[-1].feeds and any(word.expansions() for word in said)):
        return None
    return said


def _printed_by(command: _Command) -> list[_Word] | None:
    """What ``command`` prints, where the line says: an ``echo`` or ``printf`` of words, or a
    ``cat`` of a heredoc."""
    words = _past_grammar(command.words)
    if not words:
        return None
    program, *args = words
    name = _program(program.text)
    if name == "cat" and not args and command.feeds:
        return [feed.as_word() for feed in command.feeds]
    if name not in ("echo", "printf"):
        return None
    said = [word for word in args if word.text not in ("-n", "-e", "-E")]
    if name == "echo":
        said = [functools.reduce(_spaced, said, _Word(quoted=True))]
    return [_lines_apart(word) for word in said]


def _spaced(word: _Word, other: _Word) -> _Word:
    return word.joined(_Word(" ", quoted=True, bare=[False])).joined(other)


def _lines_apart(word: _Word) -> _Word:
    """``word`` with each ``\\n`` it spells the end of a line, all of it quoted."""
    text = word.text.replace("\\n", "\n")
    return _Word(text, quoted=True, bare=[False] * len(text), holes=word.holes)


def _notes_scripts(command: _Command, line: _Line, upstream: Sequence[_Command]) -> None:
    """Keep what ``command`` writes to a file and the line spells out, should it run the file: a
    heredoc's text, or what an ``echo`` or ``printf`` says (``cat > run.sh <<EOF``, ``tee``)."""
    words, files = _past_grammar(command.words), list(command.writes)
    if words and words[0].text == "tee":
        files += [word for word in words[1:] if not word.text.startswith("-")]
        said = [feed.as_word() for feed in command.feeds]
        said = said or (_printed_by(upstream[-1]) if upstream else None) or []
    else:
        said = (_printed_by(command) if files else None) or []
    for file in files if said else ():
        for name in _file_names(file, line):
            line.scripts.setdefault(name, []).extend(said)


def _file_names(file: _Word, line: _Line) -> set[str]:
    """The names, without their folders, of the files ``file`` can be."""
    if file.source() in _NO_FILES:
        return set()
    try:
        ways = _filled(file, line)
    except _TooMany:
        ways = [file]
    return {way.source().rsplit("/", 1)[-1] for way in ways} - {""}


def _runs_written(
    file: _Word, args: Sequence[_Word], line: _Line, *, depth: int, by: str | None = None
) -> None:
    """Read the file a command runs, where this line writes it: an agent spells a script out and
    runs it in one go. ``by``: ``program`` for one run by its own name, whose first line says
    what reads it. It is read on its own, as the process it is: it knows the line's names and its
    arguments, and the line nothing of it. It is refused for what it is sure to stop, and not for
    what cannot be read in it. A file an earlier command wrote is out of sight."""
    for name in _file_names(file, line):
        if line.gathering:
            line.runs.setdefault(name, []).append(args)
            continue
        written = line.scripts.get(name)
        if not written or name in line.scripts_read:
            continue
        if by == "program" and not _is_shell_script(written[0]):
            continue
        line.scripts_read.add(name)
        own = _Line(line.pid_env, names=line.names, arrays=line.arrays, scripts=line.scripts)
        own.picking, own.scripts_read, own.of_a_file = line.picking, line.scripts_read, True
        text = "\n".join(each.source() for each in written)
        try:
            _read_through(text, own, depth=depth + 1, calls=line.runs.get(name, ()))
        except _Stopped as refused:
            raise _stops(f"{refused.what} in {name}, which this command writes and runs") from None
        except _Spent:
            raise
        except _Refused:  # not read to its end, as a file is out of sight
            continue


def _is_shell_script(text: _Word) -> bool:
    """Whether a shell runs the file that starts with ``text``: its ``#!`` line names one, or it
    has none."""
    found = re.match(r"#!\s*(\S+)(?:[ \t]+(?:-S[ \t]+)?(\S+))?", text.text)
    if found is None:
        return not text.text.startswith("#!")
    name = _program(found.group(1))
    name = _program(found.group(2) or "") if name == "env" else name
    return name in _SHELLS or _HOLES.search(name) is not None


def _su(args: Sequence[_Word], line: _Line, *, depth: int) -> bool:
    """Read the command ``su`` (``runuser``, Linux's ``script``) is handed with ``-c``; whether
    there is one."""
    at = 0
    while at < len(args):
        text = args[at].text
        if text.startswith(("--command=", "--session-command=")):
            _script_word(args[at].part(text.index("=") + 1), line, depth=depth)
            return True
        if text in ("--command", "--session-command") or _has_letter(text, "c"):
            if at + 1 < len(args):
                _script_word(args[at + 1], line, depth=depth)
            return True
        at += 2 if text in _SU_VALUED else 1
    return False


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


def _asks_by_pid(name: str, args: Sequence[_Word]) -> bool:
    """Whether a picker is asked about pids it is given, and so picks by no name: the check of
    a pid's command line that every refusal asks for."""
    texts = [word.text for word in args]
    if name == "ps":
        return _pids_asked(args) is not None
    if name == "lsof":  # `lsof -a -p <pid> -d cwd`; without -a, its other choices add to it
        chosen = any(_has_letter(text, "p") for text in texts)
        others = any(_has_letter(text, letter) for text in texts for letter in "ciu")
        return chosen and (not others or any(_has_letter(text, "a") for text in texts))
    return name == "top" and any(text in ("-p", "-pid") for text in texts)


def _pids_asked(args: Sequence[_Word]) -> list[_Word] | None:
    """The pids this ``ps`` is asked about, as written (``-p <pid>``, ``-fp <pid>``, ``ps
    <pid>``); ``None`` when it picks by anything else, or lists them all."""
    asked: list[_Word] = []
    at = 0
    while at < len(args):
        word = args[at]
        text = word.text
        at += 1
        if text.startswith("--"):
            option, _, value = text.partition("=")
            if option in ("--pid", "--quick-pid"):
                asked += [word.part(len(option) + 1)] if value else args[at : at + 1]
            elif option not in ("--format", "--sort", "--no-headers", "--no-heading", "--cols"):
                return None
            at += 0 if value or option in ("--no-headers", "--no-heading") else 1
            continue
        if not text.startswith("-"):
            if _PID_LIST.fullmatch(text):
                asked.append(word)
            elif set(text) & set("axt"):  # BSD's `aux`
                return None
            elif text[-1:] in ("o", "O", "k"):  # BSD's `o pid=`
                at += 1
            continue
        for index, letter in enumerate(text[1:], start=1):
            if letter in "pq":
                asked += [word.part(index + 1)] if index + 1 < len(text) else args[at : at + 1]
            elif letter in "AeaxdNCuUgGts":
                return None
            if letter in "pqoOk":
                at += 0 if index + 1 < len(text) else 1
                break
    return asked or None


# --- what a kill aims at -----------------------------------------------------------------------


def _kill(args: Sequence[_Word], line: _Line) -> None:
    """Read a ``kill``: refused for ``-1``, ``0``, a group not the agent's own, or what it cannot
    read; a target it does not spell out (from ``xargs``, a parameter) is noted in ``line``.
    Signal 0 asks whether a process is there and ends none: only its spelled-out targets are
    read, as the deny rules read them."""
    if line.gathering:
        return
    texts = [word.text for word in args]
    at = 0
    signal = ""
    if texts[:1] and texts[0] in ("-l", "-L", "--list", "--table"):
        return
    if texts[:1] and texts[0] in ("-s", "-n", "--signal"):
        at, signal = 2, "".join(texts[1:2])
    elif texts[:1] and texts[0].startswith("-") and texts[0] != "--":
        at, signal = 1, texts[0][1:]
    if at < len(texts) and texts[at] == "--":
        at += 1
    asks = signal == "0"
    if line.fed and not asks:
        line.loose = True
    for word in args[at:]:
        if not (asks and word.expansions()):
            for way in _filled(word, line):
                _kill_target(way, line)


_READ_AS = (_PARAM, _SUB, _UNREAD, _FILED)


def _own_job(hole: _Hole) -> bool:
    """Whether ``hole`` is this shell's own: its last background job, or itself."""
    return hole.kind == _PARAM and hole.name in ("!", "$")


def _kill_target(word: _Word, line: _Line) -> None:
    """Read one target of a ``kill``, each word its value is split into."""
    if not word.text.strip():
        return
    for target in _split(word):
        text = target.text
        holes = target.expansions()
        if text.startswith("%"):  # a job of this shell's
            continue
        if any(hole.kind not in _READ_AS for hole in holes) or target.bare_any("*?["):
            raise _unreadable("a kill of a target an expansion gives")
        if any(hole.kind == _SUB and _works_out(hole) for hole in holes):
            raise _unreadable("a kill of a target a command works out")
        if not holes:
            for each in _brace_words(text) if target.bare_any("{") else [text]:
                _kill_number(each.rstrip("-"), line)
            continue
        around = _HOLES.sub("", text)
        if len(holes) > 1 or around not in ("", "-"):
            raise _unreadable("a kill of a target put together from pieces")
        if _own_job(holes[0]):
            continue
        if around == "-":
            if holes[0].kind != _SUB:
                raise _unreadable("a kill of a process group an expansion names")
            _group_read(holes[0], line)  # `-$(ps -o pgid= -p <pid>)`
        elif holes[0].kind == _FILED or (
            holes[0].kind == _SUB
            and _kept_in_a_file(_script_of(holes[0].body, holes[0].within).pipelines, line)
        ):
            continue
        elif holes[0].kind != _PARAM or len(line.names.get(holes[0].name, ())) < 2:
            _aims_loosely(target, line)  # but for `P="$P $!"`, whose other values are read too


def _aims_loosely(target: _Word, line: _Line) -> None:
    """Note a kill of a ``target`` the line does not spell out. In a file it writes, only one that
    goes back to a picker (:func:`_behind`), or may: the pid it was handed, or asked another
    program for, is no search."""
    if line.of_a_file:
        behind = list(_behind([target], line))
        if any(hole.body in line.picking for hole in behind):
            raise _stops("a kill of processes a search chose")
        if not any(hole.kind in (_UNREAD, _GROWN) for hole in behind):
            return
    line.loose = True


def _notes_writes(pipeline: Sequence[_Command], line: _Line, *, picked: bool) -> None:
    """Note whether ``pipeline`` writes picked pids to a file: it runs a picker, or what it prints
    goes back to one (:func:`_behind`). Where a picker has run by now and its output cannot be
    told (a block's, a function's, what a ``read`` was given, a file's that may hold them), the
    files it writes are the only ones that may."""
    files = {file.source() for command in pipeline for file in command.writes}
    for command in pipeline:
        words = _past_grammar(command.words)
        files |= {word.source() for word in words[1:] if words[0].text == "tee"}
    files -= _NO_FILES
    if not files or not line.picks or line.spilled:
        return
    unsure = False
    for command in pipeline:
        words = _past_grammar(command.words)
        unsure = unsure or not words or command.words[0].text in line.functions
        read = [*command.reads, *(word.source() for word in words[1:])]
        unsure = unsure or not line.written.isdisjoint(read)
        try:
            words = [*words, *(feed.as_word() for feed in command.feeds)]
        except _TooMany:  # a heredoc of more expansions than a word is read with
            unsure = True
        for hole in _behind(words, line):
            picked = picked or hole.body in line.picking
            unsure = unsure or hole.kind in (_UNREAD, _GROWN)
    if picked:
        line.spilled = True
    elif unsure:
        line.written |= files


def _behind(words: Sequence[_Word], line: _Line) -> Iterator[_Hole]:
    """Every expansion what ``words`` expand to goes back to: their own, those of the values the
    line gives each name, and those a substitution prints; each name and substitution once."""
    seen: set[str] = set()
    left = list(words)
    while left:
        _Clock.still_reading()
        for hole in left.pop().expansions():
            yield hole
            if hole.default is not None:
                left.append(hole.default)
            key = hole.body or hole.name
            if key in seen:
                continue
            seen.add(key)
            if hole.body:
                script = _script_of(hole.body, hole.within)
                left += [word for pipe in script.pipelines for each in pipe for word in each.words]
            else:
                left += line.names.get(hole.name, ())
                left += [word for array in line.arrays.get(hole.name, ()) for word in array]


def _kept_in_a_file(pipelines: Sequence[Sequence[_Command]], line: _Line) -> bool:
    """Whether what ``pipelines`` print is what a file holds (``cat run.pid | head -1``, ``<
    run.pid``), or this shell's jobs (``jobs -p``): a pid kept, not picked. No file is trusted once
    the line has written a picker's pids to one, nor one that may hold some
    (:func:`_notes_writes`)."""
    read = [pipeline for pipeline in pipelines if any(c.words or c.reads for c in pipeline)]
    if len(read) != 1:
        return False
    for at, command in enumerate(read[0]):
        words = _past_grammar(command.words)
        name = _program(words[0].text) if words else ""
        operands = [word for word in words[1:] if not word.text.startswith("-")]
        if any(hole.kind != _PARAM for word in operands for hole in word.expansions()):
            return False
        if at == 0 and name == "jobs":
            continue
        files = [*command.reads, *(word.source() for word in operands)]
        if command.feeds or line.spilled or not line.written.isdisjoint(files):
            return False
        if at == 0 and not command.reads and len(operands) < _FILE_READERS.get(name, 99):
            return False
        if words and name not in _FILTERS:
            return False
    return True


def _works_out(hole: _Hole) -> bool:
    """Whether a substitution prints what it works out itself (``expr 0 - 1``, ``echo 0-1 |
    bc``) rather than a pid a file, a job or another program keeps."""
    return any(map(_prints_its_own, _script_of(hole.body, hole.within).pipelines))


def _prints_its_own(pipeline: Sequence[_Command]) -> bool:
    """Whether what ``pipeline`` prints is worked out in it (:func:`_works_out`)."""
    for at, command in enumerate(pipeline):
        words = _past_grammar(command.words)
        if not words:
            continue
        name = _program(words[0].text)
        spelled = not any(word.expansions() for word in words)
        if name in _CALCULATORS or (
            at == 0
            and (
                (name in ("echo", "printf") and spelled)
                or (name == "awk" and len(words) == 2 and words[1].text.startswith("BEGIN"))
                or any(feed.spelled_out() for feed in command.feeds)
            )
        ):
            return True
    return False


def _kill_number(text: str, line: _Line) -> None:
    """A kill's spelled-out target: refused for ``-1``, ``0`` and a group not the agent's own; a
    pid or a job (``%1``) passes. Anything else is one only an ``xargs`` gives a value."""
    if not _SIGNED.fullmatch(text):
        if line.fed and text.startswith("-"):  # `xargs -I{} kill -{}`
            raise _unreadable("a kill of a process group its input names")
        line.loose = True
        return
    value = int(text)
    if value == -1:
        raise _stops("kill -1 (every process you own)")
    if value == 0:
        raise _stops("kill 0 (your whole process group)")
    if value < 0 and not _owns_group(-value, line.pid_env):
        raise _Refused(
            f"rlx refused a kill of process group {-value}: it cannot tell whose that group is. "
            f"A kill of a PID you checked works. {SAFE_WAY}"
        )


def _group_read(hole: _Hole, line: _Line) -> None:
    """A kill of the group a substitution prints: read when it is a ``ps`` of one pid's group
    (``ps -o pgid= -p <pid>``, then at most a formatter such as ``tr -d ' '``); the group of a
    job this shell started (``$!``) is its own."""
    unread = _unreadable("a kill of a process group a command prints")
    script = _script_of(hole.body, hole.within)
    pipelines = [pipeline for pipeline in script.pipelines if any(c.words for c in pipeline)]
    if script.nested.found or len(pipelines) != 1:
        raise unread
    first, *rest = pipelines[0]
    if not first.words or _program(first.words[0].text) != "ps":
        raise unread
    asked = _pids_asked(first.words[1:])
    if (
        asked is None
        or len(asked) != 1
        or not any("pgid" in word.text for word in first.words)
        or any(not c.words or _program(c.words[0].text) not in _FORMATTERS for c in rest)
    ):
        raise unread
    for pid in _filled(asked[0], line):
        holes = pid.expansions()
        if len(holes) == 1 and len(pid.text.strip()) == 1 and _own_job(holes[0]):
            continue
        if not pid.text.strip().isdigit():
            raise unread
        group = _group_of(int(pid.text))
        if group is not None:
            _kill_number(str(-group), line)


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
            timeout=3,  # within the hook's own limit, and then said in its own words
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
    to let it run."""
    why = _why_not(payload, pid_env)
    return None if why is None else _denied(why)


def _why_not(payload: object, pid_env: str | None) -> str | None:
    """Why the tool call ``payload`` describes may not run, if so: any tool whose input carries a
    shell ``command`` (Bash, Monitor)."""
    tool_input = payload.get("tool_input") if isinstance(payload, dict) else None
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    return refusal(command, pid_env=pid_env) if isinstance(command, str) else None


def _denied(why: str) -> dict[str, object]:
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


def _watch(seconds: float, memory: int) -> None:
    """Refuse, and end the process, once it has taken ``seconds`` or ``memory``, whatever it is
    doing: a hook that answers too late lets the command run. A thread of its own does, between
    any two steps of Python's, on every system; no one step is long, as the reading's regular
    expressions are linear. Its words go to stderr, which Claude Code shows with an exit of 2; if
    the hook's own reply is under way by then, the exit refuses all the same."""
    ends, before = time.monotonic() + seconds, _memory_taken()

    def watch() -> None:
        why = "that took its kill guard too long to read"
        try:
            while time.monotonic() < ends:
                time.sleep(0.05)
                if _memory_taken() - before > memory:
                    why = "that took its kill guard too much memory to read"
                    break
            _says_why(f"rlx refused a command {why}. Say it in simpler pieces. {SAFE_WAY}")
        finally:
            os._exit(2)

    threading.Thread(target=watch, daemon=True).start()


def _memory_taken() -> int:
    """The memory this process holds, in bytes: on macOS the most it has held. 0 where the system
    does not say (Windows, where :data:`_JOINED` and the time are the bounds). Linux's own "most"
    is no use: a process starts with that of the one that started it."""
    if sys.platform == "linux":
        try:
            with open("/proc/self/statm", encoding="ascii") as held:
                return int(held.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
        except (OSError, ValueError, IndexError):
            return 0
    if sys.platform == "darwin":
        import resource

        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return 0


def _says_why(why: str) -> None:
    """Write ``why`` to stderr, past any buffer: what Claude Code shows of a hook that exits 2."""
    with contextlib.suppress(OSError):
        os.write(2, f"{why}\n".encode(errors="replace"))


def main(
    argv: Sequence[str] | None = None, *, stdin: str | None = None, watched: bool = False
) -> int:
    """Read one hook payload and print the refusal if there is one; exit 0. A fault refuses too:
    a hook that fails in any other way lets the command run. Exit 2, which refuses as well, when
    the refusal itself cannot be printed. ``watched``: this is the hook's own process, which
    :func:`_watch` ends in time."""
    try:
        if watched:
            _watch(WATCH_SECONDS, _MEMORY)
        raw = sys.stdin.read() if stdin is None else stdin
        why = _why_not(json.loads(raw) if raw.strip() else None, _pid_env(argv or []))
    except Exception as fault:
        why = _faulted(fault)
    if why is None:
        return 0
    try:
        sys.stdout.write(json.dumps(_denied(why)) + "\n")
        sys.stdout.flush()
    except Exception:
        _says_why(why)
        return 2
    return 0


if __name__ == "__main__":  # pragma: no cover - run as a process of its own by the tests
    code = main(sys.argv[1:], watched=True)
    if code:  # at once: Python's own flush at its end fails on the same pipe, and exits 120
        os._exit(code)
    raise SystemExit(code)
