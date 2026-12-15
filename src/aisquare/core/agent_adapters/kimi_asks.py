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
and ``( )`` groups, in ``sh -c``/``bash -c``, ``eval``, ``$(…)`` and backticks, behind
``NAME=value`` prefixes and ``env``/``command``/``sudo``/``setsid``-like wrappers, in the
string ``env -S`` splits, in ``find -exec``, ``flock``, ``script -c`` and ``parallel``, behind
a launcher it does not model (``uv run git push -f``: :func:`_launched`), ``git -C
<dir>``/``-c k=v``, combined short flags (``-uf``). A here-document's body is taken out of its
command's words, as a shell takes it, and read as a script of its own (:func:`_joined`). It
is no shell, and no sandbox: it reads the command Kimi Code hands it, and a push hidden from
that text (in a script file the command runs, an alias set in a file) is not seen. It FAILS
CLOSED where it cannot know:

- a ``git push`` word it cannot know (a ``$VAR``, a ``$(…)``); code only the shell has
  (``$CMD``, ``eval $CMD``, ``bash -c "$CMD"``, ``source <(…)``) where the text names a push or
  a ``gh`` merge; an alias or remote push spec set by ``git -c``, ``GIT_CONFIG_*``, ``git
  config`` or ``git remote add --mirror``; ``xargs`` feeding ``git``/``gh`` or a shell; a
  shell reading its script from a pipe; a GraphQL query from a file or a variable; a write
  (``DELETE``, ``PATCH``, ``PUT``, ``POST``) through ``curl``, ``wget`` or ``http`` to a URL in a
  variable; text it cannot split; a script nested past :data:`_DEPTH` deep, whatever it holds;
  a command longer than :data:`MAX_COMMAND` (read by no regular expression: Kimi Code lets a
  hook that times out through) or nested past Python's stack; a hook that fails: each is
  :data:`UNREAD`, asked about;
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
- in Never Ask, where nobody answers, it refuses the call and says why;
- where it cannot read the session's mode (no such session, or a wire journal it cannot
  open: :data:`UNREADABLE`, never taken as Always Ask) or the home's rule, it refuses too, and
  says which: an ask nobody would see is no ask;
- where the shell Kimi Code runs it in may be no POSIX shell, it refuses (:func:`shell_unknown`):
  the mark is a no-op only in one.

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

The session's mode is the last ``permission.set_mode`` its agents' wire journals record
(Kimi Code journals each mode it commits: its flags', its config's, a ``/auto`` mid-session);
a session with none runs Always Ask (``permissionModeKey``'s default).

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
import json
import os
import re
import shlex
import sys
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

_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "ash", "fish"})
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
    "watch": frozenset({"-n", "--interval", "-d"}),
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
#: ``git`` and ``gh`` by their program's name, git's dashed push too.
_GIT_OR_GH = frozenset({"git", "git.exe", "git-push", "git-push.exe", "gh", "gh.exe"})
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
_GRAPHQL_MERGE = re.compile(r"\b(?:mergePullRequest|enablePullRequestAutoMerge)\b")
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
    r"|deleteRepository|mergeBranch|/merges\b|/merge-upstream\b"
)
#: A program named by a path under a variable (``"$VENV/bin/python"``): a path, as ``./bin/x``.
_VARIABLE_PATH = re.compile(r"\$\{?[A-Za-z_][A-Za-z0-9_]*\}?/[^$`]*")
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\[[^\]]*\])?\+?=")
_SUBSTITUTION = re.compile(r"\$\(((?:[^()]|\([^()]*\))*)\)|`([^`]*)`|<\(([^()]*)\)")
#: What :func:`_rough` asks of a text: ``git`` and after it ``push``; ``gh`` and after it a
#: word of a merge, a delete, a sync or the API.
_ROUGH_PAIRS = (
    (re.compile(r"\bgit\b"), re.compile(r"\bpush\b")),
    (re.compile(r"\bgh\b"), re.compile(r"\b(?:merge|delete|sync|api)\b")),
)
#: A hook that failed on a payload that names ``git`` or ``gh`` at all refuses it.
_MENTIONS = re.compile(r"\bgit\b|\bgh\b|git-push")
#: How deep it reads a script inside a script (``eval``, ``sh -c``, ``$(…)``, ``find -exec``):
#: past it, it reads no further and asks (:data:`UNREAD`), whatever the text holds.
_DEPTH = 6
#: The longest command it reads, in characters. Past it, it reads nothing, not even a regular
#: expression, and asks (:data:`UNREAD`): Kimi Code lets a hook that runs out of time
#: (:data:`TIMEOUT`) through unasked, and reading a long chain of commands costs more than its
#: length (``tests/test_kimi_asks.py`` times the worst shapes at this length). A commit or a
#: pull request with a long here-document is a few kilobytes.
MAX_COMMAND = 32_768


def findings(command: str) -> tuple[str, ...]:
    """What of :data:`FORCE`, :data:`DELETE`, :data:`MERGE` (or :data:`UNREAD`) ``command``
    would do, each once, in that order; ``()`` for none. A command longer than
    :data:`MAX_COMMAND`, or nested deeper than Python's stack takes, is :data:`UNREAD`: it
    fails closed rather than run out of time or raise, as a hook that fails or times out is let
    through."""
    if len(command) > MAX_COMMAND:
        return (UNREAD,)  # before any regular expression: too long to be sure of in time
    found: set[str] = set()
    try:
        _scan(command, found, 0)
    except RecursionError:
        found.add(UNREAD)  # nested past the stack: asked (fails closed)
    return tuple(
        what for what in (FORCE, DELETE, MERGE, REPO_DELETE, BRANCH_MERGE, UNREAD) if what in found
    )


def _scan(source: str, found: set[str], depth: int, body: bool = False) -> None:
    """Read ``source``, a script: its commands, and each here-document's body as a script of
    its own (``body``), which the program it feeds may run (``sh <<EOF``, ``ssh host <<EOF``)."""
    if depth > _DEPTH:
        found.add(UNREAD)  # a script that deep in scripts: asked, whatever it holds
        return
    source, bodies = _joined(source)
    said = "\n".join([source, *bodies])  # what a command's `_rough` is asked of: bodies too
    for text in bodies:
        _scan(text, found, depth + 1, body=True)
    for match in _SUBSTITUTION.finditer(source):
        inner = next(group for group in match.groups() if group is not None)
        _scan(inner, found, depth + 1)
    try:
        words = _split(source)
    except ValueError:
        if _rough(source):
            found.add(UNREAD)
        return
    for word in words:
        if _sets_git_config(word):
            found.add(UNREAD)  # GIT_CONFIG_* in the environment: as `git -c`, an alias or more
    for simple in _simple_commands(words):
        _command(simple, found, depth, said)
    if not found and (body or _unmodelled(words)) and _risky(words):
        found.add(UNREAD)  # syntax it does not model, around a risky word: asked (fails closed)


@functools.lru_cache(maxsize=16)
def _rough(text: str) -> bool:
    """Whether ``text`` names ``git`` and after it ``push``, or ``gh`` and after it ``merge``,
    ``delete``, ``sync`` or ``api``, anywhere (:data:`_ROUGH_PAIRS`): where it is no command
    rlx can read, asked about. Each pair in one pass: the first ``git`` comes before any later
    ``push`` that a ``git`` does. One pattern with ``.*`` between them backtracked, and asked of
    every simple command's text it cost the cube of a long chain's length (``gh;`` 800 times,
    2.4 KB: 4 s, the review of #993). Kept for the few texts a command reads it of."""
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
        if word == "push" or os.path.basename(word) in {"git-push", "git-push.exe"}:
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
        refs = refs or "git/refs" in word or _REPO_PATH.search(word) is not None
        rewrite = rewrite or word.upper().endswith(("DELETE", "PATCH"))
    return refs and rewrite


def _risky_push_word(word: str) -> bool:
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


_HEREDOC = re.compile(r"<<(-?)[ \t]*((?:'[^']*'|\"[^\"]*\"|\\.|[^\s;&|()<>'\"\\])+)")
"""A here-document's operator and its delimiter, quoted or not: ``<<EOF``, ``<<-EOF``,
``<< 'EOF'``, ``<<"EOF"``, ``<<\\EOF``."""


def _joined(source: str) -> tuple[str, list[str]]:
    """``source`` as a shell has it before it splits words, and its here-documents' bodies.

    Each backslash-newline is joined (outside single quotes: ``git push origin main \\<NL>
    --force`` is one command), and each comment dropped, a ``#`` that starts a word outside
    quotes, to the end of its line (one inside a word, ``feature#12``, is the word's). A
    comment's backslash joins nothing.

    Each here-document's body is taken out, the lines after its command's to its delimiter's
    (to the end where none closes it, as a shell reads it): a body is text its command reads,
    no words of the command. Left in, an apostrophe in one body paired with the next body's,
    and the commands between the two read as one quoted word.

    A ``$(…)`` is read as the commands it holds inside double quotes too, where the shell
    starts over: the body of ``-m "$(cat <<'EOF' … EOF)"`` is taken out as any other."""
    out: list[str] = []
    bodies: list[str] = []
    awaited: list[tuple[str, bool]] = []  # here-documents whose bodies start at the next line
    inside: list[str] = []  # each `"`, `$(` and `(` open here, the outermost first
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
        if source.startswith("$(", at):
            inside.append("$(")
            out.append("$(")
            at += 2
            continue
        if inside[-1:] == ['"']:
            if char == '"':
                inside.pop()
            out.append(char)
            at += 1
            continue
        if char == "'":  # to its closing quote, as it is; to the end where none closes it
            close = source.find("'", at + 1)
            close = end if close < 0 else close + 1
            out.append(source[at:close])
            at = close
            continue
        if char == "#" and (not out or out[-1][-1:] in " \t\r\n;&|()<>"):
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
        if char in '"(':
            inside.append(char)
        elif char == ")" and inside:
            inside.pop()
        out.append(char)
        at += 1
        if char == "\n" and awaited:
            for delimiter, tabs in awaited:
                text, at = _heredoc_body(source, at, delimiter, tabs)
                bodies.append(text)
            awaited.clear()
    return "".join(out), bodies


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
    current: list[str] = []
    for word in words:
        if _separates(word):
            if current:
                yield current
            current = []
        else:
            current.append(word)
    if current:
        yield current


def _command(words: list[str], found: set[str], depth: int, source: str) -> None:
    if depth > _DEPTH:
        found.add(UNREAD)  # `find -exec` in `find -exec` …: as deep as a script in a script
        return
    for at, word in enumerate(words[:-1]):
        if word == "<<<":  # a here-string: what the command reads, a shell's script
            _scan(words[at + 1], found, depth + 1)
    words, xargs = _unwrapped(words)
    if not words:
        return
    name = os.path.basename(words[0])
    rest = words[1:]
    rough = _rough(source)
    if _unknowable(words[0]) and not _VARIABLE_PATH.fullmatch(words[0]) and rough:
        found.add(UNREAD)  # `$CMD`, `` `echo git push -f` ``: code only the shell has
    if name in _SHELLS:
        script = _shell_script(rest)
        if script is not None:
            _scan(script, found, depth + 1)
            if (_unknowable(script) or xargs) and rough:
                found.add(UNREAD)  # `bash -c "$CMD"`, `xargs sh -c {}`: a script rlx never sees
        elif not any(not word.startswith(("-", "+")) for word in rest) and rough:
            found.add(UNREAD)  # a shell reading its script from stdin: a pipe, a heredoc
        return
    if name in {"source", "."} and rough and (not rest or _unknowable(rest[0]) or "<" in rest[0]):
        found.add(UNREAD)  # `source <(…)`, `. "$F"`: a script rlx never reads
    if xargs and name in _GIT_OR_GH:
        found.add(UNREAD)  # xargs adds words rlx never sees
    if name == "eval":
        _scan(" ".join(rest), found, depth + 1)
        if any(_unknowable(word) for word in rest) and rough:
            found.add(UNREAD)  # `eval $CMD`, `eval "$(printf …)"`: code only the shell has
        return
    if name == "script":
        script = _shell_script(rest)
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
        _http(rest, found)
        return
    if name in {"git", "git.exe"}:
        _git(rest, found)
    elif name in {"git-push", "git-push.exe"}:  # git's own dashed form (git-core/git-push)
        _git(["push", *rest], found)
    elif name in {"gh", "gh.exe"}:
        _gh(rest, found)
    elif name.startswith("$") and ("push" in rest or {"pr", "merge"} <= set(rest)):
        found.add(UNREAD)  # a program named by a variable: git or gh, for all rlx can tell
    elif name not in _TEXT_ONLY:
        for launched in _launched(rest):
            if xargs:
                found.add(UNREAD)  # xargs adds words rlx never sees
            _command(launched, found, depth + 1, source)


def _launched(args: Sequence[str]) -> Iterable[list[str]]:
    """The commands a program rlx does not model may run from its own words (``uv run git push
    -f``, ``poetry run``, ``npx``, ``docker exec <c>``): its words from each ``git`` or ``gh``
    on, and from each shell handed a ``-c`` script. No launcher's options are listed here:
    the command behind one is found by its own name."""
    for at, word in enumerate(args):
        name = os.path.basename(word)
        if name in _GIT_OR_GH or (name in _SHELLS and _shell_script(args[at + 1 :]) is not None):
            yield list(args[at:])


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
        name = os.path.basename(words[0])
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


_REDIRECTION = re.compile(r"[<>&]*[<>][<>&|]*-?")


def _without_redirections(words: list[str]) -> list[str]:
    """``words`` without each redirection and its target (``2>/dev/null``, ``> out``, ``<<EOF``):
    one before the command names no program."""
    kept: list[str] = []
    at = 0
    while at < len(words):
        word = words[at]
        if _REDIRECTION.fullmatch(word):
            at += 2
        elif word.isdigit() and at + 1 < len(words) and _REDIRECTION.fullmatch(words[at + 1]):
            at += 3
        else:
            kept.append(word)
            at += 1
    return kept


def _shell_script(args: Sequence[str]) -> str | None:
    """The script of ``sh -c '<script>'`` (``-c`` alone or among other letters: ``-ec``)."""
    at = 0
    while at < len(args):
        word = args[at]
        if word in {"-o", "+o", "-O", "+O"}:
            at += 2
            continue
        if word.startswith("-") and not word.startswith("--") and "c" in word[1:]:
            return args[at + 1] if at + 1 < len(args) else None
        if not word.startswith(("-", "+")):
            return None
        at += 1
    return None


def _git(args: Sequence[str], found: set[str]) -> None:
    at = 0
    while at < len(args) and args[at].startswith("-"):
        option, _, attached = args[at].partition("=")
        if option in {"-c", "--config-env"}:
            setting = attached or (args[at + 1] if at + 1 < len(args) else "")
            if _rewrites_push(setting):
                found.add(UNREAD)  # an alias could be a push; a remote's push spec a force
        at += 2 if args[at] in _GIT_VALUED else 1
    if at < len(args) and _unknowable(args[at]):
        found.add(UNREAD)  # `git $CMD …`: a push, for all rlx knows
        return
    sub = args[at] if at < len(args) else ""
    if sub in {"config", "remote"} and _sets_push(sub, args[at + 1 :]):
        found.add(UNREAD)  # a setting that makes a later plain push a rewrite
        return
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


def _http(args: Sequence[str], found: set[str]) -> None:
    """A request to GitHub's API through an HTTP client: ``curl -X DELETE …/git/refs/…``, a
    ``PATCH`` there with ``force``, a ``PUT`` on ``…/pulls/<n>/merge``, a GraphQL mutation;
    a GraphQL body from a file, unread."""
    said = " ".join(args)
    method: str | None = None
    for at, word in enumerate(args):
        if word in {"-X", "--request", "--method"} and at + 1 < len(args):
            method = args[at + 1].upper()
        elif word.startswith(("--request=", "--method=")):
            method = word.split("=", 1)[1].upper()
        elif word.startswith("-X") and len(word) > 2:
            method = word[2:].upper()
        elif word in {"DELETE", "PATCH", "PUT", "POST"}:  # httpie's and xh's method word
            method = word
    body = re.search(r"(?:^|\s)(?:-d|--data\S*|--json|-F|--form|--post-data|--post-file)\b", said)
    sent = method or ("POST" if body else "GET")
    if sent != "GET" and any(_variable_url(word) for word in _http_operands(args)):
        found.add(UNREAD)  # a write to a URL only the shell knows: GitHub's API, for all rlx knows
        return
    if not re.search(r"api\.github\.com|/api/v3/|/graphql\b", said):
        return
    if any(_REPO_PATH.search(word) for word in args) and method == "DELETE":
        found.add(REPO_DELETE)
    if any(_MERGES_PATH.search(word) for word in args) and sent == "POST":
        found.add(BRANCH_MERGE)
    if "graphql" in said:
        _graphql(said, found)
        if re.search(r"(?:^|\s)(?:-d|--data\S*|-T|--upload-file|-F)\s*@|--post-file", said):
            found.add(UNREAD)  # the query in a file rlx never reads
    if "git/refs/" in said and method == "DELETE":
        found.add(DELETE)
    elif "git/refs/" in said and method == "PATCH" and ("force" in said.lower() or "@" in said):
        found.add(FORCE)
    elif method == "PUT" and re.search(r"pulls/[^/\s]+/merge\b", said):
        found.add(MERGE)


#: Options of ``curl``, ``wget`` and ``http``/``xh`` that take the next word as their value
#: (a header, a body, a file, a user): none of them is the URL.
_HTTP_VALUED = frozenset(
    {
        *("-o", "--output", "-O", "--output-document", "-H", "--header", "-d", "--data"),
        *("--data-raw", "--data-binary", "--data-urlencode", "--data-ascii", "--json"),
        *("-u", "--user", "-A", "--user-agent", "-U", "-e", "--referer", "-b", "--cookie"),
        *("-c", "--cookie-jar", "-T", "--upload-file", "-F", "--form", "--form-string"),
        *("-w", "--write-out", "-X", "--request", "--method", "-K", "--config", "-E", "--cert"),
        *("--key", "--cacert", "-m", "--max-time", "--connect-timeout", "-r", "--range"),
        *("-x", "--proxy", "--post-data", "--post-file", "--body-data", "--body-file"),
        *("-a", "--auth", "--auth-type", "--session", "--verify", "--print", "-p"),
    }
)


def _http_operands(args: Sequence[str]) -> Iterable[str]:
    """The words of an HTTP client's command that may be its URL: none an option is, nor the
    value of one that takes a value (:data:`_HTTP_VALUED`)."""
    skip = False
    for word in args:
        if skip:
            skip = False
            continue
        if word.startswith("-"):
            skip = word in _HTTP_VALUED
            continue
        yield word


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


_GIT_CONFIG_ENV = re.compile(r"(GIT_CONFIG_PARAMETERS|GIT_CONFIG_KEY_\d+)=(.*)", re.DOTALL)
_PARAMETER_PUSH = re.compile(r"alias\.|remote\.[^=\s']*\.(?:push|mirror)\b", re.IGNORECASE)


def _sets_git_config(word: str) -> bool:
    """Whether ``word`` is an assignment that hands git a setting as ``-c`` would
    (``GIT_CONFIG_PARAMETERS``, ``GIT_CONFIG_KEY_<n>``) that could make a push a rewrite."""
    match = _GIT_CONFIG_ENV.fullmatch(word)
    if match is None:
        return False
    if match.group(1) == "GIT_CONFIG_PARAMETERS":
        return _PARAMETER_PUSH.search(match.group(2)) is not None
    return _rewrites_push(match.group(2))


def _rewrites_push(setting: str) -> bool:
    """Whether a ``git -c <key>=<value>`` setting could make a plain push rewrite or delete:
    an alias, a remote's push refspecs, a remote set to mirror."""
    key = setting.split("=", 1)[0].lower()
    return key.startswith("alias.") or (
        key.startswith("remote.") and key.endswith((".push", ".mirror"))
    )


def _gh(args: Sequence[str], found: set[str]) -> None:
    plain: list[str] = []
    fields: list[str] = []
    method: str | None = None
    from_file = False
    at = 0
    while at < len(args):
        word = args[at]
        at += 1
        if word in {"-f", "-F", "--field", "--raw-field"}:
            fields.append(args[at] if at < len(args) else "")
            at += 1
            continue
        if word.startswith(("--field=", "--raw-field=")):
            fields.append(word.split("=", 1)[1])
            continue
        if word[:2] in {"-f", "-F"} and len(word) > 2:
            fields.append(word[2:])
            continue
        if word == "--input" or word.startswith("--input="):
            from_file = True
            at += 0 if "=" in word else 1
            continue
        if word in {
            "-R",
            "--repo",
            "-H",
            "--header",
            "--jq",
            "-q",
            "--template",
            "-t",
            "--hostname",
            "-p",
            "--preview",
            "--cache",
        }:
            at += 1
            continue
        if word in {"-X", "--method"}:
            method = args[at].upper() if at < len(args) else None
            at += 1
            continue
        if word.startswith("--method="):
            method = word.split("=", 1)[1].upper()
            continue
        if word.startswith("-X") and len(word) > 2:
            method = word[2:].upper()
            continue
        if word.startswith("-"):
            continue
        plain.append(word)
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
        said = "\n".join(fields)
        # gh api's own default: POST when it sends fields or a body, else GET
        sent = method or ("POST" if fields or from_file else "GET")
        if _GRAPHQL_ENDPOINT.search(endpoint):
            if from_file or any(
                field.startswith("query=") and field[6:7] in {"$", "@", "`"} for field in fields
            ):
                found.add(UNREAD)  # a query from a file, stdin or a variable: never read
            _graphql(said, found)
        elif method == "DELETE" and _REPO_PATH.search(endpoint):
            found.add(REPO_DELETE)
        elif sent == "POST" and _MERGES_PATH.search(endpoint):
            found.add(BRANCH_MERGE)
        elif method == "DELETE" and "git/refs/" in endpoint:
            found.add(DELETE)
        elif method == "PATCH" and "git/refs/" in endpoint:
            if from_file or any(field.lower().startswith("force") for field in fields):
                found.add(FORCE)  # a ref moved by force; without it GitHub moves it forward only
        elif method == "PUT" and re.search(r"pulls/[^/]+/merge\b", endpoint):
            found.add(MERGE)
        elif method in {"DELETE", "PATCH", "PUT"} and _unknowable(endpoint):
            found.add(UNREAD)  # a rewrite of an endpoint rlx cannot read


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
    """Each agent's last ``permission.set_mode`` in ``session_id``'s wire journals under
    ``home`` (``sessions/<workdir>/<id>/agents/<agent>/wire.jsonl``), by agent id: ``{}``
    for a session that recorded none (Always Ask), ``None`` for no such session, and
    :data:`UNREADABLE` for an agent whose journal could not be read (its mode unknown)."""
    if not _SESSION_ID.fullmatch(session_id):
        return None
    sessions = sorted((home / "sessions").glob(f"*/{session_id}"))
    if not sessions:
        return None
    modes: dict[str, str] = {}
    for session in sessions:
        for wire in sorted(session.glob("agents/*/wire.jsonl")):
            try:
                with wire.open(encoding="utf-8", errors="replace") as lines:
                    for line in lines:
                        if "permission.set_mode" not in line:
                            continue
                        try:
                            record = json.loads(line)
                        except ValueError:
                            continue
                        if (
                            isinstance(record, dict)
                            and record.get("type") == "permission.set_mode"
                            and isinstance(record.get("mode"), str)
                        ):
                            agent = record.get("agentId")
                            modes[str(agent) if agent else wire.parent.name] = record["mode"]
            except OSError:
                modes[wire.parent.name] = UNREADABLE  # a mode it cannot read: no Always Ask
    return modes


def rule_missing(home: Path) -> str | None:
    """Why ``home``'s ``config.toml`` would not make Kimi Code ask about :data:`MARK`, or
    ``None`` where its ``[[permission.rules]]`` hold :data:`ASK_RULE` and Kimi Code reads them
    (a section it cannot validate is ignored whole)."""
    path = home / "config.toml"
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return f"{path} does not exist"
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        return f"{path} cannot be read ({exc})"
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
    if rule.get("decision") not in {"allow", "deny", "ask"}:
        return f"has decision {rule.get('decision')!r}"
    scope = rule.get("scope", "user")
    if scope not in {"turn-override", "session-runtime", "project", "user"}:
        return f"has scope {scope!r}"
    pattern = rule.get("pattern")
    if not isinstance(pattern, str) or not pattern.strip():
        return "has no pattern"
    stripped = pattern.strip()
    if "(" in stripped and (not stripped.endswith(")") or stripped.index("(") == 0):
        return f"has pattern {pattern!r}"
    if "reason" in rule and not isinstance(rule["reason"], str):
        return "has a reason that is no string"
    return None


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
            f"rlx could not read a wire journal of session {session!r} under "
            f"{home / 'sessions'}, so it cannot tell which permission mode it runs in, nor "
            "whether anyone would answer",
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
    reason = f"Not run. rlx asks a person before {what}, and {why}."
    if UNREAD in what:
        reason += (
            " A push or gh command written plainly (a literal remote and branch, no $variable "
            "or $(...), no if/for/while around it) runs unasked when it is none of these."
        )
    return {
        "hookSpecificOutput": {
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def main(argv: Sequence[str]) -> int:
    """``aisquare hook kimi-asks [--config-dir <home>]``: the payload on stdin, the reply on
    stdout. Exits 0 always: a reply it cannot make lets the call run, as Kimi Code would."""
    home: Path | None = None
    args = list(argv)
    for at, word in enumerate(args):
        if word == "--config-dir" and at + 1 < len(args):
            home = Path(args[at + 1]).expanduser()
        elif word.startswith("--config-dir="):
            home = Path(word.split("=", 1)[1]).expanduser()
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", errors="replace")
        payload = json.loads(raw) if raw.strip() else {}
    except (OSError, ValueError):
        return 0
    if not isinstance(payload, dict):
        return 0
    try:
        reply = decide(payload, home)
    except Exception as exc:  # a reply it could not make: refused where it may matter
        reply = _refuse(UNREAD, f"rlx's hook failed ({type(exc).__name__}: {exc})")
        if not _MENTIONS.search(raw):
            reply = None
    if reply is not None:
        # ASCII alone, escapes for the rest: a Windows pipe in its ANSI code page takes it
        # whole, where a command's ``東京`` would raise, and a hook that fails is let through.
        sys.stdout.write(json.dumps(reply, ensure_ascii=True) + "\n")
        sys.stdout.flush()
    return 0
