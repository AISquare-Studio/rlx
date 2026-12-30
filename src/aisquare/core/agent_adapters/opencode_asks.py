"""Before an opencode agent's shell command: what of it rlx asks a person about first.

opencode has no reviewer of its own and no sandbox, so rlx's plugin asks this of every command an
agent of the launch is about to run (``opencode_plugin/guard.js``, on the whole command, before
opencode reads it for its own rules): the force pushes, remote deletes and merges
:mod:`kimi_asks` reads a command for, and what starts or drives agents outside this launch and its
limits: opencode's own commands, and ``rlx accounts run``.

It answers one JSON object: ``{}`` for a command that runs, else ``found``, what a person is
asked about, and ``refusal``, what the agent is told where nobody is asked.

LEAN, as :mod:`kimi_asks` is and for its reason: the standard library alone, loaded from its file
by ``aisquare.__main__``, as it runs before every command.
"""

from __future__ import annotations

import importlib.util
import itertools
import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

HOOK = "opencode-asks"
"""The ``aisquare hook`` subcommand the plugin runs."""
OWN = "one of opencode's own commands"
RUNS = "starting an agent without this launch's limits"
_NAMES = frozenset({"opencode", "opencode2"})
"""The programs opencode's package brings (2.7.0's ``package.json``)."""
_PACKAGE = re.compile(
    r"(?:.*[/:@])?(?:opencode|opencode-ai|@opencode/cli(?:-[a-z0-9-]+)?)(?:@.*)?", re.IGNORECASE
)
"""opencode as a package is named to a launcher: 2's ``@opencode/cli`` and its builds for one
system, 1's ``opencode-ai``, at any version, from npm by name or from a folder."""
_LAUNCHERS = frozenset({"npx", "bunx", "pnpx", "npm", "pnpm", "yarn", "bun", "mise"})
_RLX = frozenset({"rlx", "relax", "asq", "aisquare"})
_STARTS_RLX = re.compile(r"(?:python|pypy)[\d.]*w?|uvx?|pipx")
"""What runs rlx by its name among the words after it."""
_HARMLESS = frozenset({"models", "stats", "--version", "-v", "--help", "-h"})
"""opencode's commands that only tell something: any other is asked about."""
_NOBODY = (
    "nobody is asked in this agent's Never Ask. Say what you wanted to run and leave it to the "
    "person, or to an agent they start with Ask"
)


def _reader() -> Any:
    """:mod:`kimi_asks`, from its file where this module was: importing it by name would run its
    package, which registers every adapter."""
    named = sys.modules.get("aisquare.core.agent_adapters.kimi_asks")
    if named is not None:
        return named
    file = Path(__file__).with_name("kimi_asks.py")
    spec = importlib.util.spec_from_file_location("_aisquare_kimi_asks", file)
    if spec is None or spec.loader is None:
        raise ImportError(f"{file} cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _drives(program: Any, words: Sequence[str]) -> bool:
    """Whether one simple command's ``words`` run opencode for more than :data:`_HARMLESS`."""
    if program(words[0]) in _NAMES:
        return not _HARMLESS.intersection(words[1:2])
    if program(words[0]) not in _LAUNCHERS:
        return False

    def named(word: str) -> bool:
        package = word.partition("=")[2] if word.startswith("--package=") else word
        return program(word) in _NAMES or _PACKAGE.fullmatch(package) is not None

    left = list(words[1:])
    while left and not named(left[0]):
        del left[0]
    if not left:
        return False
    while left and (left[0] == "--" or named(left[0])):  # the package, then the program of it
        del left[0]
    return not _HARMLESS.intersection(left[:1])


def _runs_an_agent(program: Any, words: Sequence[str]) -> bool:
    """Whether they are ``rlx accounts run``, by any of rlx's names."""
    names = words if _STARTS_RLX.fullmatch(program(words[0])) else words[:1]
    said = [word for word in words if not word.startswith("-")]
    ours = any(program(word) in _RLX for word in names)
    return ours and ("accounts", "run") in itertools.pairwise(said)


def answer(command: str) -> dict[str, str]:
    """What the plugin is told of ``command``."""
    asks = _reader()
    ran: list[list[str]] = []
    found = asks.findings(command, ran)
    if any(_drives(asks._program, words) for words in ran if words):
        found = (*found, OWN)
    if any(_runs_an_agent(asks._program, words) for words in ran if words):
        found = (*found, RUNS)
    if not found:
        return {}
    what = " and ".join(found)
    refused = asks._refuse(what, _NOBODY)["hookSpecificOutput"]
    return {"found": what, "refusal": refused["permissionDecisionReason"]}


def main(argv: Sequence[str]) -> int:
    """``aisquare hook opencode-asks``: ``{"command": …}`` on stdin, :func:`answer` on stdout. It
    prints nothing where it was given none or fails, and the plugin then refuses what may
    matter."""
    try:
        given = json.loads(sys.stdin.buffer.read().decode("utf-8", errors="replace"))
    except ValueError:
        return 0
    command = given.get("command") if isinstance(given, dict) else None
    if isinstance(command, str):
        sys.stdout.write(json.dumps(answer(command), ensure_ascii=True) + "\n")
    return 0
