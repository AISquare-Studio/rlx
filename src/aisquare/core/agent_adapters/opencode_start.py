"""How opencode is started: :func:`window`, the one place a window of it is, and :func:`command`
for what it does without one. Nothing else in rlx makes a line for it
(``tests/test_opencode_start.py``).

opencode's window takes its themes, its plugins and more from the folder it starts in (2.7.0).
Every window rlx opens starts in an empty folder of rlx's own (:func:`own_folder`), and rlx's
plugin has the session work in the project from there (``opencode_plugin/index.js``): a launch's,
a restart's and one a person opens by hand alike. What cannot be had so is refused with the
reason (:func:`asked`).
"""

from __future__ import annotations

import contextlib
import itertools
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from aisquare.core.agent_adapters.types import AgentStart

WINDOW = "window"
SESSION_FLAGS = ("--session", "-s")
PROMPT_FLAGS = ("--prompt", "-p")
CONTINUE_FLAGS = ("--continue", "-c")
_VALUED = frozenset({*SESSION_FLAGS, *PROMPT_FLAGS, "--log-level"})
_PLAIN = frozenset({"--auto", "--yolo", "--dangerously-skip-permissions", "--print-logs"})
_OURS = "--standalone"
"""On every window's line already: a window has a server of its own."""
_NOT_HERE = {
    "--server": "an account's window works with a server of its own, not with one at an address",
    "mini": "opencode's mini window works in the folder it starts in, and rlx starts every window "
    "in a folder of its own: open it without `mini`",
}
ABOUT_IT = frozenset({"--help", "-h", "--version", "-v"})
"""What prints a text and ends."""
ACCOUNT = frozenset({"auth", "login"})
"""The commands about the account alone. They ask their server about the folder they start in
(``cli/src/commands/handlers/auth/shared.ts``), so that is rlx's own."""
FOR_OTHERS = frozenset({"acp", "api", "machine", "pair", "serve", "service"})
"""Servers, and what works through one: an editor's or a browser's sessions, in any folder."""
IN_THE_FOLDER = frozenset(
    {
        "debug",
        "mcp",
        "models",
        "plugin",
        "reload",
        "run",
        "session",
        "stats",
        "uninstall",
        "update",
        "upgrade",
    }
)
COMMANDS = ACCOUNT | FOR_OTHERS | IN_THE_FOLDER
"""opencode 2.7.0's commands that open no window. Any other word is a folder to it."""


@dataclass(frozen=True)
class Asked:
    """What a line asks of a window: the ``session`` to go on with (``last``: the folder's
    newest), the ``prompt`` to begin with, the ``folder`` to work in, and the ``options`` opencode
    is given as they are."""

    session: str | None = None
    last: bool = False
    prompt: str | None = None
    folder: str | None = None
    options: tuple[str, ...] = ()


def own_folder(home: Path) -> Path:
    """The folder a window of the account at ``home`` starts in: empty, and the top of a
    repository of its own. One that something was put in (a ``.DS_Store``, say) is left alone,
    and the next is it."""
    for at in itertools.count(1):
        folder = home / (WINDOW if at == 1 else f"{WINDOW}-{at}")
        with contextlib.suppress(FileExistsError, NotADirectoryError):  # a file, by that name
            (folder / ".git").mkdir(parents=True, exist_ok=True)
            if [each.name for each in folder.iterdir()] == [".git"]:
                return folder.resolve()
    raise AssertionError("it counts on")


def is_own(folder: Path, home: Path) -> bool:
    """Whether ``folder`` is, or was, one of those."""
    name, _, at = folder.name.partition("-")
    return folder.parent == home.resolve() and name == WINDOW and (at or "2").isdecimal()


def command_of(words: Sequence[str]) -> str | None:
    """Which of opencode's commands ``words`` are, the options before it left out; ``None`` for
    a window's."""
    left = iter(words)
    for word in left:
        if word == "--log-level":
            next(left, None)
        elif word not in (_OURS, "--print-logs") and not word.startswith("--log-level="):
            return word if word in COMMANDS | ABOUT_IT else None
    return None


def window(
    binary: str, *, home: Path, session: str | None, options: Sequence[str] = ()
) -> AgentStart:
    """opencode's window on ``session`` (``None``: rlx's plugin leads it to one), for the account
    at ``home``, with the ``options`` of :func:`asked`. It starts in rlx's own folder, which is on
    the line as well: opencode goes there first of all. Where the session works is for the
    settings it is given to say (``opencode_launch.ours``)."""
    folder = own_folder(home)
    on = () if session is None else (SESSION_FLAGS[0], session)
    return AgentStart([binary, _OURS, *on, *options, str(folder)], folder)


def command(binary: str, words: Sequence[str], *, folder: Path) -> AgentStart:
    """One of opencode's commands that open no window, in ``folder``. ``ValueError`` for words
    that are none."""
    told = command_of(words)
    if told is None or (told in ABOUT_IT and words[-1] != told):
        raise ValueError(f"no command of opencode's that works without a window: {words}")
    return AgentStart([binary, *words], folder)


def asked(words: Sequence[str]) -> Asked:
    """What ``words``, no command's, ask of a window. ``ValueError``, with the reason, for what
    a window of rlx's cannot be had with."""
    session = prompt = None
    last = False
    folders: list[str] = []
    options: list[str] = []
    for name, value in _read(words):
        if name in _NOT_HERE:
            raise ValueError(_NOT_HERE[name])
        if name in SESSION_FLAGS:
            session = value
        elif name in PROMPT_FLAGS:
            prompt = value
        elif name in CONTINUE_FLAGS:
            last = True
        elif name in _PLAIN:
            options.append(name)
        elif name in _VALUED:
            options.append(f"{name}={value}")
        elif not name:
            folders.append(value or "")
        elif name != _OURS:
            raise ValueError(f"opencode's window has no option {name} that rlx knows")
    if len(folders) > 1:
        raise ValueError(f"one folder at a time, not {' and '.join(folders)}")
    return Asked(session, last, prompt, folders[0] if folders else None, tuple(options))


def _read(words: Sequence[str]) -> Iterator[tuple[str, str | None]]:
    """Each option of ``words`` with its value, and each other word under no name."""
    left = iter(words)
    for word in left:
        if word == "--":
            yield from (("", each) for each in left)
        elif word in _NOT_HERE:
            yield word, None
        elif not word.startswith("-") or word == "-":
            yield "", word
        else:
            name, given, value = word.partition("=")
            if name not in _VALUED:
                if given and name in (_PLAIN | {_OURS, *CONTINUE_FLAGS}):
                    raise ValueError(f"opencode's {name} takes no value")
                yield name, None
            elif given:
                yield name, value
            elif (after := next(left, None)) is None:
                raise ValueError(f"opencode's {name} needs a value")
            else:
                yield name, after
