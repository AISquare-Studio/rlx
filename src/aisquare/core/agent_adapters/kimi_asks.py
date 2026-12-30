"""A native Kimi Code agent asks a person before it rewrites or deletes what a remote holds.

What it asks first: a force push (``--force``, ``-f``, ``--force-with-lease``, a ``+``
refspec, ``--mirror``, ``gh repo sync --force``, ``gh api -X PATCH …/git/refs/… -F
force=true``, GraphQL's ``updateRef`` with ``force``), a remote branch or tag deleted
(``--delete``, ``-d``, a ``:`` refspec, ``--prune``, ``gh release delete --cleanup-tag``, ``gh
pr close --delete-branch``, ``gh api -X DELETE …/git/refs/…``, GraphQL's ``deleteRef``) and a
pull request merged (``gh pr merge``, ``gh api -X PUT …/pulls/<n>/merge``, GraphQL's
``mergePullRequest`` and ``enablePullRequestAutoMerge``); and, as destructive, a repository
deleted (``gh repo delete``, ``gh api -X DELETE repos/<o>/<r>``, GraphQL's
``deleteRepository``) and branches merged through the API (a POST to ``…/merges`` or
``…/merge-upstream``, GraphQL's ``mergeBranch``).
``git push``'s long options count by git's own rule, any prefix (``--del``, ``--mirr``),
``git-push`` is ``git push``, and the API's forms count through ``curl``, ``wget``, ``http``
and ``xh`` to GitHub's API (:func:`_http`) as through ``gh api``. Each is one a person cannot
take back from the agent's side, which rlx's Claude Code agents meet Claude Code's own
auto-mode check on.

Kimi Code (read on its source, ``agent-core-v2``) offers two seams, and neither does it alone:

- its ``PreToolUse`` hook runs before its permission checks and may deny a call or replace
  its input (``hookSpecificOutput.updatedInput``), never ask;
- its ``[[permission.rules]]`` may ask, but match a ``Bash`` call by one picomatch glob over
  the whole command (a ``*`` stops at a ``/``), with no shell parsing; and under Never Ask
  (``--auto``) every ask is approved by Kimi Code itself, only a deny holds.

So rlx installs both, for every Kimi Code permission mode it offers. Its ``PreToolUse`` hook
on ``Bash`` (:func:`main`, run as ``python -P -m aisquare hook kimi-asks``) joins its
backslash-continued lines and drops its comments as a shell would (:func:`_joined`), splits
it into shell words (``shlex``) and reads each simple command in it: after ``&&``, ``||``, ``;``,
``|`` and new lines, after ``if``/``then``/``else``/``while``/``until``/``do`` and in ``{ }``
and ``( )`` groups, in ``sh -c``/``bash -c`` (whatever options stand before or after the
``-c``, each shell's clustered options read as that shell reads them: :func:`_shell_readings`)
and other shells' (:data:`_SHELLS`), ``eval``, ``trap``,
``$(…)``, ``<(…)`` and backticks (inside
double quotes too, matched as the shell matches them), behind ``NAME=value`` prefixes and
``env``/``command``/``sudo``/``setsid``-like wrappers, in the string ``env -S`` splits, in
``find -exec``, ``flock``, ``script -c``, ``su -c``, ``npx -c``, ``parallel``, ``watch`` and
``nix-shell --run``, in what git runs (``submodule foreach``, ``rebase -x``, ``bisect run``:
:func:`_git_runs`) and what its settings run (``GIT_SSH_COMMAND``, ``GIT_EDITOR``, a
pager, in the environment or ``git clone -c``), in the remote command of ``ssh`` and the
commands its settings run (``ProxyCommand``; scp's and sftp's too, rsync's ``-e``), in what
tmux types into a pane or runs, behind a launcher it does
not model (``uv run git push -f``: :func:`_launched`), in PowerShell's ``-Command`` and cmd's
``/c``, ``git -C <dir>``/``-c k=v``, short flags combined (``-uf``, ``-sX DELETE``), ``$'…'``
quoting and brace lists (``{a,b}``) as the shell expands them, and ``$((…))`` as arithmetic. A
program's name counts in any case and by any path (``/usr/bin/GIT``: :func:`_program`), as
macOS and Windows find it, and a URL's host and path in any case. A here-document's body is
taken out of its command's words, as a shell takes it, and read as a script of its own
(:func:`_joined`). It is no shell, and no sandbox: it reads the command Kimi Code hands it,
and a push hidden from that text (in a script file the command runs, an alias set in a file)
is not seen. It FAILS CLOSED where it cannot know:

- a ``git push`` word it cannot know (a ``$VAR``, a ``$(…)``); code only the shell has
  (``$CMD``, ``eval $CMD``, ``bash -c "$CMD"``, ``source <(…)``) where the text names a push or
  a ``gh`` merge; an alias or remote push spec set by ``git -c``, ``GIT_CONFIG_*``, ``git
  config`` or ``git remote add --mirror``, a ``gh`` alias that would push or merge and ``gh
  alias import``; a brace list in a push's, a setting's or ``gh``'s words (expanded too);
  another language's code (``python3 -c``, ``perl -e``, ``node -e``, ``osascript -e``, a
  here-document fed to one), a command line given to a program that runs it in a language
  of its own (:data:`_CODE_OPTIONS`, sqlite3's dot-commands: :data:`_SQLITE_RUNS`) or to a
  shell of another language (:data:`_OTHER_LANGUAGE_SHELLS`), and a ``git -c`` setting,
  each that names a push, a ``gh`` merge or a write to GitHub's API;
  ``xargs`` feeding ``git``/``gh`` or a shell; a shell or another language's interpreter
  reading its script from a pipe (into a group too: ``| ( sh )``), a process substitution or
  stdin by a file's name (``/dev/stdin``), behind a launcher or ``ssh`` too, where the text
  names a push (for a pipe, the text of the commands before it); a script run from a path in
  a variable, or from a file the same command writes (by a shell, ``source``, its own path or
  an interpreter), where the text of the commands that may write it names a push, a ``gh``
  merge or delete, or a write to GitHub's API (git's and gh's own commands, wrapped or not,
  are read as commands, so a plain push beside it runs); a ``git config`` value or a ``git
  clone -c`` setting that names one; a GraphQL query from a file, stdin, a variable or a
  command's output (curl's ``-d``/``-F``,
  httpie's fields), or a body with escapes that is no JSON (a JSON body is read
  decoded, as GitHub reads it); a ``curl`` config file; an API request whose method only the
  shell knows (an API path is read as GitHub routes it: its percent-escapes decoded, its
  dot segments taken out as curl takes them, ``repositories/<id>`` a repository's);
  text it cannot split that names ``git``, ``gh`` or an HTTP client; a script nested past
  :data:`_DEPTH` deep, whatever it holds; a command nested past Python's stack: each is
  :data:`UNREAD`, asked about;
- a write (``DELETE``, ``PATCH``, ``PUT``, ``POST``) through ``curl``, ``wget`` or ``http`` to
  a URL in a variable, or through ``curl`` to a URL it expands itself (a ``{…}`` set, a
  ``[…]`` range, without ``-g``): :data:`UNREAD_URL`;
- a command longer than :data:`MAX_COMMAND` (read by no regular expression: Kimi Code lets a
  hook that times out through), or one whose reading costs more than :data:`_WORK` or takes
  longer than :data:`READ_SECONDS`: :data:`TOO_LONG`. Each regular expression it reads a
  command with runs in a time linear in the text's length, so neither the budget nor the clock
  waits on one; and the hook itself refuses, :data:`TOO_LONG`, at :data:`WATCHDOG_SECONDS`
  whatever its reading is doing (:func:`main`), well before Kimi Code's :data:`TIMEOUT`;
- shell syntax it does not model (``if``/``for``/``while``/``case``, functions, groups,
  here-docs and their bodies) around a risky word anywhere (:func:`_risky`: ``push`` then a
  force, delete, mirror or prune flag, a ``+``/``:``/``$`` refspec; ``gh pr merge``, ``gh pr``
  with ``--delete-branch``; ``mergePullRequest``, ``deleteRef``, ``updateRef``; ``git/refs``
  with ``DELETE`` or ``PATCH``): :data:`UNREAD` too, when nothing else was found. Asking
  about a harmless command costs a person one answer; letting a destructive one through
  costs what cannot be taken back.

Where it finds one of the above:

- in Always Ask or Ask When Needed (``--yolo``), it puts :data:`MARK` before the command, a
  shell no-op joined by ``&&`` (the command runs as it was), and :data:`ASK_RULE`, which rlx
  writes in the home's ``config.toml`` beside its hooks (``kimi_config.KimiHooksFile``),
  matches exactly that: Kimi Code asks the person, in its own approval, with the command;
- in Never Ask, where nobody answers, it refuses the call and says why, and what to do
  instead where the cause is the command's (:func:`_refuse`);
- where it cannot be sure of the session's mode (no such session; a folder or wire journal
  it cannot open, a ``permission.set_mode`` line cut short, a mode it does not know:
  :data:`UNREADABLE`, never taken as Always Ask) or of the home's rule, it refuses too, and
  says which: an ask nobody would see is no ask;
- where the shell Kimi Code runs it in may be no POSIX shell, it refuses (:func:`shell_unknown`):
  the mark is a no-op only in one;
- where the hook itself fails, or cannot read the call Kimi Code sent it, it refuses
  (:func:`_unmade`): a hook that says nothing lets the call run.

The mark is a no-op in every shell Kimi Code 2.9.0's Bash tool runs a command in, read on its
source: ``<shell> -c "cd '<cwd>' && <command>"``, the command passed whole (no file, no new
line rewritten; on Windows only ``>NUL`` becomes ``>/dev/null``), in ``/bin/bash``,
``/usr/bin/bash`` or ``/usr/local/bin/bash``, else ``/bin/sh``, and on Windows in Git Bash
(``bash.exe`` beside the ``git.exe`` on its ``PATH``), or ``KIMI_SHELL_PATH``'s program,
which it runs as bash unchecked. The mark's own line is ``: <words> &&`` and a new line,
written here (the hook's reply is JSON, its new line an escape, so no CR reaches it).

A READ-ONLY agent (a reviewer's ``read_only`` permission) is kept from writing files here
too. Kimi Code's own read-only state is its Plan mode, which ends every plan at a person's
approval ("Ready to build with this plan?", in every permission mode, Never Ask included): a
reviewer nobody watches stopped there. So rlx starts no agent in Plan mode. It sets
:data:`READ_ONLY_ENV` in the agent's environment, which Kimi Code hands to this hook, and the
hook, matched on ``Write`` and ``Edit`` beside ``Bash`` (:data:`MATCHER`), refuses those two
tools there (:data:`WRITE_TOOLS`, the two Plan mode refuses) and lets them through anywhere
else. Its shell runs as its mode has it, as in Plan mode: a command can still change a file.

The session's mode is what its agents' wire journals record (Kimi Code journals each mode it
commits, ``permission.set_mode``: its flags', its config's, a ``/auto`` mid-session); a
session with none runs Always Ask (``permissionModeKey``'s default). Never Ask, once recorded
in any of its journals, holds for the rest of the session (:func:`session_modes`): a later
switch back to asking, or another journal that says otherwise, is one rlx cannot be sure Kimi
Code made; and two journals that record another mode each for one agent are unreadable.

LEAN ON PURPOSE, as ``aisquare.statusline`` is: it runs before every ``Bash`` call of every
native Kimi agent, so it imports the standard library only, and ``core.program`` (as light)
where a refusal names a command; no ``typer``, ``rich``, ``pydantic``, ``sqlite3``, pinned by
``tests/test_kimi_asks.py``. ``aisquare.__main__`` loads it from its file, so neither the CLI
nor this package's ``__init__`` (every adapter, ``pydantic``) is imported first. A full
``aisquare`` start costs seconds on a loaded machine, and a hook that times out is let
through by Kimi Code (it fails open).
"""

from __future__ import annotations

import functools
import io
import itertools
import json
import ntpath
import os
import posixpath
import re
import shlex
import sys
import threading
import time
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

#: The ``aisquare hook`` subcommand Kimi Code's ``PreToolUse`` runs.
HOOK = "kimi-asks"
#: Kimi Code's ``PreToolUse`` matcher (a regular expression over the tool's name): its shell,
#: and its tools that write a file (:data:`WRITE_TOOLS`).
MATCHER = "^(Bash|Write|Edit)$"
#: Its tools that write a file: the two its own Plan mode refuses (2.10.0, read on its source,
#: ``planService``'s ``guardToolExecution``). Its shell is not one of them, there or here.
WRITE_TOOLS = frozenset({"Write", "Edit"})
#: Set in the environment of a native Kimi Code agent rlx started read-only (a reviewer's
#: ``read_only`` permission, ``KimiAdapter.permission_args``). Kimi Code hands its environment
#: to every hook it runs, so this one reads it, and refuses :data:`WRITE_TOOLS` where it is
#: set: in every permission mode, Never Ask included, where its Plan mode would wait for a
#: person to approve a plan (``ExitPlanMode`` is reviewed "in every permission mode").
READ_ONLY_ENV = "AISQUARE_KIMI_READ_ONLY"
#: Seconds Kimi Code gives the hook (1 to 600) before it lets the call through unasked.
TIMEOUT = 60

#: What a command rlx asks about starts with: ``:``, the shell's no-op, with its words.
MARK = ": rlx asks a person first"
#: Kimi Code's ask rule for :data:`MARK` and anything after it. ``*([\\s\\S])`` is the glob
#: that spans ``/`` and new lines in picomatch 4 (a plain ``*`` or ``**`` stops at ``/``).
ASK_PATTERN = "Bash(" + MARK + r"*([\s\S]))"
ASK_RULE: Mapping[str, str] = {
    "decision": "ask",
    "pattern": ASK_PATTERN,
    "reason": "rlx: a person says yes before a force push, a remote delete or a merge",
}

FORCE = "a force push"
DELETE = "a remote branch or tag delete"
MERGE = "a pull request merge"
REPO_DELETE = "a repository delete"
BRANCH_MERGE = "a branch merge on the remote"
UNREAD = "a git push or gh command rlx could not read"
#: A write through an HTTP client to a URL only the shell knows (``"$API/…"``): GitHub's API,
#: for all rlx can tell. Written out, the URL is read.
UNREAD_URL = "a request to a URL rlx could not read"
#: A command longer than :data:`MAX_COMMAND`, or one whose reading would cost more than
#: :data:`_WORK` or take longer than :data:`READ_SECONDS`.
TOO_LONG = "a command too long for rlx to read in time"
_ORDER = (FORCE, DELETE, MERGE, REPO_DELETE, BRANCH_MERGE, UNREAD, UNREAD_URL, TOO_LONG)

_SHELLS = frozenset(
    {
        *("sh", "bash", "zsh", "dash", "ksh", "ash", "fish", "mksh", "oksh", "yash", "posh"),
        *("csh", "tcsh", "nu", "xonsh", "elvish"),
    }
)
#: Shells whose language is not the POSIX shell's (C shell's, Nushell's, Python's for xonsh,
#: Elvish's): their script is read as one too, and where that finds nothing but its text names
#: a push, a ``gh`` merge or a write to GitHub's API (:func:`_rough`), it is asked about.
_OTHER_LANGUAGE_SHELLS = frozenset({"csh", "tcsh", "nu", "xonsh", "elvish"})
#: Shells whose ``o`` or ``O`` among a word's flags each take the next word, wherever it
#: stands among them (``-eou pipefail``, ``-oe pipefail``, ``-oc pipefail '<script>'``).
_NEXT_WORD_SHELLS = frozenset({"bash", "sh", "dash"})
#: Shells whose ``o`` takes the rest of its word where any follows (``-oerrexit``), else the
#: next word, and the letters after it are no flags (``-onocorrect`` holds no ``c``). Every
#: other shell's options are read both ways (:func:`_shell_readings`).
_REST_OF_WORD_SHELLS = frozenset({"zsh", "ksh"})
#: The names a program reads its own stdin by, as a file it is given (``sh /dev/stdin``).
_STDIN_FILES = frozenset({"-", "/dev/stdin", "/dev/fd/0", "/proc/self/fd/0"})
#: Wrappers that run the rest of their words as a command, and their options with a value.
_WRAPPERS: Mapping[str, frozenset[str]] = {
    "env": frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string"}),
    "command": frozenset(),
    "builtin": frozenset(),
    "exec": frozenset({"-a"}),
    "nohup": frozenset(),
    "time": frozenset({"-f", "--format", "-o", "--output"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "ionice": frozenset({"-c", "-n", "-p"}),
    "stdbuf": frozenset({"-i", "-o", "-e"}),
    "sudo": frozenset(
        {
            "-u",
            "--user",
            "-g",
            "--group",
            "-h",
            "--host",
            "-p",
            "--prompt",
            "-C",
            "--close-from",
            "-T",
            "--command-timeout",
            "-U",
            "--other-user",
            "-r",
            "--role",
            "-t",
            "--type",
            "-D",
            "--chdir",
        }
    ),
    "doas": frozenset({"-u", "-C"}),
    "xargs": frozenset(
        {
            "-a",
            "--arg-file",
            "-d",
            "--delimiter",
            "-E",
            "-e",
            "-I",
            "-i",
            "-L",
            "-l",
            "-n",
            "--max-args",
            "-P",
            "--max-procs",
            "-s",
        }
    ),
    "timeout": frozenset({"-s", "--signal", "-k", "--kill-after"}),
    "setsid": frozenset(),
    "chronic": frozenset(),
    "busybox": frozenset(),
}
#: Wrappers whose first plain word is theirs, not the command's (``timeout 30 git push``).
_WRAPPER_ARG = frozenset({"timeout"})
_FLOCK_VALUED = frozenset({"-w", "--wait", "--timeout", "-E", "--conflict-exit-code"})
#: Programs that run a command given among their own words: ``find -exec <command> ;``,
#: ``script -c <script>``, ``flock <file> -c <script>``, ``parallel <command> ::: <args>``.
_FIND_EXEC = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
#: ``git`` and ``gh`` by their program's name, git's dashed push and ``hub`` (git's wrapper) too.
_GIT_OR_GH = frozenset({"git", "git.exe", "git-push", "git-push.exe", "gh", "gh.exe", "hub"})
#: What takes its words as text, never as a command to run: ``echo git push -f`` prints, and
#: ``for t in git gh`` lists.
_TEXT_ONLY = frozenset({"echo", "printf", "for", "case", "select"})
#: HTTP clients a request to GitHub's API may go through (``curl -X DELETE …/git/refs/…``).
_HTTP = frozenset({"curl", "wget", "http", "https", "xh", "xhs"})
#: ``git``'s own options before its subcommand that take the next word as their value.
_GIT_VALUED = frozenset(
    {
        "-C",
        "-c",
        "--git-dir",
        "--work-tree",
        "--namespace",
        "--super-prefix",
        "--config-env",
        "--exec-path",
        "--list-cmds",
        "--attr-source",
    }
)
#: ``git push`` options that take the next word as their value.
_PUSH_VALUED = frozenset({"-o", "--push-option", "--repo", "--receive-pack", "--exec"})
_SEPARATORS = frozenset({"&&", "||", ";", ";;", "|", "|&", "&", "(", ")", "{", "}", "!"})
#: Reserved words a command may follow (``if git push -f``, ``then gh pr merge``): dropped.
_LEADING_RESERVED = frozenset(
    {"if", "then", "else", "elif", "while", "until", "do", "fi", "done", "esac", "coproc", "!"}
)
#: Shell syntax :func:`_command` does not model: where a level holds any, :func:`_risky` is
#: asked of all its words (it fails closed).
_UNMODELLED = frozenset(
    {
        *_LEADING_RESERVED,
        "for",
        "case",
        "function",
        "select",
        "{",
        "}",
        "[[",
        "]]",
    }
)
#: ``git push``'s long options that rewrite or delete, by their whole name: any prefix of one
#: counts, as git takes an unambiguous prefix (``--del``), and an ambiguous one is asked too.
_PUSH_LONG: Mapping[str, frozenset[str]] = {
    "force": frozenset({FORCE}),
    "force-with-lease": frozenset({FORCE}),
    "delete": frozenset({DELETE}),
    "mirror": frozenset({FORCE, DELETE}),
    "prune": frozenset({DELETE}),
}
_GRAPHQL_MERGE = re.compile(
    r"\b(?:mergePullRequest|enablePullRequestAutoMerge|enqueuePullRequest)\b"
)
_GRAPHQL_DELETE = re.compile(r"\bdeleteRefs?\b")
_GRAPHQL_UPDATE = re.compile(r"\bupdateRefs?\b")
_GRAPHQL_REPO_DELETE = re.compile(r"\bdeleteRepository\b")
_GRAPHQL_BRANCH_MERGE = re.compile(r"\bmergeBranch\b")
#: ``gh api``'s GraphQL endpoint: ``graphql`` itself, or a URL or path that ends in it
#: (``https://api.github.com/graphql``, ``/api/graphql`` on GitHub Enterprise).
_GRAPHQL_ENDPOINT = re.compile(r"(?:^|/)graphql/?(?:[?#]\S*)?$")
#: A REST path that is a repository itself (``repos/<o>/<r>``), and one that merges branches.
_REPO_PATH = re.compile(r"(?:^|/)repos/[^/\s?#]+/[^/\s?#]+/?(?:[?#]\S*)?$")
_MERGES_PATH = re.compile(
    r"(?:^|/)repos/[^/\s?#]+/[^/\s?#]+/(?:merges|merge-upstream)/?(?:[?#]\S*)?$"
)
_RISKY_WORD = re.compile(
    r"mergePullRequest|enablePullRequestAutoMerge|deleteRef|updateRef|pulls/[^/\s]+/merge"
    r"|deleteRepository|mergeBranch|/merges\b|/merge-upstream\b",
    re.IGNORECASE,
)
#: A program named by a path under a variable (``"$VENV/bin/python"``): a path, as ``./bin/x``.
_VARIABLE_PATH = re.compile(r"\$\{?[A-Za-z_][A-Za-z0-9_]*\}?/[^$`]*")
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\[[^\]]*\])?\+?=")
#: An HTTP client named in a text, as a program (``curl``, ``http``), not a URL's scheme.
_HTTP_NAMED = re.compile(r"\b(?:curl|wget|xhs?|https?)\b(?!:)", re.IGNORECASE)
#: GitHub's API named in a text (its host in any case, GitHub Enterprise's path, GraphQL's),
#: and a word of a request that writes there (a method, a merge, a GraphQL mutation).
_API_NAMED = re.compile(r"api\.github\.com|/api/v3/|/graphql\b", re.IGNORECASE)
#: An HTTP method that writes, as a client is given it (``-X DELETE``, ``-XPATCH``).
_WRITE_METHOD = re.compile(r"DELETE|PATCH|PUT|POST")
#: A method called ``push`` in another language's code (``out.push(x)``, ``list.push (x)``).
_METHOD_PUSH = re.compile(r"\.push\s*\(")
#: What in another language's code makes its ``.push(`` a push rlx asks about.
_FORCED_IN_CODE = re.compile(
    r"force|delete|mirror|prune|['\"][+:]|['\"]-[A-Za-z]*[fd]", re.IGNORECASE
)
_API_WRITE = re.compile(
    r"\b(?:delete|patch|put|post|merge|mutation)\b|" + _RISKY_WORD.pattern,
    re.IGNORECASE,
)
#: What :func:`_rough` asks of a text: ``git`` (in any case, as a program's name is found on
#: macOS and Windows) and after it ``push``; ``gh`` and after it a word of a merge, a delete,
#: a sync or the API; GitHub's API and a write to it, in either order (``requests.delete(
#: "https://api.github.com/…")``).
_ROUGH_PAIRS = (
    (re.compile(r"\b(?i:git)\b"), re.compile(r"\bpush\b")),
    (re.compile(r"\b(?i:gh)\b"), re.compile(r"\b(?:merge|delete|sync|api)\b")),
    (_API_NAMED, _API_WRITE),
    (_API_WRITE, _API_NAMED),
)
#: A hook that failed on a command that names ``git`` or ``gh`` at all refuses it
#: (:func:`_unmade`).
_MENTIONS = re.compile(r"\bgit\b|\bgh\b|git-push", re.IGNORECASE)
#: How deep it reads a script inside a script (``eval``, ``sh -c``, ``$(…)``, ``find -exec``):
#: past it, it reads no further and asks (:data:`UNREAD`), whatever the text holds.
_DEPTH = 6
#: The longest command it reads, in characters. Past it, it reads nothing, not even a regular
#: expression, and asks (:data:`UNREAD`): Kimi Code lets a hook that runs out of time
#: (:data:`TIMEOUT`) through unasked, and reading a long chain of commands costs more than its
#: length (``tests/test_kimi_asks.py`` times the worst shapes at this length). A commit or a
#: pull request with a long here-document is a few kilobytes.
MAX_COMMAND = 32_768
#: What one command's reading may cost: the characters of each script it reads and the words of
#: each simple command, summed. A command can hold commands that each hold the rest of it
#: (``x gh gh gh …``, each ``gh`` a command behind a launcher), and reading those costs the
#: square of its length: past this, it reads no further and asks (:data:`TOO_LONG`). The
#: commands a person or an agent writes cost a small part of it, a 32 KB here-document too.
_WORK = 1_000_000
#: Seconds one command's reading may take, past which it asks (:data:`TOO_LONG`): a backstop to
#: :data:`_WORK` on a loaded machine, well under :data:`TIMEOUT`, which also pays for Python's
#: start and the session's journals.
READ_SECONDS = 10.0


class _OutOfTime(Exception):
    """A reading past :data:`_WORK` or :data:`READ_SECONDS`."""


class _Reading(set[str]):
    """What :func:`findings` has found of a command so far, and what its reading has left to
    spend (:data:`_WORK`, :data:`READ_SECONDS`), shared with any reading made inside it, as is
    ``ran``, the words of each simple command read."""

    def __init__(self, within: _Reading | None = None) -> None:
        super().__init__()
        self.ran: list[list[str]] = within.ran if within is not None else []
        self._left: list[float] = (
            within._left if within is not None else [_WORK, time.monotonic() + READ_SECONDS]
        )

    def spend(self, work: int) -> None:
        """Count ``work`` against the reading's budget: past it, or past its time, it stops."""
        self._left[0] -= work
        if self._left[0] < 0 or time.monotonic() > self._left[1]:
            raise _OutOfTime


def findings(command: str, ran: list[list[str]] | None = None) -> tuple[str, ...]:
    """What of :data:`FORCE`, :data:`DELETE`, :data:`MERGE`, :data:`REPO_DELETE` and
    :data:`BRANCH_MERGE` (or :data:`UNREAD`, :data:`UNREAD_URL`, :data:`TOO_LONG`) ``command``
    would do, each once, in that order; ``()`` for none. A command longer than
    :data:`MAX_COMMAND`, or one whose reading runs past :data:`_WORK` or :data:`READ_SECONDS`,
    is :data:`TOO_LONG`, and one nested deeper than Python's stack takes is :data:`UNREAD`: it
    fails closed rather than run out of time or raise, as a hook that fails or times out is let
    through. ``ran`` is given the words of each simple command it read, for another agent's
    check to ask more of them (``opencode_asks``)."""
    if len(command) > MAX_COMMAND:
        return (TOO_LONG,)  # before any regular expression: too long to be sure of in time
    found = _Reading()
    found.ran = found.ran if ran is None else ran
    try:
        _scan(command, found, 0)
    except RecursionError:
        found.add(UNREAD)  # nested past the stack: asked (fails closed)
    except _OutOfTime:
        found.add(TOO_LONG)  # more to read than its time allows: asked (fails closed)
    return tuple(what for what in _ORDER if what in found)


def _scan(
    source: str, found: _Reading, depth: int, body: bool = False, fed: Sequence[str] = ()
) -> None:
    """Read ``source``, a script: its commands, each command substitution's, and each
    here-document's body as a script of its own (``body``), which the program it feeds may run
    (``sh <<EOF``, ``ssh host <<EOF``). ``fed`` are the bodies of the script around a command
    substitution, which :func:`_joined` took out there: one of its own commands may read them
    (``"$(python3 - <<EOF … EOF)"``)."""
    if depth > _DEPTH:
        found.add(UNREAD)  # a script that deep in scripts: asked, whatever it holds
        return
    found.spend(len(source) + 1)
    source, bodies, substitutions = _joined(source)
    heard = [*bodies, *fed]  # what a here-document of its commands may feed them
    said = "\n".join([source, *heard])  # what a command's `_rough` is asked of: bodies too
    for text in bodies:
        _scan(text, found, depth + 1, body=True)
    for inner in substitutions:
        _scan(inner, found, depth + 1, fed=heard)
    try:
        words = _split(source)
    except ValueError:
        if _rough(source) or _http_rough(source):
            found.add(UNREAD)  # text it cannot split, naming git, gh or a write over HTTP
        return
    for word in words:
        if _sets_git_config(word):
            found.add(UNREAD)  # GIT_CONFIG_* in the environment: as `git -c`, an alias or more
        runs = _COMMAND_ENV.fullmatch(word)
        if runs is not None:  # GIT_SSH_COMMAND=…, GIT_EDITOR=…: a command git runs, a script
            setting = _Reading(found)
            _scan(runs.group(1), setting, depth + 1)
            found.update(setting)
            if not setting and _rough(runs.group(1)):
                found.add(UNREAD)  # one only the program it names reads, around a push
    written = _written_files(words)
    commands = list(_piped_commands(words))
    data = _data_text(commands)
    starts = sorted({0, *(at for at, (_, piped) in enumerate(commands) if not piped)})
    for start, end in itertools.pairwise([*starts, len(commands)]):
        pipeline = commands[start:end]
        # One text for the pipeline, its commands' words but their names: what a pipe in it
        # may carry (`echo '<code>' | cat | python3`), the same text for each, read once.
        carried = "\n".join(" ".join(simple[1:]) for simple, _ in pipeline[:-1])
        for simple, piped in pipeline:
            _command(
                simple,
                found,
                depth,
                said,
                "\n".join(heard),
                piped=piped,
                own=data,
                written=written,
                before=carried if piped else "",
            )
    if not found and (body or _unmodelled(words)) and _risky(words):
        found.add(UNREAD)  # syntax it does not model, around a risky word: asked (fails closed)


@functools.lru_cache(maxsize=16)
def _http_rough(text: str) -> bool:
    """Whether ``text`` names an HTTP client (:data:`_HTTP_NAMED`) and, beside it, GitHub's
    API or a write to a URL only the shell knows (a method that writes and a ``$``): what text
    rlx cannot split into words is asked about for. The client's name alone is in many a
    commit message with an apostrophe (``don't follow https redirects``)."""
    return _HTTP_NAMED.search(text) is not None and (
        _API_NAMED.search(text) is not None
        or ("$" in text and _WRITE_METHOD.search(text) is not None)
    )


def _data_text(commands: Sequence[tuple[list[str], bool]]) -> str:
    """The text of the simple ``commands`` (:func:`_piped_commands`) other than git's and
    gh's: what one of them may write into a file the script runs (``printf '…' > run.sh``).
    git's and gh's commands are read as commands, so a plain ``git push`` beside
    ``bash "$DIR/run.sh"`` is no text of that file's."""
    return "\n".join(
        " ".join(simple)
        for simple, _ in commands
        if _program((_unwrapped(simple)[0] or [""])[0]) not in {"git", "gh", "hub"}
    )


def _rough_code(code: str) -> bool:
    """:func:`_rough` of another language's ``code``: a method named ``push`` (JavaScript's
    and Ruby's arrays: ``out.push(x)``) is no ``git push``, unless the code also names a force,
    a delete, a mirror or a prune, or a quoted ``+``/``:`` refspec (GitPython's
    ``origin.push(force=True)``)."""
    if _FORCED_IN_CODE.search(code) is None:
        code = _METHOD_PUSH.sub(".method(", code)
    return _rough(code)


@functools.lru_cache(maxsize=16)
def _rough(text: str) -> bool:
    """Whether ``text`` names ``git`` and after it ``push``, or ``gh`` and after it ``merge``,
    ``delete``, ``sync`` or ``api``, or GitHub's API and a write to it, anywhere
    (:data:`_ROUGH_PAIRS`): where it is no command rlx can read, asked about. Each pair in one
    pass: the first ``git`` comes before any later ``push`` that a ``git`` does. One pattern
    with ``.*`` between them backtracked, and asked of every simple command's text it cost the
    cube of a long chain's length (``gh;`` 800 times, 2.4 KB: 4 s, the review of #993). Kept
    for the few texts a command reads it of."""
    for lead, then in _ROUGH_PAIRS:
        first = lead.search(text)
        if first is not None and then.search(text, first.end()) is not None:
            return True
    return False


def _unmodelled(words: Sequence[str]) -> bool:
    """Whether ``words`` hold shell syntax :func:`_command` does not model: a reserved word,
    a group, a here-document."""
    return any(
        word in _UNMODELLED
        or word.startswith("<<")
        or set(word) - {"\n"} in ({"("}, {")"}, {"(", ")"})
        for word in words
    )


def _risky(words: Sequence[str]) -> bool:
    """Whether any of ``words`` reads as part of a force push, a remote delete or a merge,
    wherever it stands in its simple command: ``push`` (or ``git-push``) and after it a force,
    delete, mirror or prune flag or a ``+``, ``:`` or ``$`` refspec; ``pr`` then ``merge`` or
    ``--delete-branch``; ``repo sync`` then ``--force``; a GraphQL mutation that merges or
    rewrites; ``git/refs`` beside a ``DELETE`` or ``PATCH``."""
    pushed = pr = repo = synced = refs = rewrite = False
    for word in words:
        if _separates(word):
            if refs and rewrite:
                return True
            pushed = pr = repo = synced = refs = rewrite = False  # each simple command apart
            continue
        if word == "push" or _program(word) == "git-push":
            pushed = True
            continue
        if pushed and _risky_push_word(word):
            return True
        if _RISKY_WORD.search(word) or (pr and word == "merge") or (repo and word == "delete"):
            return True
        if pr and word.split("=", 1)[0] == "--delete-branch":
            return True
        if synced and word.split("=", 1)[0] == "--force":
            return True
        synced = synced or (repo and word == "sync")
        pr = pr or word == "pr"
        repo = repo or word == "repo"
        refs = refs or "git/refs" in word.lower() or _REPO_PATH.search(word.lower()) is not None
        rewrite = rewrite or word.upper().endswith(("DELETE", "PATCH"))
    return refs and rewrite


def _risky_push_word(word: str) -> bool:
    return any(_risky_push_one(expanded) for expanded in _braces(word))


def _risky_push_one(word: str) -> bool:
    if _unknowable(word):
        return True
    if word.startswith("--"):
        return bool(_push_long(word))
    if word.startswith("-") and len(word) > 1:
        return "f" in word[1:] or "d" in word[1:]
    return word.startswith("+") or (word.startswith(":") and len(word) > 1)


def _push_long(word: str) -> frozenset[str]:
    """What a ``git push`` long option (``--del``, ``--force-with-lease=x``) does by git's
    prefix rule: each of :data:`_PUSH_LONG` it is a prefix of."""
    name = word[2:].split("=", 1)[0]
    if not name:
        return frozenset()
    return frozenset().union(*(what for full, what in _PUSH_LONG.items() if full.startswith(name)))


#: A brace group with no brace inside (``{+main,+dev}``, ``{a..c}``), not ``${…}``: a list
#: where a comma stands in it, a range of characters where it is ``<c>..<c>``
#: (:func:`_brace`). Linear: each run of characters is read once, where a pattern that
#: matched a list by its comma took the square of a long word's length.
_BRACE = re.compile(r"(?<!\$)\{([^{}]*)\}")
_BRACE_RANGE = re.compile(r"(.)\.\.(.)")
#: How many words a brace expansion makes before rlx stops expanding and asks instead.
_BRACE_WORDS = 64


def _brace(word: str) -> re.Match[str] | None:
    """The first brace list or range in ``word`` (:data:`_BRACE`), or None."""
    for match in _BRACE.finditer(word):
        if "," in match.group(1) or _BRACE_RANGE.fullmatch(match.group(1)):
            return match
    return None


def _braces(word: str) -> list[str]:
    """``word`` as the shell's brace expansion makes it words: ``{+main,+dev}`` is ``+main``
    and ``+dev``, ``{a..c}`` is ``a``, ``b`` and ``c``. Past :data:`_BRACE_WORDS` of them, a
    ``$`` is among them, a word only the shell knows (asked). A word without one is itself."""
    match = _brace(word)
    if match is None:
        return [word]
    ranged = None if "," in match.group(1) else _BRACE_RANGE.fullmatch(match.group(1))
    if ranged is None:
        alternatives = match.group(1).split(",")
    else:
        low, high = ord(ranged.group(1)), ord(ranged.group(2))
        step = 1 if high >= low else -1
        alternatives = [chr(code) for code in range(low, high + step, step)][: _BRACE_WORDS + 1]
    words: list[str] = []
    for alternative in alternatives:
        words += _braces(word[: match.start()] + alternative + word[match.end() :])
        if len(words) > _BRACE_WORDS:
            return [*words[:_BRACE_WORDS], "$"]
    return words


def _expanded(words: Sequence[str], found: set[str]) -> list[str]:
    """``words`` as the shell's brace expansion makes them (:func:`_braces`), each word it makes
    empty dropped, as the shell drops one (``gh {pr,} merge`` is ``gh pr merge``). Each word's
    length is charged to the reading (:func:`_charge`)."""
    made: list[str] = []
    for word in words:
        _charge(found, len(word) + 1)
        made += [each for each in _braces(word) if each or _brace(word) is None]
    return made


def _charge(found: set[str], work: int) -> None:
    """``work`` charged to ``found``'s reading where it is one (:meth:`_Reading.spend`): past
    its budget or its time, the reading stops."""
    if isinstance(found, _Reading):
        found.spend(work)


_HEREDOC = re.compile(r"<<(-?)[ \t]*((?:'[^']*'|\"[^\"]*\"|\\.|[^\s;&|()<>'\"\\])+)")
"""A here-document's operator and its delimiter, quoted or not: ``<<EOF``, ``<<-EOF``,
``<< 'EOF'``, ``<<"EOF"``, ``<<\\EOF``."""


#: Where a shell word starts (after a blank or an operator): where ``case`` is a reserved word.
_WORD_STARTS = frozenset(" \t\r\n;&|()")
#: ``case`` and ``esac`` as reserved words: the word alone, before a blank or an operator.
_CASE_WORD = re.compile(r"(?:case|esac)(?=[\s;&|()]|$)")
#: The reserved words a command follows (``then case …``, ``do esac``…).
_BEFORE_COMMAND = frozenset({"then", "do", "else", "elif", "if", "while", "until", "{", "!"})
#: A substitution's quotes and backslashes, taken out of the text around it (:func:`_joined`).
_QUOTES_OUT = str.maketrans("", "", "\"'\\")
#: The same, and its separators made blanks: an unquoted substitution's script that holds a
#: quoted one, left as one command's words (:func:`_joined`).
_SCRIPT_OUT = str.maketrans({**dict.fromkeys("\"'\\"), **dict.fromkeys(";&|()<>\n", " ")})
_COMMAND_GAP = re.compile(r"[\s;&|()]")


def _starts_command(out: Sequence[str]) -> bool:
    """Whether a word after the text ``out`` holds (:func:`_joined`'s) starts a command: after
    ``;``, ``&``, ``|``, ``(`` (a substitution's too) or a new line, or after a reserved word
    a command follows. ``case`` is a reserved word there alone; elsewhere it is an argument
    (``grep -c case notes.md``)."""
    pieces: list[str] = []
    for piece in reversed(out):  # its last 64 characters, never a long piece whole
        pieces.append(piece[-64:])
        if sum(map(len, pieces)) >= 64:
            break
    tail = "".join(reversed(pieces))[-64:].rstrip(" \t")
    if not tail or tail[-1] in ";&|(\n":
        return True
    return _COMMAND_GAP.split(tail)[-1] in _BEFORE_COMMAND


def _joined(source: str) -> tuple[str, list[str], list[str]]:
    """``source`` as a shell has it before it splits words, its here-documents' bodies, and
    the scripts of its outermost command substitutions.

    Each backslash-newline is joined (outside single quotes: ``git push origin main \\<NL>
    --force`` is one command), and each comment dropped, a ``#`` that starts a word outside
    quotes, to the end of its line (one inside a word, ``feature#12``, or after an escaped
    blank, is the word's). A comment's backslash joins nothing.

    Each here-document's body is taken out, the lines after its command's to its delimiter's
    (to the end where none closes it, as a shell reads it): a body is text its command reads,
    no words of the command. Left in, an apostrophe in one body paired with the next body's,
    and the commands between the two read as one quoted word.

    A ``$(…)``, ``<(…)`` or backquoted script is the commands it holds, inside double quotes
    too, where the shell starts over, and its parentheses pair as the shell pairs them, quotes
    and all: the body of ``-m "$(cat <<'EOF' … EOF)"`` is taken out as any other. A
    ``$'…'`` is the text its escapes make (``\\'`` an apostrophe), quoted plainly; a
    ``$((…))`` is arithmetic, one word, no here-document in its ``<<``."""
    out: list[str] = []
    bodies: list[str] = []
    substitutions: list[str] = []
    awaited: list[tuple[str, bool]] = []  # here-documents whose bodies start at the next line
    inside: list[str] = []  # each `"`, `$(` and `(` open here, the outermost first
    opened = -1  # where in `out` the outermost substitution open here starts, or -1
    nested = False  # a substitution in quotes stands inside the outermost one open here
    quotes = subs = 0  # how many `"` and `$(` are in `inside`: asked so, never by a walk of it
    at, end = 0, len(source)
    while at < end:
        char = source[at]
        if char == "\\":
            if source.startswith("\n", at + 1) or source.startswith("\r\n", at + 1):
                at += 2 if source[at + 1] == "\n" else 3
                continue
            out.append(source[at : at + 2])
            at += 2
            continue
        if char == "`":  # a backquoted script: to the next backquote not escaped
            close = at + 1
            while close < end and source[close] != "`":
                close += 2 if source[close] == "\\" else 1
            text = source[at : close + 1]
            nested = nested or quotes > 0
            if opened < 0:
                substitutions.append(source[at + 1 : close])
                if inside[-1:] == ['"']:  # its quotes close none around it (as `$(…)`'s below)
                    text = text.translate(_QUOTES_OUT)
            out.append(text)
            at = close + 1
            continue
        arithmetic = _arithmetic_end(source, at) if source.startswith("$((", at) else None
        if arithmetic is not None:
            text = source[at:arithmetic]
            if opened < 0:
                substitutions += _joined(text[3:-2])[2]
            quoted = inside[-1:] == ['"']
            out.append(text if quoted else '"' + re.sub(r'(["\\])', r"\\\1", text) + '"')
            at = arithmetic
            continue
        if source.startswith("$(", at) or (
            inside[-1:] != ['"'] and source.startswith(("<(", ">("), at)
        ):
            if not subs:
                opened = len(out) + 1
                nested = False
            else:
                nested = nested or quotes > 0
            inside.append("$(")
            subs += 1
            out.append(source[at : at + 2])
            at += 2
            continue
        if inside[-1:] == ['"']:
            if char == '"':
                inside.pop()
                quotes -= 1
            out.append(char)
            at += 1
            continue
        if source.startswith("$'", at):  # ANSI-C quoting: the text its escapes make
            close = at + 2
            while close < end and source[close] != "'":
                close += 2 if source[close] == "\\" else 1
            if close >= end:  # nothing closes it: as it is, for the split to refuse
                out.append(source[at:])
                break
            out.append(shlex.quote(_ansi_c(source[at + 2 : close])))
            at = close + 1
            continue
        if char == "'":  # to its closing quote, as it is; to the end where none closes it
            close = source.find("'", at + 1)
            close = end if close < 0 else close + 1
            out.append(source[at:close])
            at = close
            continue
        if char == "#" and (
            not out or (out[-1][-1:] in " \t\r\n;&|()<>" and not out[-1].startswith("\\"))
        ):
            line_end = source.find("\n", at)
            at = end if line_end < 0 else line_end
            continue
        if source.startswith("<<<", at):  # a here-string: one word, no body
            out.append("<<<")
            at += 3
            continue
        heredoc = _HEREDOC.match(source, at) if char == "<" else None
        if heredoc is not None:
            awaited.append((re.sub(r"['\"\\]", "", heredoc.group(2)), bool(heredoc.group(1))))
            out.append(heredoc.group())
            at = heredoc.end()
            continue
        if subs and (not out or out[-1][-1:] in _WORD_STARTS) and _starts_command(out):
            # A `case` in a substitution: its patterns' `)` close nothing, to its `esac`.
            reserved = _CASE_WORD.match(source, at)
            if reserved is not None and (reserved.group() == "case" or inside[-1:] == ["case"]):
                if reserved.group() == "case":
                    inside.append("case")
                else:
                    inside.pop()
                out.append(reserved.group())
                at = reserved.end()
                continue
        if char == ")" and inside[-1:] == ["case"]:
            out.append(char)
            at += 1
            continue
        if char in '"(':
            inside.append(char)
            quotes += char == '"'
        elif char == ")" and inside:
            closed = inside.pop()
            subs -= closed == "$("
            if closed == "$(" and not subs:  # the outermost substitution: its script
                script = "".join(out[opened:])
                substitutions.append(script)
                if inside[-1:] != ['"'] and nested:
                    # `V=$(basename "$(cut -d'"' -f4)")`: its script is read on its own, so
                    # what stands for it here holds none of its quotes or separators.
                    out[opened:] = [script.translate(_SCRIPT_OUT)]
                if inside[-1:] == ['"']:
                    # Read on its own, so its quotes close none of the text around it: left
                    # in, `"$(cut -d'"' -f4)"` paired its `"` with the next substitution's,
                    # and the commands between read as one quoted word.
                    out[opened:] = [script.translate(_QUOTES_OUT)]
                opened = -1
        out.append(char)
        at += 1
        if char == "\n" and awaited:
            for delimiter, tabs in awaited:
                text, at = _heredoc_body(source, at, delimiter, tabs)
                bodies.append(text)
            awaited.clear()
    if opened >= 0:  # a substitution nothing closes: what it holds, to the end
        substitutions.append("".join(out[opened:]))
    return "".join(out), bodies, substitutions


#: How far into a ``$((`` it looks for the ``))`` that makes it arithmetic.
_ARITHMETIC_LENGTH = 1024


def _arithmetic_end(source: str, at: int) -> int | None:
    """Where the arithmetic ``$((…))`` at ``at`` ends, past its ``))``; None where its
    parentheses close otherwise (``$( (…); … )``, a subshell in a command substitution), or
    not within :data:`_ARITHMETIC_LENGTH`: read then as a command substitution."""
    depth = 2
    for n in range(at + 3, min(len(source), at + _ARITHMETIC_LENGTH)):
        if source[n] == "(":
            depth += 1
        elif source[n] == ")":
            depth -= 1
            if depth == 1:
                return n + 2 if source.startswith(")", n + 1) else None
    return None


_ANSI_C = re.compile(
    r"\\(?:([abeEfnrtv\\'\"?])|([0-7]{1,3})|x([0-9A-Fa-f]{1,2})|u([0-9A-Fa-f]{1,4})"
    r"|U([0-9A-Fa-f]{1,8})|c(.))",
    re.DOTALL,
)
_ANSI_C_LETTERS = {"a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "n": "\n"}
_ANSI_C_LETTERS.update({"r": "\r", "t": "\t", "v": "\v"})


def _ansi_c(text: str) -> str:
    """The text inside ``$'…'`` as bash expands it: ``\\'`` an apostrophe, ``\\x2b`` a ``+``,
    ``\\n`` a new line, and nothing from a NUL on; an escape it does not know stays as it is."""

    def one(match: re.Match[str]) -> str:
        letter, octal, *hexadecimal, control = match.groups()
        if letter is not None:
            return _ANSI_C_LETTERS.get(letter, letter)
        if control is not None:
            return chr(ord(control) & 0x1F)
        if octal is not None:
            number = int(octal, 8)
        else:
            number = int(next(digits for digits in hexadecimal if digits is not None), 16)
        return chr(number) if number <= 0x10FFFF else "\ufffd"

    return _ANSI_C.sub(one, text).split("\0", 1)[0]


def _heredoc_body(source: str, at: int, delimiter: str, tabs: bool) -> tuple[str, int]:
    """The here-document body that starts at ``at``, and where the text goes on after it:
    each line to the one that is ``delimiter`` alone (after its leading tabs for ``<<-``)."""
    lines: list[str] = []
    end = len(source)
    while at < end:
        stop = source.find("\n", at)
        line = source[at : end if stop < 0 else stop].removesuffix("\r")
        at = end if stop < 0 else stop + 1
        if (line.lstrip("\t") if tabs else line) == delimiter:
            break
        lines.append(line)
    return "\n".join(lines), at


def _split(source: str) -> list[str]:
    """``source``'s words and operators (:func:`_joined` first): a new line outside quotes is
    an operator, as ``;`` is (:func:`_separates`); one inside quotes stays in its word, as a
    ``sh -c`` script's own."""
    lexer = shlex.shlex(source.replace("\r\n", "\n"), posix=True, punctuation_chars=";&|()<>\n")
    lexer.whitespace_split = True
    lexer.whitespace = " \t\r"
    lexer.commenters = ""
    return list(lexer)


def _separates(word: str) -> bool:
    """Whether ``word`` ends a simple command: ``&&``, ``;``, ``|``, a new line, a group."""
    return word in _SEPARATORS or (bool(word) and set(word) <= set(";&|()\n"))


def _simple_commands(words: Sequence[str]) -> Iterable[list[str]]:
    for simple, _ in _piped_commands(words):
        yield simple


def _piped_commands(words: Sequence[str]) -> Iterable[tuple[list[str], bool]]:
    """Each simple command of ``words``, and whether a pipe feeds its stdin (``|`` or ``|&``
    before it)."""
    current: list[str] = []
    piped = False
    for word in words:
        if _separates(word):
            if current:
                yield current, piped
            elif piped and word in {"(", "{"}:
                continue  # `| ( sh )`, `| { sh; }`: the group's first command reads the pipe
            current = []
            piped = word in {"|", "|&"}
        else:
            current.append(word)
    if current:
        yield current, piped


def _file_named(word: str) -> str:
    """The file a script's ``word`` names, as the files it writes are kept
    (:func:`_written_files`): ``./x.sh`` and ``x.sh`` are one file."""
    return posixpath.normpath(word) if word else word


def _written_files(words: Sequence[str]) -> frozenset[str]:
    """The files a script's ``words`` write: each output redirection's target (``> x.sh``,
    ``>> x.sh``) and the files a ``tee`` is given, for a shell or an interpreter that runs one
    of them in the same command (:func:`_command`)."""
    written: set[str] = set()
    tee = False
    for at, word in enumerate(words):
        if _separates(word):
            tee = False
        elif _redirection(word) and ">" in word and at + 1 < len(words):
            written.add(_file_named(words[at + 1]))
        elif tee and not word.startswith("-"):
            written.add(_file_named(word))
        else:
            tee = tee or _program(word) == "tee"
    return frozenset(written)


def _command(
    words: list[str],
    found: _Reading,
    depth: int,
    source: str,
    bodies: str = "",
    *,
    piped: bool = False,
    own: str | None = None,
    written: frozenset[str] = frozenset(),
    before: str = "",
) -> None:
    """One simple command's ``words``, in a script whose text (here-documents' bodies too) is
    ``source`` and whose here-documents' bodies are ``bodies``, a pipe feeding it where
    ``piped`` (from the commands whose words, their names aside, are ``before``), and whose
    commands write the files ``written`` (:func:`_written_files`), the text of those that may
    write one ``own`` (:func:`_data_text`; ``source`` where not given): what it runs, and
    what of it :func:`findings` asks about."""
    if depth > _DEPTH:
        found.add(UNREAD)  # `find -exec` in `find -exec` …: as deep as a script in a script
        return
    found.spend(len(words) + 1)
    own = source if own is None else own
    # A process substitution's words are its own script's, read as one (`_scan`): the
    # command keeps the `<(` word, the file it reads, and none of the words after it.
    opened = next((at for at, word in enumerate(words) if word.startswith(("<(", ">("))), None)
    words = words if opened is None else words[: opened + 1]
    for at, word in enumerate(words[:-1]):
        if word == "<<<":  # a here-string: what the command reads, a shell's script
            _scan(words[at + 1], found, depth + 1)
    fed_by = words  # its redirections too: a here-document or a file its stdin reads
    # Its stdin from a process substitution (`bash < <(…)`): what that prints, a pipe's.
    substituted = any(
        word == "<" and fed_by[at + 1].startswith("<(") for at, word in enumerate(fed_by[:-1])
    )
    if substituted:  # a launcher and ssh hand it on as they hand on a pipe
        piped, before = True, source
    words, xargs = _unwrapped(words)
    if not words:
        return
    found.ran.append(words)
    name = _program(words[0])
    rest = words[1:]
    rough = _rough(source)
    interpreter = _interpreter(name)
    if interpreter is not None:  # another language's code, or a command shell's of Windows
        heard = [fed_by[at + 1] for at, word in enumerate(fed_by[:-1]) if word == "<<<"]
        if substituted:  # `python3 < <(…)`: what the substitution prints, its text's
            fed = source
        elif piped or any(word.startswith("<<") for word in fed_by):
            # A here-document's or here-string's text, or the words of the commands before the
            # pipe, their names aside: `echo '<code>' | python3`, not `git push … | tool py`.
            fed = "\n".join([bodies, *heard, before])
        else:
            fed = ""
        # A file it runs that the script writes may hold a here-document's body too.
        _interpreted(interpreter, rest, found, depth, fed, "\n".join([own, bodies]), written)
    if _unknowable(words[0]) and not _VARIABLE_PATH.fullmatch(words[0]) and rough:
        found.add(UNREAD)  # `$CMD`, `` `echo git push -f` ``: code only the shell has
    if _file_named(words[0]) in written and _rough(own):
        found.add(UNREAD)  # `./x.sh` after `echo … > x.sh`: a script file rlx never reads
    if name in _SHELLS:
        if (xargs or substituted) and rough:
            found.add(UNREAD)  # `xargs -0 sh -c`, `sh < <(…)`: a script rlx never sees
        for script, stdin, file in _shell_readings(name, rest):
            if script is not None:
                inner = _Reading(found)
                _scan(script, inner, depth + 1)
                found.update(inner)
                if _unknowable(script) and rough:
                    found.add(UNREAD)  # `bash -c "$CMD"`: a script rlx never sees
                if name in _OTHER_LANGUAGE_SHELLS and not inner and _rough(script):
                    found.add(UNREAD)  # another shell's language, around a push: asked
            elif stdin and rough:
                found.add(UNREAD)  # a shell reading its script from stdin: a pipe, a heredoc
            elif _rough(own) and (
                (file is not None and _file_named(file) in written)
                or any(_unknowable(w) or w.startswith("<(") for w in rest)
            ):
                # `bash <(…)`, `bash "$F"`, `sh x.sh` after `echo … > x.sh`: a script file
                # rlx never reads, where the text of the commands that may write it names a
                # push (`own`: not git's or gh's own, which are read as commands, and not a
                # here-document's body, which is read as a script of its own)
                found.add(UNREAD)
        return
    if name in {"source", "."} and rough and (not rest or _unknowable(rest[0]) or "<" in rest[0]):
        found.add(UNREAD)  # `source <(…)`, `. "$F"`: a script rlx never reads
    elif name in {"source", "."} and rest and rough and rest[0] in _STDIN_FILES:
        found.add(UNREAD)  # `source /dev/stdin`: its script from a pipe
    elif name in {"source", "."} and rest and _file_named(rest[0]) in written and _rough(own):
        found.add(UNREAD)  # `. ./x.sh` after `echo … > x.sh`: a script file rlx never reads
    if xargs and name in _GIT_OR_GH:
        found.add(UNREAD)  # xargs adds words rlx never sees
    if name == "eval":
        _scan(" ".join(rest), found, depth + 1)
        if any(_unknowable(word) for word in rest) and rough:
            found.add(UNREAD)  # `eval $CMD`, `eval "$(printf …)"`: code only the shell has
        return
    if name == "trap":  # trap [-lp] [<command> <signal>…]: the command runs on the signal
        operands = [word for word in rest if not word.startswith("-")]
        if len(operands) > 1:
            _scan(operands[0], found, depth + 1)
            if _unknowable(operands[0]) and rough:
                found.add(UNREAD)  # `trap "$CMD" EXIT`: code only the shell has
        return
    if name in {"scp", "sftp"}:  # their -o settings are ssh's: a command it runs here
        _ssh_settings(_options(rest, _SCP_VALUED)[0], found, depth)
        return
    if name == "rsync":  # rsync -e <its ssh's command line>, --rsync-path <the remote's>
        for option, value in _options(rest, _RSYNC_VALUED, _RSYNC_VALUED_LONG)[0]:
            if option in {"-e", "--rsh", "--rsync-path"}:
                _scan(value, found, depth + 1)
        return
    if name in {"ssh", "ssh.exe"}:  # ssh [options] <host> [<command>…]: a remote shell's script
        options, operands = _options(rest, _SSH_VALUED, intersperse=False)
        _ssh_settings(options, found, depth)
        if len(operands) > 1:
            remote = " ".join(operands[1:])
            _scan(remote, found, depth + 1)
            # Its stdin (a pipe, a here-document) is the remote command's: a shell or another
            # language's interpreter there reads it as one here would (`ssh host python3 -`).
            feeding = _feeding(fed_by)
            try:
                remote_words = _split(remote) if feeding or piped else []
            except ValueError:  # what the _scan above asks about, where it names a push
                remote_words = []
            for simple in _simple_commands(remote_words):
                there = [*simple, *feeding]
                _command(there, found, depth + 1, source, bodies, piped=piped, before=before)
        elif rough:
            found.add(UNREAD)  # the remote shell reads its script from stdin: a pipe
        return
    if name in {"su", "runuser"}:  # su [options] [<user>] -c <script>
        script = _option_value(rest, "c", "--command", "--session-command")
        if script is not None:
            _scan(script, found, depth + 1)
        elif rough:
            found.add(UNREAD)  # its shell reads its script from stdin: a pipe
        return
    if name == "tmux":
        _tmux(rest, found, depth)
        return
    if name == "hyperfine":  # hyperfine [options] <command>…: each a shell's, its -p/-c/-s too
        for word in rest:
            _scan(word, found, depth + 1)
        return
    if name == "watch":  # watch [options] <command…>: `sh -c` of its words, or them with -x
        options, operands = _options(rest, "nq", _WATCH_VALUED_LONG, intersperse=False)
        if any(option in {"-x", "--exec"} for option, _ in options):
            _command(operands, found, depth + 1, source)
        else:
            _scan(" ".join(operands), found, depth + 1)
        return
    if name == "nix-shell":  # nix-shell --run <script> (--command too): bash runs the string
        for at, word in enumerate(rest[:-1]):
            if word in {"--run", "--command"}:
                _scan(rest[at + 1], found, depth + 1)
        return
    if name == "nix" and rest[:1] in (["develop"], ["shell"]):  # nix develop -c <command…>
        for at, word in enumerate(rest):
            if word in {"-c", "--command"}:
                _command(list(rest[at + 1 :]), found, depth + 1, source)
                break
        return
    if name in {"sqlite3", "sqlite"}:  # its dot-commands: `.shell <command>`, `.system …`
        stdin = piped or substituted or any(word.startswith("<<") for word in fed_by)
        given = [word for word in rest if _SQLITE_RUNS.search(word)]
        if any(_rough(word) for word in given) or (stdin and rough and _SQLITE_RUNS.search(source)):
            found.add(UNREAD)  # a command its shell runs, around a push: asked
        return
    if _code_given(name, rest):
        found.add(UNREAD)  # a command line given to a program that runs it, around a push
    if name == "script" or name == "npx" or (name == "npm" and rest[:1] in (["exec"], ["x"])):
        # script -c <script>, npx -c <script> (and npm exec's): a shell runs the string
        script = _option_value(rest, "c", "--command" if name == "script" else "--call")
        if script is not None:
            _scan(script, found, depth + 1)
    if name == "flock":  # flock [options] <file> (-c <script> | <command…>)
        script = _flag_value(rest, "-c") or _flag_value(rest, "--command")
        if script is not None:
            _scan(script, found, depth + 1)
            return
        at = 0
        while at < len(rest) and rest[at].startswith("-"):
            at += 2 if rest[at] in _FLOCK_VALUED else 1
        _command(list(rest[at + 1 :]), found, depth + 1, source)
        return
    if name == "find":
        for at, word in enumerate(rest):
            if word in _FIND_EXEC:
                _command([w for w in rest[at + 1 :] if w != "+"], found, depth + 1, source)
                return
    if name == "parallel":  # its command, and words it adds that rlx never sees
        _scan(" ".join(word for word in rest if not word.startswith("-")), found, depth + 1)
        if _rough(source):
            found.add(UNREAD)
        return
    if name in _HTTP:
        _http(name, rest, found)
        return
    if name in {"git", "git.exe", "hub"}:  # hub: git under another name, and its own `api`
        _git(rest, found)
        for script, argv in _git_runs(rest):
            if argv:
                _command(argv, found, depth + 1, source)
            else:
                _scan(script, found, depth + 1)
        if name == "hub" and rest[:1] == ["api"]:
            _gh(rest, found)
    elif name in {"git-push", "git-push.exe"}:  # git's own dashed form (git-core/git-push)
        _git(["push", *rest], found)
    elif name in {"gh", "gh.exe"}:
        _gh(rest, found)
        alias = _gh_alias(rest)
        if alias is not None:
            inner = _Reading(found)
            _scan(alias, inner, depth + 1)
            if inner:
                found.add(UNREAD)  # an alias a later `gh` runs: a push or a merge by a new name
    elif name.startswith("$") and ("push" in rest or {"pr", "merge"} <= set(rest)):
        found.add(UNREAD)  # a program named by a variable: git or gh, for all rlx can tell
    elif name not in _TEXT_ONLY:
        feeding = _feeding(fed_by)  # its stdin's here-documents and here-strings: the launched's
        runs: list[list[str]] = []
        if name == "uv" and rest[:1] == ["run"] and "-" in rest[1:] and (feeding or piped):
            runs.append(["python3", "-"])  # `uv run -`: Python's code from stdin, as `python3 -`
        for launched in _launched(rest, stdin=bool(feeding) or piped):
            if xargs:
                found.add(UNREAD)  # xargs adds words rlx never sees
            runs.append(launched)
        for run in runs:
            run_words = [*run, *feeding]
            _command(
                run_words,
                found,
                depth + 1,
                source,
                bodies,
                piped=piped,
                own=own,
                written=written,
                before=before,
            )


#: ``watch``'s long options that take the next word as their value.
_WATCH_VALUED_LONG = frozenset({"--interval", "--equexit"})
#: Programs that run a command line given among their own words, in a language of their own
#: (IPython's, Julia's, Expect's, Vim's ``:!``, Emacs Lisp, a debugger's), by the options
#: that give it; a Vim's ``+<command>`` too. rlx does not read those languages: where the
#: text names a push, a ``gh`` merge or a write to GitHub's API (:func:`_rough`), it asks.
_CODE_OPTIONS: Mapping[str, frozenset[str]] = {
    "ipython": frozenset({"-c"}),
    **dict.fromkeys(("tsx", "ts-node"), frozenset({"-e", "--eval", "-p", "--print"})),
    "julia": frozenset({"-e", "-E", "--eval", "--print"}),
    "expect": frozenset({"-c"}),
    **dict.fromkeys(
        ("vim", "nvim", "vi", "ex", "view", "gvim", "mvim", "vimdiff"),
        frozenset({"-c", "--cmd"}),
    ),
    "emacs": frozenset({"--eval", "-eval", "--execute"}),
    "guile": frozenset({"-c"}),
    "racket": frozenset({"-e", "--eval"}),
    "elixir": frozenset({"-e", "--eval"}),
    "erl": frozenset({"-eval"}),
    "groovy": frozenset({"-e"}),
    "scala": frozenset({"-e"}),
    "r": frozenset({"-e"}),
    "gdb": frozenset({"-ex", "--eval-command", "-iex", "--init-eval-command"}),
    "lldb": frozenset({"-o", "--one-line", "-O", "--one-line-before-file"}),
}
_VIMS = frozenset({"vim", "nvim", "vi", "ex", "view", "gvim", "mvim", "vimdiff"})
#: sqlite3's dot-commands that may run a command, by any start of their names, as sqlite3
#: takes them (``.shell``, ``.sh``, ``.system``, ``.once |<command>``, ``.output``,
#: ``.import`` and ``.read`` from ``|<command>``).
_SQLITE_RUNS = re.compile(r"(?<![\w/])\.(?:s[hy]|o|i|r)[a-z]*")


def _code_given(name: str, args: Sequence[str]) -> bool:
    """Whether a program of :data:`_CODE_OPTIONS` (``name``, a version taken off:
    ``ipython3``) is given, among ``args``, a command line whose text names a push, a ``gh``
    merge or a write to GitHub's API (:func:`_rough`)."""
    versioned = _VERSIONED.fullmatch(name)
    program = versioned.group(1) if versioned is not None and name not in _CODE_OPTIONS else name
    options = _CODE_OPTIONS.get(program)
    if options is None:
        return False
    for at, word in enumerate(args):
        option, attached, value = word.partition("=")
        if option in options:
            given = value if attached else (args[at + 1] if at + 1 < len(args) else "")
        elif program in _VIMS and word.startswith("+"):
            given = word[1:]
        else:
            continue
        if _rough_code(given):
            return True
    return False


#: ``git``'s subcommands' options whose value is a command a shell runs: ``rebase -x``, the
#: filters of ``filter-branch``, ``difftool -x``, ``send-email``'s ``--to-cmd``, and the
#: program a fetch, a clone or a push runs for its other side (``--upload-pack``).
_GIT_RUNS: Mapping[str, tuple[str, frozenset[str]]] = {
    "rebase": ("x", frozenset({"--exec"})),
    "filter-branch": (
        "",
        frozenset(
            {
                *("--env-filter", "--tree-filter", "--index-filter", "--parent-filter"),
                *("--msg-filter", "--commit-filter", "--tag-name-filter"),
            }
        ),
    ),
    "difftool": ("x", frozenset({"--extcmd"})),
    "send-email": ("", frozenset({"--to-cmd", "--cc-cmd", "--header-cmd"})),
    "fetch": ("", frozenset({"--upload-pack"})),
    "pull": ("", frozenset({"--upload-pack"})),
    "clone": ("u", frozenset({"--upload-pack"})),
    "ls-remote": ("", frozenset({"--upload-pack"})),
    "push": ("", frozenset({"--receive-pack", "--exec"})),
}


def _git_runs(args: Sequence[str]) -> list[tuple[str, list[str]]]:
    """The commands ``git``'s words ``args`` make it run: a shell's script (``rebase -x
    <script>``, ``submodule foreach <script…>``, :data:`_GIT_RUNS`), or a command's words
    (``bisect run <command…>``), each as ``(script, [])`` or ``("", words)``."""
    at = 0
    while at < len(args) and args[at].startswith("-"):
        at += 2 if args[at].partition("=")[0] in _GIT_VALUED and "=" not in args[at] else 1
    sub, rest = (args[at], list(args[at + 1 :])) if at < len(args) else ("", [])
    if sub == "submodule":
        plain = [word for word in rest if not word.startswith("-")]
        if plain[:1] == ["foreach"]:
            after = rest[rest.index("foreach") + 1 :]
            words = [word for word in after if word not in {"--recursive", "-q", "--quiet"}]
            return [(" ".join(words), [])]
        return []
    if sub == "bisect" and rest[:1] == ["run"] and len(rest) > 1:
        return [("", rest[1:])]
    letters, long = _GIT_RUNS.get(sub, ("", frozenset()))
    if not letters and not long:
        return []
    scripts: list[tuple[str, list[str]]] = []
    for at, word in enumerate(rest):
        option, attached, value = word.partition("=")
        if option in long:
            following = rest[at + 1] if at + 1 < len(rest) else ""
            scripts.append((value if attached else following, []))
        elif letters and word.startswith("-") and not word.startswith("--"):
            for n, letter in enumerate(word[1:], 1):
                if letter in letters:
                    given = word[n + 1 :] or (rest[at + 1] if at + 1 < len(rest) else "")
                    scripts.append((given, []))
                    break
    return scripts


def _launched(args: Sequence[str], *, stdin: bool = False) -> Iterable[list[str]]:
    """The commands a program rlx does not model may run from its own words (``uv run git push
    -f``, ``poetry run``, ``npx``, ``docker exec <c>``): its words from each ``git`` or ``gh``
    on, from each shell handed a ``-c`` script or a file, and from each interpreter handed
    code, a file or a module (``uv run python3 -c …``); where something feeds the launcher's
    ``stdin`` (a pipe, a here-document: :func:`_feeding`), which it hands on, from each shell
    or interpreter that reads it too (``docker exec -i c sh``, ``uv run python -``). No
    launcher's options are listed here: the command behind one is found by its own name
    (:func:`_program`)."""
    for at, word in enumerate(args):
        name = _program(word)
        if (
            name in _GIT_OR_GH
            or name in _CODE_OPTIONS
            or (
                name in _SHELLS
                and (
                    stdin
                    or any(
                        script is not None or file is not None
                        for script, _, file in _shell_readings(name, args[at + 1 :])
                    )
                )
            )
            or (
                (interpreter := _interpreter(name)) is not None
                and (stdin or _interpreter_code(interpreter, args[at + 1 :]) != ([], None))
            )
        ):
            yield list(args[at:])


def _feeding(words: Sequence[str]) -> list[str]:
    """The here-documents' and here-strings' redirections of a command's ``words``
    (``<<EOF``, ``<<< text``): what its stdin reads, which a launcher or ``ssh`` hands on to
    the command it runs, for :func:`_command` to give that command's reading."""
    fed: list[str] = []
    for at, word in enumerate(words):
        if word == "<<<":
            fed += words[at : at + 2]
        elif word.startswith("<<") and (at == 0 or words[at - 1] != "<<<"):
            fed.append(word)
    return fed


def _program(word: str) -> str:
    """The program ``word`` names, as rlx compares names: its last path part (after a ``/`` or
    a ``\\``), in lower case, without ``.exe`` (``/usr/bin/GIT``, ``C:\\Git\\cmd\\git.exe``:
    ``git``). macOS's and Windows's file systems find a program by its name in any case
    (``/usr/bin/GIT`` runs git); where a name in another case is another program, the most it
    costs is an ask. A program's own words (git's ``push``) keep their case: git refuses
    ``PUSH``."""
    return ntpath.basename(word).lower().removesuffix(".exe")


#: Programs that run another language's code given among their words, by the options that
#: give it, the other short options that take a value (a module, a library, a folder), and
#: the long options that give it: Python's ``-c``, Perl's ``-e``/``-E``, Ruby's, Lua's,
#: AppleScript's (``osascript``) and R's ``-e``, Node's and Bun's ``-e``/``-p``/``--eval``,
#: PHP's ``-r``.
_INTERPRETERS: Mapping[str, tuple[str, str, frozenset[str]]] = {
    "python": ("c", "WXm", frozenset()),
    "pypy": ("c", "WXm", frozenset()),
    "perl": ("eE", "", frozenset()),
    "ruby": ("e", "rI", frozenset()),
    "lua": ("e", "l", frozenset()),
    "osascript": ("e", "l", frozenset()),
    "rscript": ("e", "", frozenset()),
    "node": ("ep", "r", frozenset({"--eval", "--print"})),
    "nodejs": ("ep", "r", frozenset({"--eval", "--print"})),
    "bun": ("ep", "r", frozenset({"--eval", "--print"})),
    "php": ("r", "cdf", frozenset()),
}
#: Windows's command shells, and Deno (``deno eval <code>``), read by words of their own.
_OWN_WORDS = frozenset({"pwsh", "powershell", "cmd", "deno"})
#: An interpreter's name with its version (``python3.12``, ``perl5``, ``lua5.4``).
_VERSIONED = re.compile(r"([a-z]+?)[0-9][0-9.]*")


def _interpreter(name: str) -> str | None:
    """The interpreter ``name`` (:func:`_program`'s) is (:data:`_INTERPRETERS`,
    :data:`_OWN_WORDS`), its version taken off (``python3`` is ``python``); None for none."""
    if name in _INTERPRETERS or name in _OWN_WORDS:
        return name
    versioned = _VERSIONED.fullmatch(name)
    if versioned is not None and versioned.group(1) in _INTERPRETERS:
        return versioned.group(1)
    return None


def _interpreted(
    interpreter: str,
    args: Sequence[str],
    found: _Reading,
    depth: int,
    fed: str,
    own: str = "",
    written: frozenset[str] = frozenset(),
) -> None:
    """Another language's code, which rlx does not read as that language: asked about
    (:data:`UNREAD`) where its text names a push, a ``gh`` merge or a write to GitHub's API
    (:func:`_rough`), given among the interpreter's words (``python3 -c``, ``perl -e``,
    ``osascript -e``), ``fed`` on its stdin by a here-document, a here-string or a pipe
    (``python3 - <<EOF``: every body of its script's, for all rlx knows which it reads; a
    pipe's: the words of the commands before it), or in a file the same script writes
    (``written``) where the text of its commands that may write one (``own``) names one.
    PowerShell's ``-Command`` (and ``-EncodedCommand``, decoded) and cmd's ``/c`` are a
    shell's command, read as a script; one that does not decode is asked about."""
    codes, operand = _interpreter_code(interpreter, args)
    if interpreter in {"pwsh", "powershell", "cmd"}:
        for command in codes:
            inner = _Reading(found)
            _scan(command, inner, depth + 1)
            found.update(inner)
            if not inner and _rough(command):
                found.add(UNREAD)  # its own syntax, around a push: asked
        if operand == _UNDECODED:
            found.add(UNREAD)  # an encoded command that does not decode: never read
        return
    if any(_rough_code(code) for code in codes):
        found.add(UNREAD)  # another language's code that names a push, a merge or the API
    elif not codes and (operand is None or operand in _STDIN_FILES) and _rough_code(fed):
        found.add(UNREAD)  # its code on stdin: a here-document, a here-string, a pipe
    elif not codes and operand and _file_named(operand) in written and _rough_code(own):
        found.add(UNREAD)  # a file the same command writes, by text that names a push


#: PowerShell's options that give its command, each by any prefix PowerShell takes of it.
_PWSH_COMMAND = ("-command", "-c")
_PWSH_ENCODED = ("-encodedcommand", "-ec", "-e")
#: What :func:`_interpreter_code` says of an encoded command that does not decode.
_UNDECODED = "\0undecoded"


def _interpreter_code(interpreter: str, args: Sequence[str]) -> tuple[list[str], str | None]:
    """The code ``interpreter`` (:func:`_interpreter`'s) is given among its words ``args``,
    and the first word it takes as no option (a file it runs, ``-`` for stdin; ``""`` where a
    module or its code runs instead, None for none). Windows's shells: ``cmd``'s command after
    ``/c``, ``/k`` or ``/r``; PowerShell's after ``-Command`` (or a prefix of it), or
    ``-EncodedCommand``'s base64 decoded as PowerShell does (UTF-16LE; :data:`_UNDECODED` for
    one that does not decode)."""
    if interpreter in {"pwsh", "powershell", "cmd"}:
        for at, word in enumerate(args):
            lowered = word.lower()
            if interpreter == "cmd":
                if lowered in {"/c", "/k", "/r"}:
                    return [" ".join(args[at + 1 :])], ""
                continue
            if lowered.startswith("-c") and any(full.startswith(lowered) for full in _PWSH_COMMAND):
                return [" ".join(args[at + 1 :])], ""
            if lowered.startswith("-e") and any(full.startswith(lowered) for full in _PWSH_ENCODED):
                import base64

                try:
                    return [base64.b64decode(args[at + 1], validate=True).decode("utf-16-le")], ""
                except (IndexError, ValueError):  # binascii.Error, UnicodeDecodeError
                    return [], _UNDECODED
        return [], None
    if interpreter == "deno":
        plain = [word for word in args if not word.startswith("-")]
        return (plain[1:2], "") if plain[:1] == ["eval"] and len(plain) > 1 else ([], None)
    letters, valued, long = _INTERPRETERS[interpreter]
    options, operands = _options(args, letters + valued, long, intersperse=False)
    codes = [value for option, value in options if option[1:] in letters or option in long]
    if codes or any(option == "-m" for option, _ in options):
        return codes, ""
    return codes, operands[0] if operands else None


def _unwrapped(words: list[str]) -> tuple[list[str], bool]:
    """``words`` without ``NAME=value`` prefixes, redirections, the reserved words a command
    follows (``then``, ``do``) and the wrappers before the command they run (``env A=1 nohup
    git push``); and whether ``xargs`` was one of them."""
    words = _without_redirections(words)
    xargs = False
    while words:
        if _ASSIGNMENT.match(words[0]) or words[0] in _LEADING_RESERVED:
            words = words[1:]
            continue
        name = _program(words[0])
        valued = _WRAPPERS.get(name)
        if valued is None:
            return words, xargs
        if name == "env":
            words = _env_split(words)
        xargs = xargs or name == "xargs"
        at, plain_taken = 1, name not in _WRAPPER_ARG
        while at < len(words):
            word = words[at]
            if word == "--":
                at += 1
                break
            if word.startswith("-") and len(word) > 1:
                at += 2 if word in valued else 1
                continue
            if _ASSIGNMENT.match(word):
                at += 1
                continue
            if not plain_taken:
                plain_taken, at = True, at + 1
                continue
            break
        words = words[at:]
    return words, xargs


#: ``env``'s short options that take a value: the rest of their word, or the next one.
_ENV_VALUED = frozenset("uCPa")


def _env_split(words: list[str]) -> list[str]:
    """``env``'s words with each string it splits itself put in as the words it makes of it:
    ``-S '<words>'``, ``-S'<words>'``, ``--split-string=<words>`` (or any prefix, as env takes
    one), and ``-S`` last among its short options (``-iS``). ``env -S 'git push' -f`` runs
    ``git push -f``, and the string may hold env's own options and assignments first."""
    at = 1
    while at < len(words) and words[at].startswith("-") and words[at] not in {"-", "--"}:
        word = words[at]
        if word.startswith("--"):
            option, attached, value = word.partition("=")
            if "split-string".startswith(option[2:]):
                string = value if attached else "".join(words[at + 1 : at + 2])
                words = [*words[:at], *_env_words(string), *words[at + (1 if attached else 2) :]]
                continue
            at += 1 if attached or option not in _WRAPPERS["env"] else 2
            continue
        for n, letter in enumerate(word[1:], 1):
            if letter == "S":
                string = word[n + 1 :] or "".join(words[at + 1 : at + 2])
                before = [word[:n]] if n > 1 else []
                after = words[at + (1 if word[n + 1 :] else 2) :]
                words = [*words[:at], *before, *_env_words(string), *after]
                at += len(before)
                break
            if letter in _ENV_VALUED:
                at += 1 if word[n + 1 :] else 2
                break
        else:
            at += 1
    return words


def _env_words(string: str) -> list[str]:
    """``string`` as ``env -S`` splits it: at blanks outside quotes, ``\\_`` a blank too; at
    every blank where its quotes do not pair (env runs nothing of that one)."""
    string = string.replace("\\_", " ")
    try:
        return shlex.split(string)
    except ValueError:
        return string.split()


def _redirection(word: str) -> bool:
    """Whether ``word`` is a redirection's operator (``>``, ``2>&``, ``<<<``, ``&>>``, ``>|``,
    ``<&-``): ``<``, ``>`` and ``&`` up to its first ``<`` or ``>``, then those and ``|``, a
    ``-`` last. Read once, in a line, where a pattern of it took the square of a long word's
    length."""
    body = word.removesuffix("-")
    if not body or not set(body) <= _REDIRECTION_CHARS:
        return False
    first = next((at for at, char in enumerate(body) if char in "<>"), None)
    return first is not None and "|" not in body[:first]


_REDIRECTION_CHARS = frozenset("<>&|")


def _without_redirections(words: list[str]) -> list[str]:
    """``words`` without each redirection and its target (``2>/dev/null``, ``> out``, ``<<EOF``):
    one before the command names no program."""
    kept: list[str] = []
    at = 0
    while at < len(words):
        word = words[at]
        if _redirection(word):
            at += 2
        elif word.isdigit() and at + 1 < len(words) and _redirection(words[at + 1]):
            at += 3
        else:
            kept.append(word)
            at += 1
    return kept


#: A shell's long options that take the next word as their value (bash's).
_SHELL_VALUED_LONG = frozenset({"--rcfile", "--init-file"})


def _shell_readings(name: str, args: Sequence[str]) -> list[tuple[str | None, bool, str | None]]:
    """Each way the shell ``name`` may read its words ``args`` (:func:`_shell_args`): its own
    way where rlx knows it (:data:`_NEXT_WORD_SHELLS`, :data:`_REST_OF_WORD_SHELLS`), else
    both, for :func:`_command` to read each and ask where either finds anything."""
    if name in _NEXT_WORD_SHELLS:
        rules: tuple[bool, ...] = (False,)
    elif name in _REST_OF_WORD_SHELLS:
        rules = (True,)
    else:
        rules = (False, True)
    readings: list[tuple[str | None, bool, str | None]] = []
    for rest_of_word in rules:
        reading = _shell_args(args, rest_of_word=rest_of_word)
        if reading not in readings:
            readings.append(reading)
    return readings


def _shell_args(
    args: Sequence[str], *, rest_of_word: bool = False
) -> tuple[str | None, bool, str | None]:
    """Where a shell run with ``args`` reads its script: ``(script, False, None)`` for ``-c``,
    ``(None, True, None)`` from stdin (no ``-c`` and no file named, ``-s``, ``-`` or a name of
    stdin's: :data:`_STDIN_FILES`), ``(None, False, file)`` from a file. ``-c`` is a flag,
    alone or among others (``-ec``, ``-lc``), and the script is the first word after the
    options, wherever the ``-c`` stood among them (``-c -e '…'``, ``-c -- '…'``). Each ``o``
    or ``O`` among a word's flags takes the next word as its value (``-o pipefail``, ``-eou
    pipefail``, ``+O extglob``); or, ``rest_of_word`` (zsh's and ksh's way), the first takes
    the rest of its own word where any follows it (``-oerrexit``), the letters after it its
    value, no flags, else the next word unless that is an option. fish's ``--command`` takes
    its own."""
    command = stdin = False
    at = 0
    while at < len(args):
        word = args[at]
        at += 1
        if word in {"--", "-"}:
            stdin = stdin or word == "-"
            break
        if word.startswith("--"):
            option, attached, value = word.partition("=")
            if option in {"--command", "--commands"}:  # fish's, Nushell's
                given = value if attached else (args[at] if at < len(args) else None)
                return given, False, None
            at += 1 if option in _SHELL_VALUED_LONG and not attached else 0
            continue
        if word[:1] in {"-", "+"} and len(word) > 1:
            letters = word[1:]
            valued = next((n for n, letter in enumerate(letters) if letter in "oO"), None)
            if rest_of_word and valued is not None:
                flags = letters[:valued]
                # The next word where it ends the word, but not an option (ksh lists its
                # options for `-o -c '…'`, then runs the script)
                following = args[at] if at < len(args) else ""
                taken = valued == len(letters) - 1 and following[:1] not in {"-", "+"}
                at += 1 if taken else 0
            else:
                flags = letters
                at += letters.count("o") + letters.count("O")
            command = command or "c" in flags
            stdin = stdin or "s" in flags
            continue
        at -= 1
        break
    operand = args[at] if at < len(args) else None
    if command:
        return operand, False, None
    if stdin or operand is None or operand in _STDIN_FILES:
        return None, True, None
    return None, False, operand


def _options(
    args: Sequence[str],
    valued: str,
    valued_long: frozenset[str] = frozenset(),
    *,
    intersperse: bool = True,
    held_by: list[int] | None = None,
) -> tuple[list[tuple[str, str]], list[str]]:
    """``args`` as a program's options, each with its value (``""`` for a flag), and its other
    words. Short options may share a word (``-sX DELETE``): the first of them that takes a
    value (one of ``valued``'s letters) takes the rest of the word, after an ``=`` if one
    leads it (``-XDELETE``, ``-X=DELETE``), or else the next word. A long one in
    ``valued_long`` takes its ``=`` part or the next word. After ``--`` every word is no
    option, and from the first such word on too where options are not interspersed (POSIX
    ``getopt``: ``ssh <host> <command…>``). ``held_by`` gets, for each option, where in
    ``args`` the word that holds its value is (its own word, for a flag)."""
    options: list[tuple[str, str]] = []
    operands: list[str] = []
    held = held_by if held_by is not None else []
    at = 0
    while at < len(args):
        word = args[at]
        at += 1
        if word == "--":
            operands += args[at:]
            break
        if word.startswith("--"):
            option, attached, value = word.partition("=")
            held.append(at - 1)
            if not attached and option in valued_long and at < len(args):
                value, held[-1], at = args[at], at, at + 1
            options.append((option, value))
            continue
        if word.startswith("-") and len(word) > 1:
            for n, letter in enumerate(word[1:], 1):
                held.append(at - 1)
                if letter in valued:
                    value = word[n + 1 :]
                    if not value and at < len(args):
                        value, held[-1], at = args[at], at, at + 1
                    options.append(("-" + letter, value.removeprefix("=")))
                    break
                options.append(("-" + letter, ""))
            continue
        operands.append(word)
        if not intersperse:
            operands += args[at:]
            break
    return options, operands


def _option_value(args: Sequence[str], letter: str, *long: str) -> str | None:
    """The value of ``-<letter>`` (alone, last of a word's flags, or with its value in the
    word: ``-c <x>``, ``-lc <x>``, ``-c<x>``) or of one of the ``long`` options (``--call
    <x>``, ``--call=<x>``) in ``args``, the last given; None for none."""
    value: str | None = None
    for at, word in enumerate(args):
        if word == "--":
            break
        following = args[at + 1] if at + 1 < len(args) else None
        if word.startswith("--"):
            option, attached, attached_value = word.partition("=")
            if option in long:
                value = attached_value if attached else following
        elif word.startswith("-") and letter in word[1:]:
            value = word[word.index(letter, 1) + 1 :] or following
    return value


#: ssh's short options that take a value (OpenSSH's ``getopt`` string).
_SSH_VALUED = "BbcDEeFIiJLlmOoPpQRSWw"
#: ssh's settings (``-o <name>=<command>``) that name a command it runs: here, in the user's
#: shell (``ProxyCommand``, ``LocalCommand``, ``KnownHostsCommand``), or on the remote host.
_SSH_COMMANDS = frozenset({"proxycommand", "localcommand", "knownhostscommand", "remotecommand"})
#: tmux's commands that type keys into a pane or run a shell command, and their short options
#: that take a value: the rest of their words is keys typed, or a shell's command.
_TMUX_RUNS: Mapping[str, str] = {
    "send-keys": "ctN",
    "send": "ctN",
    "run-shell": "cdt",
    "run": "cdt",
    "new-window": "ceFnt",
    "neww": "ceFnt",
    "split-window": "celtF",
    "splitw": "celtF",
    "new-session": "cefFnstxy",
    "new": "cefFnstxy",
    "respawn-pane": "cet",
    "respawnp": "cet",
    "respawn-window": "cet",
    "respawnw": "cet",
}


#: scp's and sftp's short options that take a value (OpenSSH's ``getopt`` strings, both).
_SCP_VALUED = "BDFJPRSXbcilos"
#: rsync's short options that take a value, and its long ones that take the next word.
_RSYNC_VALUED = "eBfMT"
_RSYNC_VALUED_LONG = frozenset({"--rsh", "--rsync-path", "--filter", "--exclude", "--include"})


def _ssh_settings(options: Sequence[tuple[str, str]], found: _Reading, depth: int) -> None:
    """ssh's ``-o <name>=<command>`` settings among ``options`` that name a command it runs
    (:data:`_SSH_COMMANDS`), each read as a script; scp's and sftp's alike."""
    for option, value in options:
        key, _, command = value.strip().partition("=" if "=" in value else " ")
        if option == "-o" and key.strip().lower() in _SSH_COMMANDS:
            _scan(command.strip(), found, depth + 1)  # a command ssh runs (here, mostly)


def _tmux(args: Sequence[str], found: _Reading, depth: int) -> None:
    """tmux's ``send-keys`` (keys typed into a pane, a shell's there for all rlx knows) and its
    commands that run a shell command (``new-window``, ``split-window``, ``run-shell``…): their
    words read as a script (``tmux send-keys '<command>' Enter``)."""
    for at, word in enumerate(args):
        valued = _TMUX_RUNS.get(word)
        if valued is not None:
            _, operands = _options(args[at + 1 :], valued, intersperse=False)
            if operands:
                _scan(" ".join(operands), found, depth + 1)
            return


def _gh_alias(args: Sequence[str]) -> str | None:
    """What ``gh alias set <name> <expansion>`` makes a later ``gh <name>`` run, as a script:
    ``gh <expansion>``, or the expansion itself where it is a shell's (``!…``, ``--shell``).
    One from stdin (``-``) and ``gh alias import`` (a file's, or stdin's) are ``$``: only the
    shell knows them."""
    plain = [word for word in args if not word.startswith("-") or word == "-"]
    if plain[:2] == ["alias", "import"]:
        return "gh $ALIASES"
    if plain[:2] != ["alias", "set"] or len(plain) < 4:
        return None
    expansion = plain[3]
    if expansion == "-":
        return "gh $ALIAS"
    if expansion.startswith("!"):
        return expansion[1:]
    shell = any(word in {"-s", "--shell"} for word in args)
    return expansion if shell else "gh " + expansion


def _git(args: Sequence[str], found: set[str]) -> None:
    """``git``'s words: its own options, then a ``push`` (or ``send-pack``), or a setting that
    makes a later push a rewrite. Each brace list (``{-f,origin,main}``) is expanded as the
    shell expands it, and where one stands in the words of a push or a setting, it is
    :data:`UNREAD` too: read as the shell may read it, and asked about."""
    braced = any(_brace(word) is not None for word in args)
    args = _expanded(args, found)
    at = 0
    while at < len(args) and args[at].startswith("-"):
        option, _, attached = args[at].partition("=")
        if option in {"-c", "--config-env"}:
            setting = attached or (args[at + 1] if at + 1 < len(args) else "")
            if _setting_runs(setting):
                found.add(UNREAD)  # an alias, a remote's push spec, a command a setting runs
        at += 2 if args[at] in _GIT_VALUED else 1
    if at < len(args) and _unknowable(args[at]):
        found.add(UNREAD)  # `git $CMD …`: a push, for all rlx knows
        return
    sub = args[at] if at < len(args) else ""
    if braced and sub in {"push", "send-pack", "config", "remote"}:
        found.add(UNREAD)  # a brace list in a push's or a setting's words: asked
    if sub in {"config", "remote"} and _sets_push(sub, args[at + 1 :]):
        found.add(UNREAD)  # a setting that makes a later plain push a rewrite
        return
    if sub == "config" and any(_rough(word) for word in args[at + 1 :]):
        found.add(UNREAD)  # a command a setting runs (core.pager, core.sshCommand), a push
        return
    if sub == "clone" and any(_setting_runs(setting) for setting in _clone_settings(args[at:])):
        found.add(UNREAD)  # `clone -c core.sshCommand=…`: a command it runs, around a push
    if sub not in {"push", "send-pack"}:  # send-pack: push's plumbing, its flags alike
        return
    plain: list[str] = []
    rest = list(args[at + 1 :])
    at = 0
    while at < len(rest):
        word = rest[at]
        at += 1
        if word == "--":
            plain += rest[at:]
            break
        if word.startswith("--"):
            option = word.split("=", 1)[0]
            does = _push_long(word)
            found.update(does)
            if not does and option in _PUSH_VALUED and "=" not in word:
                at += 1
            continue
        if word.startswith("-") and len(word) > 1:
            letters = word[1:]
            for n, letter in enumerate(letters):
                if letter == "f":
                    found.add(FORCE)
                elif letter == "d":
                    found.add(DELETE)
                elif letter == "o":
                    if n == len(letters) - 1:
                        at += 1  # its value is the next word
                    break
            continue
        plain.append(word)
    for refspec in plain:
        if _unknowable(refspec):
            found.add(UNREAD)  # a variable or a substitution: any refspec, for all rlx knows
        if refspec.startswith("+"):
            found.add(FORCE)
        elif refspec.startswith(":") and len(refspec) > 1:
            found.add(DELETE)


def _flag_value(args: Sequence[str], flag: str) -> str | None:
    """The word after ``flag`` in ``args`` (``flock /tmp/l -c '<script>'``), or None."""
    for at, word in enumerate(args[:-1]):
        if word == flag:
            return args[at + 1]
    return None


def _http(name: str, args: Sequence[str], found: set[str]) -> None:
    """A request to GitHub's API through an HTTP client: ``curl -X DELETE …/git/refs/…``, a
    ``PATCH`` there with ``force``, a ``PUT`` on ``…/pulls/<n>/merge``, a GraphQL mutation;
    a GraphQL body from a file, and a method only the shell knows on a path some method
    rewrites (``curl -X "$M" …/git/refs/…``), unread. Its options are read as the client reads
    them, short ones in a word together too (``curl -sX DELETE``, ``-sXDELETE``), and its URLs
    in any case (``https://API.GITHUB.COM/…``: a host is one in any case)."""
    client = name.removesuffix(".exe")
    short = _HTTP_SHORT_VALUED.get(client, _HTTPIE_SHORT_VALUED)
    options, operands = _options(args, short, _HTTP_VALUED_LONG)
    said = " ".join(args)
    method: str | None = None
    for option, value in options:
        if option in {"--request", "--method"} or (option == "-X" and client == "curl"):
            method = value.upper()
    httpie = client not in _HTTP_SHORT_VALUED
    for at, word in enumerate(operands):
        if word.upper() in _HTTP_METHODS:  # httpie's and xh's method word
            method = word.upper()
        elif httpie and at == 0 and len(operands) > 1 and _unknowable(word):
            method = word  # its method, or its URL: only the shell knows which
    uploaded = any(option in {"-T", "--upload-file"} for option, _ in options)
    body = any(
        option.startswith(_HTTP_BODY) or (client == "curl" and option in {"-d", "-F"})
        for option, _ in options
    ) or (httpie and any(_HTTPIE_DATA.match(word) for word in operands[1:]))
    sent = method or ("PUT" if uploaded else "POST" if body else "GET")
    if client == "curl" and any(option in {"-K", "--config"} for option, _ in options):
        found.add(UNREAD)  # its URL, method and body may be in a file rlx never reads
    globbed = client == "curl" and not any(option in {"-g", "--globoff"} for option, _ in options)
    if globbed and sent != "GET" and any(_globs(word) for word in operands):
        found.add(UNREAD_URL)  # a write to the URLs curl makes of a `{…}` set or a `[…]` range
    if sent != "GET" and any(_variable_url(word) for word in operands):
        found.add(UNREAD_URL)  # a write to a URL only the shell knows: GitHub's, for all rlx knows
        return
    low = _api_path(said)
    paths = [_api_path(word) for word in args]
    if not _API_NAMED.search(low):
        return
    if method is not None and _unknowable(method) and _rewritable(paths):
        found.add(UNREAD)  # a method only the shell knows, on a path a method rewrites
    if any(_REPO_PATH.search(word) for word in paths) and method == "DELETE":
        found.add(REPO_DELETE)
    if any(_MERGES_PATH.search(word) for word in paths) and sent == "POST":
        found.add(BRANCH_MERGE)
    if "graphql" in low:
        _graphql(said, found)
        if re.search(
            r"(?:^|\s)(?:-d|--data\S*|--json|-T|--upload-file|-F)\s*@|--post-file|--body-file",
            said,
        ):
            found.add(UNREAD)  # the query in a file (or stdin) rlx never reads
        bodies = [
            value
            for option, value in options
            if option.startswith(_HTTP_BODY) or (client == "curl" and option in {"-d", "-F"})
        ] + [word.split(":=", 1)[1] for word in operands if ":=" in word]
        fields = [word for word in operands[1:] if httpie and _HTTPIE_DATA.match(word)]
        if any(_unknowable(field) for field in fields):
            found.add(UNREAD)  # a query from a variable or a substitution: never read
        for sent_body in bodies:
            if _unknowable(sent_body):
                found.add(UNREAD)  # a query from a variable or a substitution: never read
                continue
            strings = _json_strings(sent_body)
            if strings is not None:
                _graphql(strings, found)  # its JSON as GitHub decodes it: `\u006dutation`
            elif "\\" in sent_body:
                found.add(UNREAD)  # escapes in a body that is no JSON rlx can decode
        items = any(_HTTPIE_DATA.match(word) for word in operands[1:])
        if httpie and not items and not {"--ignore-stdin", "-I"} & set(args):
            found.add(UNREAD)  # httpie sends its stdin as the body: a file, a pipe
    if "git/refs/" in low and method == "DELETE":
        found.add(DELETE)
    elif "git/refs/" in low and method == "PATCH" and ("force" in low or "@" in said):
        found.add(FORCE)
    elif sent == "PUT" and re.search(r"pulls/[^/\s]+/merge\b", low):
        found.add(MERGE)


#: The methods that write.
_HTTP_METHODS = frozenset({"DELETE", "PATCH", "PUT", "POST"})
#: Each client's short options that take a value, read on its manual: curl's (``-X`` its
#: method, ``-d`` its body…) and wget's (``-O`` its file; its ``-X`` is a list of folders, its
#: method only ``--method``). httpie's and xh's are :data:`_HTTPIE_SHORT_VALUED`.
_HTTP_SHORT_VALUED: Mapping[str, str] = {
    "curl": "AbcCdDeEFHKmoPQrtTuUwxXyYz",
    "wget": "aABDeiIlOoPQRtTUwX",
}
_HTTPIE_SHORT_VALUED = "aAop"
#: Long options of ``curl``, ``wget`` and ``http``/``xh`` that take the next word as their
#: value (a header, a body, a file, a user): none of them is the URL.
_HTTP_VALUED_LONG = frozenset(
    {
        *("--output", "--output-document", "--header", "--data", "--data-raw", "--json"),
        *("--data-binary", "--data-urlencode", "--data-ascii", "--user", "--user-agent"),
        *("--referer", "--cookie", "--cookie-jar", "--upload-file", "--form", "--form-string"),
        *("--write-out", "--request", "--method", "--config", "--cert", "--key", "--cacert"),
        *("--max-time", "--connect-timeout", "--range", "--proxy", "--post-data", "--post-file"),
        *("--body-data", "--body-file", "--auth", "--auth-type", "--session", "--verify"),
        "--print",
    }
)
#: Long options that send a body, by their start (``--data-raw``, ``--post-file``): a
#: ``POST``; and curl's ``-d`` and ``-F``.
_HTTP_BODY = ("--data", "--json", "--form", "--post-", "--body-")
#: httpie's and xh's request items that send a body: ``field=value``, ``field:=json``,
#: ``field@file`` (``name==value`` is a query, ``Name:value`` a header).
_HTTPIE_DATA = re.compile(r"^[^=:@]+(?:=(?!=)|:=|@)")


#: A URL's IPv6 host (``http://[::1]:8750/``): curl reads its brackets as no range.
_IPV6_HOST = re.compile(r"//\[[0-9A-Fa-f.]*:[0-9A-Fa-f:.]*(?:%[\w.~-]+)?\]")


def _globs(url: str) -> bool:
    """Whether curl expands ``url`` into several (a ``{…}`` set, a ``[…]`` range), its IPv6
    host aside."""
    return "{" in url or "[" in _IPV6_HOST.sub("//", url, count=1)


#: GitHub's route to a repository by its id (``repositories/<id>``), the same as
#: ``repos/<owner>/<repo>`` for every path under it.
_REPOSITORY_ID = re.compile(r"(^|/)repositories/[^/\s?#]+")


def _api_path(text: str) -> str:
    """``text`` (a URL, a path or a command's words) as GitHub routes it, for rlx to read: its
    percent-escapes decoded once (``ref%73`` is ``refs``, ``%6Derge`` is ``merge``), in lower
    case, its dot segments taken out as curl takes them (``git/./refs``, ``git/x/../refs``:
    :func:`_without_dot_segments`), and ``repositories/<id>`` as ``repos/<owner>/<repo>``."""
    from urllib.parse import unquote  # off the hot path: only where a command names an API

    decoded = unquote(text).lower()
    if "/." in decoded:
        decoded = _NON_BLANK.sub(lambda word: _without_dot_segments(word.group()), decoded)
    return _REPOSITORY_ID.sub(r"\1repos/_/_", decoded)


_NON_BLANK = re.compile(r"\S+")


def _without_dot_segments(url: str) -> str:
    """``url`` with its path's ``.`` and ``..`` segments taken out, as RFC 3986 says and curl
    does before it sends it: in one pass, a ``..`` dropping the segment before it (never the
    host's)."""
    if "/." not in url:
        return url
    cut = min((at for at in (url.find("?"), url.find("#")) if at >= 0), default=len(url))
    path, tail = url[:cut], url[cut:]
    scheme, sep, rest = path.partition("://")
    head = ""
    if sep:
        host, slash, path = rest.partition("/")
        head = scheme + sep + host + slash
    kept: list[str] = []
    parts = path.split("/")
    for at, part in enumerate(parts):
        if part in {".", ".."}:
            if part == ".." and kept:
                kept.pop()
            if at == len(parts) - 1:
                kept.append("")  # `…/r/.` is `…/r/`
            continue
        kept.append(part)
    return head + "/".join(kept) + tail


def _json_strings(text: str) -> str | None:
    """Every string in ``text`` read as JSON (its keys and values, escapes decoded: what
    GitHub reads of a request's body), one a line; None where it is no JSON."""
    try:
        data: Any = json.loads(text)
    except ValueError:
        return None
    strings: list[str] = []
    pending = [data]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            strings.append(item)
        elif isinstance(item, dict):
            pending += [*item.keys(), *item.values()]
        elif isinstance(item, list):
            pending += item
    return "\n".join(strings)


def _rewritable(words: Sequence[str]) -> bool:
    """Whether any of ``words`` is a path one of the API's methods rewrites or deletes: a ref,
    a repository, its merges, a pull request's merge."""
    return any(
        "git/refs/" in word
        or _REPO_PATH.search(word) is not None
        or _MERGES_PATH.search(word) is not None
        or re.search(r"pulls/[^/\s]+/merge\b", word) is not None
        for word in words
    )


def _variable_url(word: str) -> bool:
    """Whether ``word``, a URL where it stands, is one only the shell knows: it starts with a
    variable or a substitution (``"$API/git/refs/heads/main"``), or its host does
    (``https://$HOST/repos/…``)."""
    if word.startswith(("$", "`")):
        return True
    scheme, sep, rest = word.partition("://")
    return bool(sep) and _unknowable(rest.split("/", 1)[0]) and scheme.isalpha()


def _graphql(said: str, found: set[str]) -> None:
    """What a GraphQL request's text does: a PR merged (``mergePullRequest``,
    ``enablePullRequestAutoMerge``), a ref deleted or forced (``deleteRef``, ``updateRef`` with
    ``force``), a repository deleted (``deleteRepository``), branches merged (``mergeBranch``)."""
    if _GRAPHQL_MERGE.search(said):
        found.add(MERGE)
    if _GRAPHQL_DELETE.search(said):
        found.add(DELETE)
    if _GRAPHQL_UPDATE.search(said) and "force" in said.lower():
        found.add(FORCE)
    if _GRAPHQL_REPO_DELETE.search(said):
        found.add(REPO_DELETE)
    if _GRAPHQL_BRANCH_MERGE.search(said):
        found.add(BRANCH_MERGE)


def _unknowable(word: str) -> bool:
    """Whether ``word`` is only known once the shell expands it: a ``$VAR``, a ``$(…)``."""
    return "$" in word or "`" in word


def _sets_push(sub: str, args: Sequence[str]) -> bool:
    """Whether ``git config …``/``git remote …`` sets what makes a later plain ``git push``
    rewrite or delete: an alias that pushes, a remote's push refspecs or mirror, a remote
    added ``--mirror`` (push)."""
    plain = [word for word in args if not word.startswith("-")]
    if sub == "remote":
        return plain[:1] == ["add"] and any(word in {"--mirror", "--mirror=push"} for word in args)
    for at, word in enumerate(plain):
        if _rewrites_push(word) and at + 1 < len(plain):  # a key, and a value set for it
            key = word.lower()
            return not key.startswith("alias.") or any("push" in w for w in plain[at + 1 :])
    return False


_GIT_CONFIG_ENV = re.compile(
    r"(GIT_CONFIG_PARAMETERS|GIT_CONFIG_KEY_\d+|GIT_CONFIG_VALUE_\d+)=(.*)", re.DOTALL
)
#: The environment's settings whose value is a command git (or the pager, editor or ssh it
#: starts) runs: through a shell, or as a program with its words.
_COMMAND_ENV = re.compile(
    r"(?:GIT_SSH_COMMAND|GIT_SSH|GIT_PROXY_COMMAND|GIT_ASKPASS|SSH_ASKPASS|GIT_EDITOR"
    r"|GIT_SEQUENCE_EDITOR|EDITOR|VISUAL|GIT_PAGER|PAGER|MANPAGER|GIT_EXTERNAL_DIFF"
    r"|LESSOPEN|LESSCLOSE)=(.*)",
    re.DOTALL,
)
_PARAMETER_PUSH = re.compile(r"alias\.|remote\.[^=\s']*\.(?:push|mirror)\b", re.IGNORECASE)


def _sets_git_config(word: str) -> bool:
    """Whether ``word`` is an assignment that hands git a setting as ``-c`` would
    (``GIT_CONFIG_PARAMETERS``, ``GIT_CONFIG_KEY_<n>``) that could make a push a rewrite."""
    match = _GIT_CONFIG_ENV.fullmatch(word)
    if match is None:
        return False
    if match.group(1) == "GIT_CONFIG_PARAMETERS":
        return _PARAMETER_PUSH.search(match.group(2)) is not None or _rough(match.group(2))
    if match.group(1).startswith("GIT_CONFIG_VALUE_"):
        return _rough(match.group(2))  # a command a setting runs (core.pager), around a push
    return _rewrites_push(match.group(2))


def _setting_runs(setting: str) -> bool:
    """Whether a ``git -c <key>=<value>`` setting is an alias or a remote's push spec that makes
    a push a rewrite (:func:`_rewrites_push`), or a command it runs (``core.sshCommand``,
    ``core.pager``) whose text names a push, a ``gh`` merge or a write to GitHub's API."""
    return _rewrites_push(setting) or _rough(setting.partition("=")[2])


def _clone_settings(args: Sequence[str]) -> list[str]:
    """The settings ``git clone``'s words ``args`` give the new repository (``-c <k>=<v>``,
    ``--config <k>=<v>``, ``--config=<k>=<v>``, ``-c<k>=<v>``)."""
    settings: list[str] = []
    for at, word in enumerate(args):
        following = args[at + 1] if at + 1 < len(args) else ""
        if word in {"-c", "--config"}:
            settings.append(following)
        elif word.startswith("--config="):
            settings.append(word.partition("=")[2])
        elif word.startswith("-c") and not word.startswith("--"):
            settings.append(word[2:])
    return settings


def _rewrites_push(setting: str) -> bool:
    """Whether a ``git -c <key>=<value>`` setting could make a plain push rewrite or delete:
    an alias, a remote's push refspecs, a remote set to mirror."""
    key = setting.split("=", 1)[0].lower()
    return key.startswith("alias.") or (
        key.startswith("remote.") and key.endswith((".push", ".mirror"))
    )


#: ``gh``'s short options that take a value (``-X``, ``-f``, ``-R``, a body, a comment…), and
#: its long ones.
_GH_VALUED = "fFXRHqtpbcn"
_GH_VALUED_LONG = frozenset(
    {
        *("--field", "--raw-field", "--input", "--repo", "--header", "--jq", "--template"),
        *("--hostname", "--preview", "--cache", "--method", "--body", "--title", "--subject"),
        *("--comment", "--notes"),
    }
)
#: ``gh``'s options whose value is text of the person's (a field, a query, a template, a
#: body, a title, a comment): a GraphQL query, a JSON body or a jq filter there holds braces
#: and commas that are no brace list the shell expands, as they stand in quotes.
_GH_TEXT = frozenset(
    {
        *("-f", "-F", "--field", "--raw-field", "-q", "--jq", "-t", "--template", "-H"),
        *("--header", "-b", "--body", "--title", "--subject", "-c", "--comment", "-n"),
        "--notes",
    }
)


def _gh(args: Sequence[str], found: set[str]) -> None:
    """``gh``'s words (:func:`_gh_words`), and where a brace list (``{merge,view}``) stands in
    them, their words as the shell expands it too, and :data:`UNREAD` where it stands in a
    word other than one of :data:`_GH_TEXT`'s values: a brace list in the words that say what
    ``gh`` does is asked about, as in ``git``'s."""
    _gh_words(args, found)
    braced = [at for at, word in enumerate(args) if _brace(word) is not None]
    if not braced:
        return
    held: list[int] = []
    options, _ = _options(args, _GH_VALUED, _GH_VALUED_LONG, held_by=held)
    texts = {held[n] for n, (option, _) in enumerate(options) if option in _GH_TEXT}
    if any(at not in texts for at in braced):
        found.add(UNREAD)  # a brace list in the words that say what gh does: asked
    _gh_words(_expanded(args, found), found)


def _gh_words(args: Sequence[str], found: set[str]) -> None:
    """``gh``'s words: its options as its flag parser reads them, short ones in a word together
    too (``-iX DELETE``, ``-X=DELETE``), and a method only the shell knows (``-X "$M"``) on a
    path a method rewrites, unread. An API path is read in any case (``…/GIT/REFS/…``)."""
    options, plain = _options(args, _GH_VALUED, _GH_VALUED_LONG)
    fields = [
        value for option, value in options if option in {"-f", "-F", "--field", "--raw-field"}
    ]
    from_file = any(option == "--input" for option, _ in options)
    method: str | None = None
    for option, value in options:
        if option in {"-X", "--method"}:
            method = value.upper()
    if plain[:1] != ["api"] and any(_unknowable(word) for word in plain[:2]):
        found.add(UNREAD)  # `gh $SUB …`, `gh pr $ACTION`: a merge, for all rlx knows
    elif plain[:2] == ["pr", "merge"]:
        found.add(MERGE)
    elif (plain[:2] == ["release", "delete"] and "--cleanup-tag" in args) or (
        plain[:2] == ["pr", "close"] and _deletes_branch(args)
    ):
        found.add(DELETE)
    elif plain[:2] == ["repo", "sync"] and _forced(args):
        found.add(FORCE)  # resets the destination's branch to the source's: its own commits go
    elif plain[:2] == ["repo", "delete"]:
        found.add(REPO_DELETE)
    elif plain[:1] == ["api"] and len(plain) > 1:
        endpoint = plain[1]
        path = _api_path(endpoint)
        said = "\n".join(fields)
        # gh api's own default: POST when it sends fields or a body, else GET
        sent = method or ("POST" if fields or from_file else "GET")
        if _GRAPHQL_ENDPOINT.search(path):
            if from_file or any(
                field.startswith("query=") and field[6:7] in {"$", "@", "`"} for field in fields
            ):
                found.add(UNREAD)  # a query from a file, stdin or a variable: never read
            _graphql(said, found)
        elif method == "DELETE" and _REPO_PATH.search(path):
            found.add(REPO_DELETE)
        elif sent == "POST" and _MERGES_PATH.search(path):
            found.add(BRANCH_MERGE)
        elif method == "DELETE" and "git/refs/" in path:
            found.add(DELETE)
        elif method == "PATCH" and "git/refs/" in path:
            if from_file or any(field.lower().startswith("force") for field in fields):
                found.add(FORCE)  # a ref moved by force; without it GitHub moves it forward only
        elif method == "PUT" and re.search(r"pulls/[^/]+/merge\b", path):
            found.add(MERGE)
        elif method in {"DELETE", "PATCH", "PUT"} and _unknowable(endpoint):
            found.add(UNREAD)  # a rewrite of an endpoint rlx cannot read
        elif (
            method is not None
            and _unknowable(method)
            and (_rewritable([path]) or _unknowable(endpoint))
        ):
            found.add(UNREAD)  # a method only the shell knows, on a path a method rewrites


def _forced(args: Sequence[str]) -> bool:
    """Whether ``gh repo sync``'s words hold ``--force`` (``--force=false`` is none): it then
    hard-resets the destination's branch to the source's, a force push in all but name."""
    for word in args:
        option, attached, value = word.partition("=")
        if option == "--force" and not (attached and value.lower() in {"false", "f", "0"}):
            return True
    return False


def _deletes_branch(args: Sequence[str]) -> bool:
    """Whether ``gh pr close``'s words hold ``--delete-branch``, which deletes the pull
    request's branch on the remote too: by its name, or ``-d``, alone or among its other short
    flags (``-dc <comment>``; after ``-c``, ``-r`` or ``-R`` a word's letters are a value)."""
    for word in args:
        option, _, value = word.partition("=")
        if option == "--delete-branch":
            if value.lower() not in {"false", "f", "0"}:
                return True
        elif word.startswith("-") and not word.startswith("--"):
            for letter in word[1:]:
                if letter == "d":
                    return True
                if letter in "crR=":
                    break
    return False


# ---- the session and the home -----------------------------------------------------------

_SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
#: What :func:`session_modes` records for an agent whose wire journal it could not read: its
#: mode unknown, which :func:`decide` refuses, never Always Ask.
UNREADABLE = "unreadable"
MODE_NAMES: Mapping[str, str] = {
    "manual": "Always Ask",
    "yolo": "Ask When Needed (--yolo)",
    "auto": "Never Ask (--auto)",
}


def session_modes(home: Path, session_id: str) -> dict[str, str] | None:
    """Each agent's mode by the ``permission.set_mode`` lines of ``session_id``'s wire journals
    under ``home`` (``sessions/<workdir>/<id>/agents/<agent>/wire.jsonl``), by agent id: ``{}``
    for a session that recorded none (Always Ask), ``None`` for no such session. Its last,
    but Never Ask (``auto``), once recorded, holds: rlx cannot be sure a later line that
    loosens it is Kimi Code's. Across journals (every workdir folder's, every agent
    folder's), Never Ask in any of them holds for its agent, whatever another says, and two
    that record another mode each for one agent are :data:`UNREADABLE` (:func:`_agreed`): a
    journal added beside Kimi Code's loosens nothing.

    It fails closed: only ``manual``, ``yolo`` and ``auto`` (:data:`MODE_NAMES`) are a mode.
    :data:`UNREADABLE` (its mode unknown, never Always Ask) is what it records for a session
    whose agents' folder it cannot list or that has no agent folder, an agent folder with no
    journal it can read (none, a dangling link, one it cannot open), a ``permission.set_mode``
    line cut short with none whole after it, a mode by any other name (one a later Kimi
    Code may add), and anything whose reading raises, whatever it raises."""
    if not _SESSION_ID.fullmatch(session_id):
        return None
    try:
        sessions = sorted((home / "sessions").glob(f"*/{session_id}"))
    except Exception:
        return {session_id: UNREADABLE}
    if not sessions:
        return None
    modes: dict[str, str] = {}
    for session in sessions:
        try:
            agents = sorted(entry for entry in (session / "agents").iterdir() if entry.is_dir())
        except Exception:
            agents = []
        if not agents:  # a folder it cannot list, or no agent: no journal it could read
            modes[f"{session.name}/agents"] = UNREADABLE
        for agent in agents:
            for key, mode in _journal_modes(agent).items():
                modes[key] = _agreed(modes.get(key), mode)
    return modes


def _agreed(was: str | None, mode: str) -> str:
    """One agent's mode by two journals, ``was`` (None for none yet) and ``mode``: Never Ask
    where either records it; the mode where both agree; else :data:`UNREADABLE`, as rlx
    cannot tell which is Kimi Code's."""
    if was is None or was == mode:
        return mode
    if "auto" in {was, mode}:
        return "auto"
    return UNREADABLE


def _journal_modes(agent: Path) -> dict[str, str]:
    """The modes ``agent``'s ``wire.jsonl`` sets, by agent id: the last, but Never Ask once set
    (:func:`session_modes`). :data:`UNREADABLE` whole where reading it raises anything."""
    modes: dict[str, str] = {}
    cut = False  # the last line that names permission.set_mode is no whole record
    try:
        from aisquare.core import regular_files  # the standard library's weight

        opened = regular_files.open_regular(agent / "wire.jsonl")  # a pipe: refused, not waited on
        with io.TextIOWrapper(opened, encoding="utf-8", errors="replace") as lines:
            for line in lines:
                if "permission.set_mode" not in line:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    cut = True
                    continue
                if not isinstance(record, dict) or record.get("type") != "permission.set_mode":
                    continue
                mode, who = record.get("mode"), record.get("agentId")
                known = mode if isinstance(mode, str) and mode in MODE_NAMES else UNREADABLE
                key = str(who) if who else agent.name
                if modes.get(key) != "auto":  # Never Ask holds: no later line loosens it
                    modes[key] = known
                cut = False
    except Exception:  # none, a dangling link, one it cannot open, or a line it cannot read
        return {agent.name: UNREADABLE}
    if cut and modes.get(agent.name) != "auto":
        modes[agent.name] = UNREADABLE
    return modes


def rule_missing(home: Path) -> str | None:
    """Why ``home``'s ``config.toml`` would not make Kimi Code ask about :data:`MARK`, or
    ``None`` where its ``[[permission.rules]]`` hold :data:`ASK_RULE` and Kimi Code reads them
    (a section it cannot validate is ignored whole). A file whose reading raises anything
    cannot be read: rlx cannot be sure of it."""
    path = home / "config.toml"
    try:
        from aisquare.core import regular_files  # the standard library's weight

        data = tomllib.loads(regular_files.read_regular_text(path))  # a pipe: refused at once
        return _rules_missing(path, data)
    except FileNotFoundError:
        return f"{path} does not exist"
    except Exception as exc:  # no TOML, or more than its parser takes
        return f"{path} cannot be read ({str(exc) or type(exc).__name__})"


def _rules_missing(path: Path, data: Mapping[str, Any]) -> str | None:
    """:func:`rule_missing`'s answer for ``path``'s settings, ``data``."""
    permission = data.get("permission")
    rules = permission.get("rules") if isinstance(permission, dict) else None
    if not isinstance(rules, list):
        return f"{path} has no [[permission.rules]]"
    for rule in rules:
        why = _invalid_rule(rule)
        if why is not None:
            return f"Kimi Code ignores {path}'s [permission] whole: a rule {why}"
    if not any(is_ask_rule(rule) for rule in rules):
        return f"{path}'s [[permission.rules]] do not hold rlx's ask rule"
    return None


def is_ask_rule(rule: object) -> bool:
    """Whether ``rule`` (one ``[[permission.rules]]`` table) is :data:`ASK_RULE`'s: its
    decision, pattern and scope, whatever its reason says."""
    return (
        isinstance(rule, dict)
        and rule.get("decision") == "ask"
        and rule.get("pattern") == ASK_PATTERN
        and rule.get("scope", "user") == "user"
    )


def _invalid_rule(rule: object) -> str | None:
    """What makes Kimi Code's schema refuse ``rule`` (``permissionRuleSchema.ts``), or None."""
    if not isinstance(rule, dict):
        return "is not a table"
    if rule.get("decision") not in ("allow", "deny", "ask"):  # by ==: it may be a list
        return f"has decision {_shown(rule.get('decision'))}"
    scope = rule.get("scope", "user")
    if scope not in ("turn-override", "session-runtime", "project", "user"):
        return f"has scope {_shown(scope)}"
    pattern = rule.get("pattern")
    if not isinstance(pattern, str) or not pattern.strip():
        return "has no pattern"
    stripped = pattern.strip()
    if "(" in stripped and (not stripped.endswith(")") or stripped.index("(") == 0):
        return f"has pattern {_shown(pattern)}"
    if "reason" in rule and not isinstance(rule["reason"], str):
        return "has a reason that is no string"
    return None


#: The longest value a refusal shows as it is (:func:`_shown`).
_SHOWN = 80


def _shown(value: object) -> str:
    """``value`` as a refusal names it: as Python writes it, or, past :data:`_SHOWN`
    characters or where it cannot be written (a number too long to convert, a value nested
    too deep), by its type alone."""
    try:
        written = repr(value)
    except Exception:
        written = ""
    if written and len(written) <= _SHOWN:
        return written
    return f"a value of type {type(value).__name__}"


# ---- the hook ---------------------------------------------------------------------------


def shell_unknown(environ: Mapping[str, str], platform: str) -> str | None:
    """Why the shell Kimi Code runs a Bash command in may be no POSIX shell, where :data:`MARK`
    is no no-op: on Windows, a ``KIMI_SHELL_PATH`` that names no ``bash`` or ``sh`` (Kimi
    Code runs it with ``-c`` as it would Git Bash, unchecked). ``None`` where it is one:
    elsewhere Kimi Code reads no ``KIMI_SHELL_PATH``, and runs bash or ``/bin/sh``."""
    if platform != "win32":
        return None
    named = environ.get("KIMI_SHELL_PATH", "").strip()
    program = re.split(r"[\\/]", named)[-1].lower().removesuffix(".exe")
    if not named or program in {"bash", "sh"}:
        return None
    return (
        f"Kimi Code runs its Bash commands in KIMI_SHELL_PATH's {named!r} here, which rlx "
        "cannot tell is a POSIX shell, where its ask is sure to come first"
    )


def decide(
    payload: Mapping[str, Any],
    home: Path | None,
    *,
    environ: Mapping[str, str] | None = None,
    platform: str = sys.platform,
) -> dict[str, Any] | None:
    """Kimi Code's ``PreToolUse`` reply for ``payload``: ``None`` to let it run as it is, else
    ``{"hookSpecificOutput": …}`` with the command marked to be asked about, or refused.
    ``environ`` and ``platform`` are the hook's (:func:`shell_unknown`, :func:`read_only`).
    A file-writing tool (:data:`WRITE_TOOLS`) is refused in a read-only agent, whatever its
    mode, and let through in any other."""
    environ = os.environ if environ is None else environ
    tool = payload.get("tool_name")
    if tool in WRITE_TOOLS:
        return _refuse_write(str(tool)) if read_only(environ) else None
    if tool != "Bash":
        return None
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    command = tool_input.get("command")
    if not isinstance(command, str) or not command.strip():
        return None
    found = findings(command)
    if not found:
        return None
    what = " and ".join(found)
    if home is None:
        return _refuse(what, "rlx's hook was not told which Kimi Code home it runs for")
    session = payload.get("session_id")
    modes = session_modes(home, session) if isinstance(session, str) else None
    if modes is None:
        return _refuse(
            what,
            f"rlx could not find session {session!r} under {home / 'sessions'}, so it cannot "
            "tell which permission mode it runs in, nor whether anyone would answer",
        )
    if UNREADABLE in modes.values():
        return _refuse(
            what,
            f"rlx could not be sure of session {session!r}'s permission mode under "
            f"{home / 'sessions'} (a folder or wire journal it could not open, a line cut "
            "short, or a mode it does not know), so it cannot tell whether anyone would answer",
        )
    if "auto" in modes.values():
        return _refuse(
            what,
            f"this Kimi Code session runs in {MODE_NAMES['auto']}, where Kimi Code approves "
            "every ask itself and nobody answers. Ask the person to run it, or to start the "
            "agent in Ask When Needed or Always Ask",
        )
    missing = rule_missing(home)
    if missing is not None:
        from aisquare.core import program  # the standard library's weight: kept off the hot path

        return _refuse(
            what,
            f"Kimi Code would not ask: {missing}"
            + program.shell_advice(
                f"; `{program.words('agents', 'connect', 'kimi')}` writes the rule"
            ),
        )
    unknown = shell_unknown(environ, platform)
    if unknown is not None:
        return _refuse(what, unknown)
    if command.startswith(MARK):
        return None  # marked already: the rule asks
    marked = f"{MARK}, {what} &&\n{command}"
    return {"hookSpecificOutput": {"updatedInput": {**tool_input, "command": marked}}}


def read_only(environ: Mapping[str, str]) -> bool:
    """Whether the agent this hook runs for was started read-only (:data:`READ_ONLY_ENV`):
    any value but none and ``0``, so one rlx did not write still keeps its files unwritten."""
    return environ.get(READ_ONLY_ENV, "").strip() not in ("", "0")


def _refuse_write(tool: str) -> dict[str, Any]:
    reason = (
        f"Not run. rlx started this agent read-only, so its {tool} tool changes no file. "
        "Say what you would change, in your reply or in a note on the board, and leave the "
        "change to a person or to an agent that may write."
    )
    return {
        "hookSpecificOutput": {
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def _refuse(what: str, why: str) -> dict[str, Any]:
    """A refusal that says what rlx asks about, why nobody can be asked, and what to do
    instead, for each cause in ``what`` that is the command's own: a command it could not
    read, a URL only the shell knows, a command too long to read in time."""
    reason = f"Not run. rlx asks a person before {what}, and {why}."
    if UNREAD in what:
        reason += (
            " A push or gh command written plainly (a literal remote and branch, no $variable "
            "or $(...), no if/for/while around it) runs unasked when it is none of these."
        )
    if UNREAD_URL in what:
        reason += (
            " Write the URL out in the command, with no $variable or $(...) in it: a request "
            "to a URL written out runs unasked when it rewrites nothing on GitHub."
        )
    if TOO_LONG in what:
        reason += (
            f" rlx reads a command of up to {MAX_COMMAND:,} characters, in a few seconds: run "
            "this one as shorter commands, one at a time, or put long text in a file first."
        )
    return {
        "hookSpecificOutput": {
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


#: Seconds after its start at which the hook refuses the call (:data:`TOO_LONG`) and exits,
#: whatever it is doing (:func:`main`): past :data:`READ_SECONDS` and the journals' reading on
#: a loaded machine, and a third of Kimi Code's :data:`TIMEOUT`, past which it lets the call
#: through unasked.
WATCHDOG_SECONDS = 20.0


def _watchdog(seconds: float, replying: threading.Lock) -> threading.Timer:
    """A timer that, ``seconds`` from now, refuses the call (:data:`TOO_LONG`) and ends the
    process, unless the hook holds ``replying`` by then, which it takes to reply itself. A
    thread of its own runs it between any two steps of Python's, on every OS (``os._exit``):
    the reading's regular expressions are linear, so none holds it off for long."""

    def refuse() -> None:
        if not replying.acquire(blocking=False):
            return  # the hook is replying: its own reply stands
        try:
            reply = _refuse(
                TOO_LONG, f"its reading did not end within {seconds:g} seconds on this machine"
            )
            sys.stdout.write(json.dumps(reply, ensure_ascii=True) + "\n")
            sys.stdout.flush()
        finally:
            os._exit(0)

    timer = threading.Timer(seconds, refuse)
    timer.daemon = True
    timer.start()
    return timer


def main(argv: Sequence[str]) -> int:
    """``aisquare hook kimi-asks [--config-dir <home>]``: the payload on stdin, the reply on
    stdout. Exits 0 always: where it cannot make its reply, it refuses what may matter
    (:func:`_unmade`), a payload it cannot read, and a reply it cannot write out. At
    :data:`WATCHDOG_SECONDS` it refuses, whatever it is doing (:func:`_watchdog`)."""
    replying = threading.Lock()
    timer = _watchdog(WATCHDOG_SECONDS, replying)
    try:
        return _main(argv, replying)
    finally:
        replying.acquire(blocking=False)  # however it ended, the watchdog says nothing after
        timer.cancel()


def _home_named(argv: Sequence[str]) -> Path | None:
    """The Kimi Code home ``--config-dir`` names, or ``None``."""
    home: Path | None = None
    args = list(argv)
    for at, word in enumerate(args):
        if word == "--config-dir" and at + 1 < len(args):
            home = Path(args[at + 1]).expanduser()
        elif word.startswith("--config-dir="):
            home = Path(word.split("=", 1)[1]).expanduser()
    return home


def _unmade(payload: Mapping[str, Any], why: str) -> dict[str, Any] | None:
    """The reply to a call whose own reply raised (``why``), from the call alone, with no file
    read: a command :func:`findings` finds anything in, or that names ``git`` or ``gh`` at all
    (:data:`_MENTIONS`), is refused, as is a read-only agent's file-writing tool; any other
    runs. It asks the command Kimi Code would run, never the payload's own text, where JSON
    spells it another way. A call it cannot tell that of is refused too."""
    try:
        tool = payload.get("tool_name")
        if tool in WRITE_TOOLS:
            return _refuse_write(str(tool)) if read_only(os.environ) else None
        tool_input = payload.get("tool_input")
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
        if tool != "Bash" or not isinstance(command, str):
            return None  # nothing Kimi Code would run in a shell
        found = findings(command) or ((UNREAD,) if _MENTIONS.search(command) else ())
    except Exception:
        found = (UNREAD,)
    return _refuse(" and ".join(found), why) if found else None


def _main(argv: Sequence[str], replying: threading.Lock) -> int:
    try:
        # ASCII alone, escapes for the rest: a Windows pipe in its ANSI code page takes it
        # whole, where a command's ``東京`` would raise, and a hook that fails is let through.
        reply = _reply(argv)
        said = "" if reply is None else json.dumps(reply, ensure_ascii=True) + "\n"
    except Exception as exc:  # a reply it cannot make or write out: one that echoes nothing
        why = f"rlx's hook could not make its reply ({type(exc).__name__})"
        said = json.dumps(_refuse(UNREAD, why), ensure_ascii=True) + "\n"
    replying.acquire()  # held to the end: the watchdog's refusal comes first, or never
    if said:
        sys.stdout.write(said)
        sys.stdout.flush()
    return 0


def _reply(argv: Sequence[str]) -> dict[str, Any] | None:
    """:func:`_main`'s reply to the call on stdin: :func:`decide`'s, else :func:`_unmade`'s, or
    a refusal of a call it cannot read."""
    reply: dict[str, Any] | None
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8", errors="replace"))
        if not isinstance(payload, dict):
            raise ValueError("it is no JSON object")
    except Exception as exc:  # what Kimi Code would run, rlx cannot tell
        said = f"{type(exc).__name__}: {exc}"
        reply = _refuse(UNREAD, f"rlx's hook could not read the call Kimi Code sent it ({said})")
    else:
        try:
            reply = decide(payload, _home_named(argv))
        except Exception as exc:
            reply = _unmade(payload, f"rlx's hook failed ({type(exc).__name__}: {exc})")
    return reply
