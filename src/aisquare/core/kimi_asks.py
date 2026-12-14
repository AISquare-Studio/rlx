"""A native Kimi Code agent asks a person before it rewrites or deletes what a remote holds.

What it asks first: a force push (``--force``, ``-f``, ``--force-with-lease``, a ``+``
refspec, ``--mirror``), a remote branch or tag deleted (``--delete``, ``-d``, a ``:``
refspec, ``--prune``, ``gh release delete --cleanup-tag``, ``gh api -X DELETE …/git/refs/…``)
and a pull request merged (``gh pr merge``, ``gh api -X PUT …/pulls/<n>/merge``). Each is
one a person cannot take back from the agent's side, which rlx's Claude Code agents meet
Claude Code's own auto-mode check on.

Kimi Code (read on its source, ``agent-core-v2``) offers two seams, and neither does it alone:

- its ``PreToolUse`` hook runs before its permission checks and may deny a call or replace
  its input (``hookSpecificOutput.updatedInput``), never ask;
- its ``[[permission.rules]]`` may ask, but match a ``Bash`` call by one picomatch glob over
  the whole command (a ``*`` stops at a ``/``), with no shell parsing; and under Never Ask
  (``--auto``) every ask is approved by Kimi Code itself, only a deny holds.

So rlx installs both, for every Kimi Code permission mode it offers. Its ``PreToolUse`` hook
on ``Bash`` (:func:`main`, run as ``python -P -m aisquare hook kimi-asks``) reads the command
as a shell would split it: ``&&``, ``||``, ``;``, ``|`` and new lines, ``sh -c``/``bash -c``,
``eval``, ``$(…)`` and backticks, ``NAME=value`` prefixes and ``env``/``command``/``sudo``-like
wrappers, ``git -C <dir>``/``-c k=v``, combined short flags (``-uf``). Where it finds one of
the above:

- in Always Ask or Ask When Needed (``--yolo``), it puts :data:`MARK` before the command, a
  shell no-op joined by ``&&`` (the command runs as it was), and :data:`ASK_RULE`, which rlx
  writes in the home's ``config.toml`` beside its hooks (``kimi_config.KimiHooksFile``),
  matches exactly that: Kimi Code asks the person, in its own approval, with the command;
- in Never Ask, where nobody answers, it refuses the call and says why;
- where it cannot read the session's mode or the home's rule, it refuses too, and says
  which: an ask nobody would see is no ask.

The session's mode is the last ``permission.set_mode`` its agents' wire journals record
(Kimi Code journals each mode it commits: its flags', its config's, a ``/auto`` mid-session);
a session with none runs Always Ask (``permissionModeKey``'s default).

LEAN ON PURPOSE, as ``aisquare.statusline`` is: it runs before every ``Bash`` call of every
native Kimi agent, so it imports the standard library only (no ``typer``, ``rich``,
``pydantic``, ``sqlite3``; pinned by ``tests/test_kimi_asks.py``), and ``aisquare.__main__``
runs it before the CLI is imported. A full ``aisquare`` start costs seconds on a loaded
machine, and a hook that times out is let through by Kimi Code (it fails open).
"""

from __future__ import annotations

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
#: Kimi Code's ``PreToolUse`` matcher (a regular expression over the tool's name).
MATCHER = "^Bash$"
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
    "reason": "rlx: a person says yes before a force push, a remote delete or a PR merge",
}

FORCE = "a force push"
DELETE = "a remote branch or tag delete"
MERGE = "a pull request merge"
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
}
#: Wrappers whose first plain word is theirs, not the command's (``timeout 30 git push``).
_WRAPPER_ARG = frozenset({"timeout"})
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
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\[[^\]]*\])?\+?=")
_SUBSTITUTION = re.compile(r"\$\(((?:[^()]|\([^()]*\))*)\)|`([^`]*)`|<\(([^()]*)\)")
#: A command shlex cannot split mentions one of these: asked about, as unread.
_ROUGH = re.compile(r"\bgit\b.*\bpush\b|\bgh\b.*\b(?:merge|delete|api)\b", re.DOTALL)
_DEPTH = 6


def findings(command: str) -> tuple[str, ...]:
    """What of :data:`FORCE`, :data:`DELETE`, :data:`MERGE` (or :data:`UNREAD`) ``command``
    would do, each once, in that order; ``()`` for none."""
    found: set[str] = set()
    _scan(command, found, 0)
    return tuple(what for what in (FORCE, DELETE, MERGE, UNREAD) if what in found)


def _scan(source: str, found: set[str], depth: int) -> None:
    if depth > _DEPTH:
        if _ROUGH.search(source):
            found.add(UNREAD)
        return
    for match in _SUBSTITUTION.finditer(source):
        inner = next(group for group in match.groups() if group is not None)
        _scan(inner, found, depth + 1)
    try:
        words = _split(source)
    except ValueError:
        if _ROUGH.search(source):
            found.add(UNREAD)
        return
    for simple in _simple_commands(words):
        _command(simple, found, depth, source)


def _split(source: str) -> list[str]:
    """``source``'s words and operators, a new line read as ``;``, a comment dropped."""
    lexer = shlex.shlex(
        source.replace("\r\n", "\n").replace("\n", " ; "), posix=True, punctuation_chars=";&|()<>"
    )
    lexer.whitespace_split = True
    lexer.commenters = "#"
    return list(lexer)


def _simple_commands(words: Sequence[str]) -> Iterable[list[str]]:
    current: list[str] = []
    for word in words:
        if word in _SEPARATORS or (word and set(word) <= set(";&|()")):
            if current:
                yield current
            current = []
        else:
            current.append(word)
    if current:
        yield current


def _command(words: list[str], found: set[str], depth: int, source: str) -> None:
    for at, word in enumerate(words[:-1]):
        if word == "<<<":  # a here-string: what the command reads, a shell's script
            _scan(words[at + 1], found, depth + 1)
    words, xargs = _unwrapped(words)
    if not words:
        return
    name = os.path.basename(words[0])
    rest = words[1:]
    if name in _SHELLS:
        script = _shell_script(rest)
        if script is not None:
            _scan(script, found, depth + 1)
        elif not any(not word.startswith(("-", "+")) for word in rest) and _ROUGH.search(source):
            found.add(UNREAD)  # a shell reading its script from stdin: a pipe, a heredoc
        return
    if xargs and name in {"git", "git.exe", "gh", "gh.exe"}:
        found.add(UNREAD)  # xargs adds words rlx never sees
    if name == "eval":
        _scan(" ".join(rest), found, depth + 1)
        return
    if name in {"git", "git.exe"}:
        _git(rest, found)
    elif name in {"gh", "gh.exe"}:
        _gh(rest, found)
    elif name.startswith("$") and ("push" in rest or {"pr", "merge"} <= set(rest)):
        found.add(UNREAD)  # a program named by a variable: git or gh, for all rlx can tell


def _unwrapped(words: list[str]) -> tuple[list[str], bool]:
    """``words`` without ``NAME=value`` prefixes, redirections and the wrappers before the
    command they run (``env A=1 nohup git push``); and whether ``xargs`` was one of them."""
    words = _without_redirections(words)
    xargs = False
    while words:
        if _ASSIGNMENT.match(words[0]):
            words = words[1:]
            continue
        name = os.path.basename(words[0])
        valued = _WRAPPERS.get(name)
        if valued is None:
            return words, xargs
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
        if args[at] == "-c" and at + 1 < len(args) and args[at + 1].startswith("alias."):
            found.add(UNREAD)  # an alias it sets could be a push
        at += 2 if args[at] in _GIT_VALUED else 1
    if at >= len(args) or args[at] != "push":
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
            if option in {"--force", "--force-with-lease"}:
                found.add(FORCE)
            elif option == "--delete":
                found.add(DELETE)
            elif option == "--mirror":
                found.update({FORCE, DELETE})
            elif option == "--prune":
                found.add(DELETE)
            elif option in _PUSH_VALUED and "=" not in word:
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
        if refspec.startswith("+"):
            found.add(FORCE)
        elif refspec.startswith(":") and len(refspec) > 1:
            found.add(DELETE)


def _gh(args: Sequence[str], found: set[str]) -> None:
    plain: list[str] = []
    method: str | None = None
    at = 0
    while at < len(args):
        word = args[at]
        at += 1
        if word in {
            "-R",
            "--repo",
            "-H",
            "--header",
            "-f",
            "-F",
            "--field",
            "--raw-field",
            "--jq",
            "-q",
            "--template",
            "-t",
            "--hostname",
            "--input",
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
    if plain[:2] == ["pr", "merge"]:
        found.add(MERGE)
    elif plain[:2] == ["release", "delete"] and "--cleanup-tag" in args:
        found.add(DELETE)
    elif plain[:1] == ["api"] and len(plain) > 1:
        endpoint = plain[1]
        if method == "DELETE" and "git/refs/" in endpoint:
            found.add(DELETE)
        elif method == "PUT" and re.search(r"pulls/[^/]+/merge\b", endpoint):
            found.add(MERGE)


# ---- the session and the home -----------------------------------------------------------

_SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
MODE_NAMES: Mapping[str, str] = {
    "manual": "Always Ask",
    "yolo": "Ask When Needed (--yolo)",
    "auto": "Never Ask (--auto)",
}


def session_modes(home: Path, session_id: str) -> dict[str, str] | None:
    """Each agent's last ``permission.set_mode`` in ``session_id``'s wire journals under
    ``home`` (``sessions/<workdir>/<id>/agents/<agent>/wire.jsonl``), by agent id: ``{}``
    for a session that recorded none (Always Ask), ``None`` for no such session."""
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
                continue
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


def decide(payload: Mapping[str, Any], home: Path | None) -> dict[str, Any] | None:
    """Kimi Code's ``PreToolUse`` reply for ``payload``: ``None`` to let it run as it is, else
    ``{"hookSpecificOutput": …}`` with the command marked to be asked about, or refused."""
    if payload.get("tool_name") != "Bash":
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
    if "auto" in modes.values():
        return _refuse(
            what,
            f"this Kimi Code session runs in {MODE_NAMES['auto']}, where Kimi Code approves "
            "every ask itself and nobody answers. Ask the person to run it, or to start the "
            "agent in Ask When Needed or Always Ask",
        )
    missing = rule_missing(home)
    if missing is not None:
        return _refuse(
            what,
            f"Kimi Code would not ask: {missing}. `rlx agents connect kimi` writes the rule",
        )
    if command.startswith(MARK):
        return None  # marked already: the rule asks
    marked = f"{MARK}, {what} &&\n{command}"
    return {"hookSpecificOutput": {"updatedInput": {**tool_input, "command": marked}}}


def _refuse(what: str, why: str) -> dict[str, Any]:
    reason = f"Not run. rlx asks a person before {what}, and {why}."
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
        if not _ROUGH.search(raw):
            reply = None
    if reply is not None:
        # ASCII alone, escapes for the rest: a Windows pipe in its ANSI code page takes it
        # whole, where a command's ``東京`` would raise, and a hook that fails is let through.
        sys.stdout.write(json.dumps(reply, ensure_ascii=True) + "\n")
        sys.stdout.flush()
    return 0
