"""What several Claude Code accounts share: the folders the human trusted, and one settings.json.

Every account is its own ``CLAUDE_CONFIG_DIR`` (``core.claude_accounts``), and Claude Code
keeps two things there that the human means for every account at once.

**Folder trust.** The first time Claude Code starts in a folder it asks "Quick safety
check: Is this a project you created or one you trust?", and a yes is recorded in THAT
account's ``.claude.json`` as ``projects["<folder>"].hasTrustDialogAccepted``. A yes on
account 2 is nothing to account 3, whose agent then sits at the question until a human
answers it — and the highlighted answer is "No, exit", so the first prompt the fleet types
there ends the agent. ``.claude.json`` cannot be shared to fix that: the login
(``oauthAccount``, ``userID``) is in the same file. So the entry that covers a folder is
COPIED from the account that has it (:func:`grant_trust`), and nothing else is touched.

Measured with Claude Code 2.1.299 in a scratch ``CLAUDE_CONFIG_DIR`` (2026-10-14):

- the key is a REAL path: an entry under a symlinked spelling does not count, and a folder
  reached through a link is looked up by its resolved path;
- a yes in a git checkout records the CANONICAL repository root — the main checkout's, from
  a worktree as from a sub-folder — and a yes outside git records the folder itself;
- a folder in a repository is trusted by the canonical root's entry or by one on any folder
  from it up to its own git top level; outside git, by one on it or any ancestor. A folder
  ABOVE a repository's top level does not cover the repository (:func:`trust_scope`);
- ``{"hasTrustDialogAccepted": true}`` alone is an entry Claude Code honours;
- Claude Code saves the file under a ``<file>.lock`` directory (``proper-lockfile``),
  re-reading it under that lock, and replaces it by rename THROUGH a symlink — so an entry
  another process writes under the same lock survives the running session's next save.

**settings.json** (permissions, hooks, model, status line) holds no login, and Claude Code
writes it through a symlink and keeps the link (measured: ``/model`` on a linked file), as
``agents connect`` does (``core.agents``). So the managed accounts can share the plain
claude's by linking theirs to it (:func:`link_settings`) — opt-in, and never where either
file carries what decides a login (:func:`login_keys`): shared, that would sign every
account in as one.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import re
import shutil
import stat
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from aisquare.core import atomic, paths, regular_files
from aisquare.models import ClaudeAccount

if TYPE_CHECKING:
    from aisquare.core.agent_adapters.types import SharePart

TRUST_KEY = "hasTrustDialogAccepted"

LOCK_STALE_SECONDS = 10.0
"""When Claude Code's ``<file>.lock`` is a dead process's: ``proper-lockfile``'s default,
which its config saves use (a live holder refreshes the lock every 5 s)."""
LOCK_WAIT_SECONDS = 2.0
"""How long :func:`grant_trust` waits for a live holder; a save holds it for milliseconds."""
_LOCK_POLL = 0.05

_sleep: Callable[[float], None] = time.sleep
_monotonic: Callable[[], float] = time.monotonic


class SharingError(Exception):
    """Why an account's file was left as it was, in words for a launch note."""


class NotStartedYet(SharingError):
    """The account has no ``.claude.json``: Claude Code never started there, so there is
    no file to add to — and creating one is Claude Code's first run, not ours."""


# --- folder trust ---------------------------------------------------------------------


@dataclass(frozen=True)
class TrustScope:
    """Which ``projects`` entries decide whether Claude Code asks in :attr:`folder`."""

    folder: Path
    """The folder as Claude Code sees it: resolved."""
    key: str
    """What a yes to the question there records: the canonical repository root, else the
    folder. ``accounts trust`` writes this one."""
    covering: tuple[str, ...]
    """Every entry that trusts the folder, :attr:`key` first: then the folder and its
    parents up to its git top level, or up to ``/`` outside git."""


def trust_scope(folder: Path) -> TrustScope:
    """The entries that trust ``folder`` for Claude Code (the module docstring's rules)."""
    real = Path(os.path.realpath(folder))
    top = _git_top(real)
    if top is None:
        return TrustScope(real, project_key(real), tuple(map(project_key, (real, *real.parents))))
    canonical = _canonical_root(top)
    walk = [real, *(parent for parent in real.parents if parent.is_relative_to(top))]
    covering = dict.fromkeys(map(project_key, [canonical, *walk]))
    return TrustScope(real, project_key(canonical), tuple(covering))


def worktree_scope(repository: Path, tree: Path) -> TrustScope:
    """The entries that will trust ``tree``, a worktree of the repository ``repository`` is
    in, whether or not ``git worktree add`` has made it yet.

    Once it exists, :func:`trust_scope`'s: a worktree is its own top level, so the canonical
    root's entry, then its own. Before, the same two: asked of a path with no ``.git`` yet,
    :func:`trust_scope` walked up from it into the main checkout and counted every folder
    there up to the repository's top, which do not cover the tree once it is made (review
    of #259, round 22). Outside git, :func:`trust_scope`'s, as there is no tree to make."""
    if os.path.lexists(tree / ".git"):
        return trust_scope(tree)
    top = _git_top(Path(os.path.realpath(repository)))
    if top is None:
        return trust_scope(tree)
    real = Path(os.path.realpath(tree))
    canonical = project_key(_canonical_root(top))
    return TrustScope(real, canonical, tuple(dict.fromkeys((canonical, project_key(real)))))


def project_key(path: Path) -> str:
    """``path`` as Claude Code spells a ``projects`` key: with ``/`` on Windows too, where
    its path normaliser turns every ``\\`` into one."""
    text = str(path)
    return text.replace("\\", "/") if os.name == "nt" else text


def _git_top(folder: Path) -> Path | None:
    """The nearest folder from ``folder`` up holding ``.git`` — a directory in a checkout,
    a file in a worktree or a submodule — or ``None`` outside git."""
    for candidate in (folder, *folder.parents):
        if os.path.lexists(candidate / ".git"):
            return candidate
    return None


def _canonical_root(top: Path) -> Path:
    """The main checkout of the repository ``top`` is the top level of.

    ``top`` itself for a checkout; for a worktree, the folder holding the shared ``.git``, or
    a bare repository's own. A worktree is one its repository lists, as ``git worktree add``
    writes the two: ``top``'s ``.git`` file names a folder in the shared ``worktrees``, whose
    ``gitdir`` names that file. Any other ``.git`` file is its own repository's root: a
    submodule's, a copied tree's, and a moved one's until ``git worktree repair``.
    """
    marker = top / ".git"
    try:
        if not stat.S_ISREG(os.lstat(marker).st_mode):
            return top
        own = _git_names(marker, "gitdir: ")
        shared = _git_names(own / "commondir")
        listed = _git_names(own / "gitdir")
        if not (
            os.path.samefile(own.parent, shared / "worktrees")
            and listed.name == marker.name
            and os.path.samefile(listed.parent, top)
        ):
            return top
    except (OSError, ValueError):
        return top
    return shared.parent if shared.name == ".git" else shared


def _git_names(file: Path, before: str = "") -> Path:
    """The path one of git's small files names after ``before``, resolved: a relative one is
    from the file's folder. ``ValueError`` for a file that names none, ``OSError`` for one that
    cannot be read or is no regular file."""
    text = regular_files.read_regular_text(file).rstrip("\r\n")
    named = text.removeprefix(before)
    if not named or not text.startswith(before):
        raise ValueError(f"{file} names no path")
    return Path(os.path.realpath(file.parent / named))


def trusted_by(data: Mapping[str, Any] | None, scope: TrustScope) -> str | None:
    """The entry of a parsed ``.claude.json`` that trusts ``scope``'s folder, or ``None``."""
    projects = data.get("projects") if data is not None else None
    if not isinstance(projects, dict):
        return None
    for key in scope.covering:
        entry = projects.get(key)
        if isinstance(entry, dict) and entry.get(TRUST_KEY) is True:
            return key
    return None


def trusted_folders(data: Mapping[str, Any]) -> list[str]:
    """Every entry of a parsed ``.claude.json`` that records a yes, in the file's order."""
    projects = data.get("projects")
    if not isinstance(projects, dict):
        return []
    return [
        key
        for key, entry in projects.items()
        if isinstance(key, str) and isinstance(entry, dict) and entry.get(TRUST_KEY) is True
    ]


def read_claude_json(path: Path) -> dict[str, Any]:
    """The ``.claude.json`` at ``path``, parsed — or :class:`SharingError` saying why not."""
    return _parse(_read(path), "its .claude.json")


def _read(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        raise NotStartedYet("Claude Code has never started there (no .claude.json)") from None
    except OSError as exc:
        raise SharingError(f"its .claude.json cannot be read ({exc.strerror or exc})") from exc


def _parse(raw: bytes, what: str) -> dict[str, Any]:
    try:
        data: Any = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise SharingError(f"{what} is not valid JSON") from None
    except (ValueError, RecursionError):  # JSON, but past what Python reads
        raise SharingError(f"{what} holds a number or nesting past what rlx reads") from None
    if not isinstance(data, dict):
        raise SharingError(f"{what} is not a JSON object")
    return data


def grant_trust(path: Path, *keys: str) -> list[str]:
    """Record a yes for each of ``keys`` in the ``.claude.json`` at ``path``; those written.

    A key whose entry already says yes is left out. Only ``projects[key].hasTrustDialogAccepted``
    changes: the file is read under Claude Code's own lock (:func:`_config_lock`), those
    values set, and the rest written back the way Claude Code writes it — two-space JSON,
    no newline at the end — so every other key keeps its bytes. One write, replaced by
    rename, through a symlink as Claude Code replaces it. A file that is missing,
    unreadable or not a JSON object is left as it is, with :class:`SharingError` saying
    why: never created here, and never overwritten with what this could make of it.
    """
    with _config_lock(path):
        target = Path(os.path.realpath(path))
        raw = _read(target)
        data = _parse(raw, "its .claude.json")
        projects = data.setdefault("projects", {})
        if not isinstance(projects, dict):
            raise SharingError("its .claude.json has a 'projects' that is not an object")
        written: list[str] = []
        for key in dict.fromkeys(keys):
            entry = projects.get(key)
            if entry is None:
                projects[key] = {TRUST_KEY: True}
            elif not isinstance(entry, dict):
                raise SharingError(f"its .claude.json has an entry for {key} that is not an object")
            elif entry.get(TRUST_KEY) is True:
                continue
            else:
                entry[TRUST_KEY] = True
            written.append(key)
        if not written:
            return []
        body = _LONE_SURROGATE.sub(_escaped, json.dumps(data, indent=2, ensure_ascii=False))
        if raw.endswith(b"\n"):  # hand-edited: kept as found
            body += "\n"
        try:
            atomic.write_replacing(target, body.encode("utf-8"))
        except (OSError, UnicodeError) as exc:
            raise SharingError(f"its .claude.json could not be written ({exc})") from exc
    return written


_LONE_SURROGATE = re.compile("[\ud800-\udfff]")
"""Half of a surrogate pair, alone: what ``json.loads`` makes of the ``"\\ud83d"`` Node's
``JSON.stringify`` writes for a string cut between the two halves (a history entry cut
mid-emoji). UTF-8 cannot hold it, so it is written back as the escape it was read from —
only ever inside a string, so the JSON stays valid (review of #259, round 21)."""


def _escaped(match: re.Match[str]) -> str:
    return f"\\u{ord(match.group()):04x}"


@contextlib.contextmanager
def _config_lock(path: Path) -> Iterator[None]:
    """Claude Code's own lock on its config: the directory ``<path>.lock`` (``proper-lockfile``).

    Taken as Claude Code takes it, so a session saving at the same moment waits for this
    write and then re-reads the file with the entry in it, rather than both writing what
    each read. A lock older than :data:`LOCK_STALE_SECONDS` is a dead process's and is
    taken over, as ``proper-lockfile`` does; a live one is waited for, up to
    :data:`LOCK_WAIT_SECONDS`. Named after the file's resolved path, as ``proper-lockfile``
    names it by default (``realpath: true``): a linked ``.claude.json`` is locked beside
    the file it points at, under the one name Claude Code locks it by.
    """
    real = Path(os.path.realpath(path))
    lock = real.with_name(real.name + ".lock")
    deadline = _monotonic() + LOCK_WAIT_SECONDS
    while True:
        try:
            os.mkdir(lock)
            break
        except FileExistsError:
            if _stale(lock) and _removed(lock):
                continue
            if _monotonic() >= deadline:
                raise SharingError(
                    "a running Claude Code held its .claude.json lock past "
                    f"{LOCK_WAIT_SECONDS:.0f} s"
                ) from None
            _sleep(_LOCK_POLL)
        except OSError as exc:
            raise SharingError(
                f"its .claude.json cannot be locked ({exc.strerror or exc})"
            ) from exc
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            os.rmdir(lock)


def _stale(lock: Path) -> bool:
    try:
        return time.time() - lock.stat().st_mtime > LOCK_STALE_SECONDS
    except OSError:  # released meanwhile, or not ours to ask: not a dead holder's
        return False


def _removed(lock: Path) -> bool:
    """Take a dead holder's lock away; whether it is gone (it may not be empty, or ours)."""
    try:
        os.rmdir(lock)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


# --- the question on screen -------------------------------------------------------------

_SCREEN_ESCAPES = re.compile(
    r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\|$)"  # OSC: the dialog's "Security guide" is a link
    r"|\x1b\[[0-?]*[ -/]*[@-~]"  # CSI, SGR included
)
_ADDED_QUESTION = re.compile(r"\ba directory you created or one you trust\b", re.IGNORECASE)
"""The words of 2.1.326's question about an ``--add-dir`` folder no trust covers."""
_TRUST_QUESTION = re.compile(
    r"\btrust (?:this folder|the files in this folder)\b|" + _ADDED_QUESTION.pattern,
    re.IGNORECASE,
)
"""The question's words: the folder Claude Code starts in (2.1.299, the 1.x builds), and
each ``--add-dir`` folder no trust covers (2.1.326)."""
_ADD_IT = re.compile(r"(?:\u276f ?)?Yes, add it")
"""2.1.326's yes to its question about an ``--add-dir`` folder, a row of its own: the
question's words too, where the foot of the question is all a pane shows of it."""
_TRUST_EXIT = re.compile(r"(?:\u276f ?|> ?)?(?:\d+\. ?)?No, exit")
"""The dialog's "No, exit" option, a row of its own: its pointer when highlighted, its
number on the 1.x builds."""
_KEY_HINT = re.compile(r"\benter to confirm\b|\besc to (?:cancel|exit)\b", re.IGNORECASE)
"""The question's key hint, ``Enter to confirm \u00b7 Esc to cancel``; or, once 2.1.326 refused
a key at its question at its start (text typed there, an Enter right after it), ``Esc to
exit \u00b7 To add it, press \u2193 to Yes, then Enter (your text is kept)``, wrapped onto rows
of its own. In any case: 2.1.341 writes its key hints lower case, ``enter to confirm \u00b7 esc
to exit`` under its question about an ``--add-dir`` folder (CC1)."""
_FOLDER_LINE = re.compile(r"Adding:(?: (\S.*))?")
"""The row 2.1.326 draws under the key hint of its question about an ``--add-dir`` folder
when the question is cut off: on a pane too short for even its compact layout (under 30
rows, no blank rows), whose top it pushes off the screen, title and all. The folder,
named, wraps onto the rows under it, the last the question draws. Measured from 40 rows
down to 4, at which only the key hint and this are left. ``Adding:`` alone where the
folder starts a row of its own: one with no space in it that does not fit on the row
with ``Adding:`` but does on the next (45 characters at 50 columns, measured), or that
breaks fewer times from there (brief 217)."""
_INPUT_BOX = re.compile(r"[\u276f>](?! ?(?:\d+\. ?)?(?:Yes|No)\b).*")
"""An input box's row: its pointer, with nothing, a placeholder or what is typed after it —
never one of the dialog's options."""
_BORDERS = "│┃║╭╮╰╯┌┐└┘─━═ "
"""What a box draws around a row: stripped, so a bordered dialog's option is a row of its
own, and a row of nothing else is no row."""


def shows_trust_prompt(lines: Iterable[str]) -> bool:
    """Whether a captured screen is, or may be, Claude Code's folder-trust question.

    2.1.299 draws "Yes, I trust this folder" under a highlighted "No, exit", over its key
    hint; the 1.x builds asked "Do you trust the files in this folder?" over a numbered
    "2. No, exit", in a rounded box. 2.1.326 asks the same at its start of each
    ``--add-dir`` folder no trust covers ("Adding a new directory: … Is this a directory
    you created or one you trust?" over a highlighted "No, exit" and "Yes, add it"), and an
    agent there fires no hook either (:func:`trust_prompt_folder` reads which folder).
    Read fail-closed, since a screen read as not the question is typed into, and Enter
    there picks "No, exit": the question's words on the screen and "No, exit" an option of
    its own (box borders aside), with no input box under it. At work, the screen ends on
    its input box (:data:`_INPUT_BOX`), and the dialog takes the input box's place, so the
    words above one are a reviewer reading this module or the captured screen the tests pin
    (review of #259, round 14). Anything else that
    holds both reads as the question — a dialog in a box, a key hint wrapped in a narrow
    pane, a row the build adds under it — rather than a fixed count of rows at the foot,
    which each of those pushed "No, exit" out of (round 15). 2.1.326's "Yes, add it" is
    its question's words too, so a pane that shows only the foot of the question reads it
    as the screen reader does (``agent_adapters.claude_screen``; R19). And on a pane too
    short for its question, 2.1.326 cuts its top off and names the folder under the key
    hint (:data:`_FOLDER_LINE`), down to a pane that shows nothing else: that, with no
    input box under it, is the question too. A Claude Code string, not a contract: pinned
    by a test with the captured screens.
    """
    rows = [
        row
        for line in lines
        if (row := " ".join(_SCREEN_ESCAPES.sub("", line).split()).strip(_BORDERS))
    ]
    cut = _cut_off_at(rows)
    if cut is not None:
        return not any(_INPUT_BOX.fullmatch(row) for row in rows[cut:])
    exits = [at for at, row in enumerate(rows) if _TRUST_EXIT.fullmatch(row)]
    if not exits:
        return False
    if not _TRUST_QUESTION.search(" ".join(rows)) and not any(map(_ADD_IT.fullmatch, rows)):
        return False
    return not any(_INPUT_BOX.fullmatch(row) for row in rows[exits[-1] + 1 :])


def _cut_off_at(rows: list[str]) -> int | None:
    """Where ``rows`` (escapes and borders gone) show the folder line of 2.1.326's question
    about an ``--add-dir`` folder, cut off (:data:`_FOLDER_LINE`): the last row of the
    screen that names the folder under the key hint, whose rows a narrow pane wraps.
    ``None`` where none does."""
    hints = [at for at, row in enumerate(rows) if _KEY_HINT.search(row)]
    lines = [
        at for at, row in enumerate(rows) if hints and hints[0] < at and _FOLDER_LINE.fullmatch(row)
    ]
    return lines[-1] if lines else None


_ADDING = re.compile(r"Adding a new directory:")
"""The title of 2.1.326's question about an ``--add-dir`` folder, the folder's rows under it."""
_ASKED = re.compile(
    r"This (?:session hasn.t worked here before|directory is part of the repository at)\b"
)
"""The first words under the folder's rows: the question's, or, over them for a folder in a
git repository, the note that trusting it trusts that whole repository. Right under the
folder in the compact layout of a pane under 30 rows tall, which draws no blank rows."""
FOLDER_ROWS = 8
"""The most rows of a wrapped folder :func:`trust_prompt_folder` joins every way (128)."""


def trust_prompt_folder(
    lines: Iterable[str],
    default: Path | None,
    *,
    is_dir: Callable[[str], bool] = os.path.isdir,
) -> Path | None:
    """The folder Claude Code's folder-trust question on ``lines`` (a screen
    :func:`shows_trust_prompt` reads as the question) asks about.

    2.1.326's question about an ``--add-dir`` folder names it, in bold rows under its
    "Adding a new directory:" title, up to the question's first row, or the note over it
    for a folder in a git repository (:data:`_ASKED`), blank rows aside: a pane under 30
    rows tall draws none between them (an agent's pane in asq on an 80x24 terminal is about
    50x22), so the blank row that ended them on a taller one is not theirs to end on (review
    of #520). Where the question is cut off, title and all, the folder is the
    :data:`_FOLDER_LINE` under its key hint and the rows under that, the last it draws. A
    folder wider than the pane wraps as words do: at a space, which the wrap drops, and
    inside a word wider than the pane (measured at 48 columns). So the rows are joined
    every way, and the folder is the spelling that is a directory here; one row is one
    spelling. Rows whose end is not seen (the question's first words changed in a build to
    come) are read as the longest of their first rows that is a directory here. ``None``
    where none is (the agent's folder is not on this machine), or where neither the title
    nor the folder line shows on a screen of that question: a command then names ``<dir>``,
    never the folder the agent starts in, which is trusted. Any other screen asks about that
    one, ``default``. A Claude Code string, not a contract: pinned by a test with the
    captured screens.
    """
    rows = [_SCREEN_ESCAPES.sub("", line).strip(_BORDERS) for line in lines]
    plain = [" ".join(row.split()) for row in rows]
    titles = [at for at, row in enumerate(plain) if _ADDING.fullmatch(row)]
    if titles:
        below = rows[titles[-1] + 1 :]
        below = below[next((at for at, row in enumerate(below) if row), len(below)) :]
        asked = next(
            (
                at
                for at in range(len(below))
                if _ASKED.match(" ".join(" ".join(below[at:]).split()))
            ),
            None,
        )
        if asked is None:
            return _longest_folder([row for row in below if row], is_dir)
        return _folder(below[:asked], is_dir)
    kept = [at for at, row in enumerate(plain) if row]
    cut = _cut_off_at([plain[at] for at in kept])
    if cut is not None:
        at = kept[cut]
        named = _FOLDER_LINE.fullmatch(rows[at])
        first = [named[1]] if named and named[1] else []
        return _folder([*first, *itertools.takewhile(bool, rows[at + 1 :])], is_dir)
    if _ADDED_QUESTION.search(" ".join(plain)) or any(map(_ADD_IT.fullmatch, plain)):
        return None
    return default


def _spellings(rows: list[str]) -> list[str]:
    """Every way of joining a folder's wrapped ``rows``: each break with its space or not."""
    return [
        "".join(row + gap for row, gap in zip(rows, (*gaps, ""), strict=True))
        for gaps in itertools.product(("", " "), repeat=len(rows) - 1)
    ]


def _folder(rows: list[str], is_dir: Callable[[str], bool]) -> Path | None:
    """The folder a question names on ``rows``, all of them its: one row as it reads, more
    the one way of joining them that is a directory (:func:`trust_prompt_folder`)."""
    if not rows or len(rows) > FOLDER_ROWS:
        return None
    spellings = _spellings(rows)
    if len(spellings) == 1:
        return Path(spellings[0])
    return next((Path(spelling) for spelling in spellings if is_dir(spelling)), None)


def _longest_folder(rows: list[str], is_dir: Callable[[str], bool]) -> Path | None:
    """The folder a question names on the first of ``rows``, its end not seen:
    the most of them that, joined some way, is a directory (:func:`trust_prompt_folder`)."""
    for count in range(min(len(rows), FOLDER_ROWS), 0, -1):
        found = next((spelling for spelling in _spellings(rows[:count]) if is_dir(spelling)), None)
        if found is not None:
            return Path(found)
    return None


_SECURITY_TITLE = re.compile(r"Security notes:")
_CONTINUE = re.compile(r"(?:press )?enter to continue\b", re.IGNORECASE)
"""The Security notes screen's only key hint, ``Press Enter to continue…`` on 2.1.309: read in
any case and with or without its ``Press``. 2.1.341 writes its dialogs' key hints lower case
(its CHANGELOG's ``enter to confirm``, CC1); no capture of its notes exists, so either form is
read. Matched at the start of its own row only, under the title
(:func:`shows_security_notes`)."""


def shows_security_notes(lines: Iterable[str]) -> bool:
    """Whether a captured screen is Claude Code's first-run Security notes screen.

    2.1.309's onboarding draws "Security notes:" over two numbered notes and "Press Enter
    to continue…", whose Enter is its only key: text typed there is lost (#32, L2). Read as
    :func:`shows_trust_prompt` reads its question: the title, then the key hint on a row of
    its own below it, with no input box under that. A Claude Code string, not a contract:
    pinned by a test with the screen.
    """
    rows = [
        row
        for line in lines
        if (row := " ".join(_SCREEN_ESCAPES.sub("", line).split()).strip(_BORDERS))
    ]
    titles = [at for at, row in enumerate(rows) if _SECURITY_TITLE.fullmatch(row)]
    if not titles:
        return False
    hints = [at for at, row in enumerate(rows) if at > titles[-1] and _CONTINUE.match(row)]
    if not hints:
        return False
    return not any(_INPUT_BOX.fullmatch(row) for row in rows[hints[-1] + 1 :])


# --- one settings.json ------------------------------------------------------------------

SETTINGS_FILE = "settings.json"

LOGIN_SETTINGS = (
    "apiKeyHelper",
    "forceLoginMethod",
    "forceLoginOrgUUID",
    "awsAuthRefresh",
    "awsCredentialExport",
)
"""Top-level settings that decide which login or credentials a session uses."""

LOGIN_ENV = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
    "CLAUDE_CONFIG_DIR",
    "CLAUDE_CODE_TMPDIR",
)
"""Variables a settings file's ``env`` may set that replace the account's own login (a key,
a token, a cloud provider) or the account itself (the two variables an account IS)."""

SettingsState = Literal["shared", "own", "none"]


def settings_path(account: ClaudeAccount) -> Path:
    return account.config_dir / SETTINGS_FILE


def login_keys(data: Mapping[str, Any]) -> list[str]:
    """The settings in a parsed settings file that decide a login, as ``env.X`` or ``key``."""
    found = [key for key in LOGIN_SETTINGS if key in data]
    env = data.get("env")
    if isinstance(env, dict):
        found += [f"env.{name}" for name in LOGIN_ENV if name in env]
    return found


def read_settings(path: Path, what: str) -> dict[str, Any]:
    """The settings file at ``path`` parsed — :class:`SharingError` naming it as ``what``."""
    try:
        raw = regular_files.read_regular(path)
    except OSError as exc:
        raise SharingError(f"{what} cannot be read ({exc.strerror or exc})") from exc
    return _parse(raw, what)


def settings_state(account: ClaudeAccount, source: Path) -> SettingsState:
    """``shared`` when the account's settings.json is a link to ``source``, ``own`` when it is
    any other file or link, ``none`` when it has none."""
    path = settings_path(account)
    if os.path.islink(path) and os.path.realpath(path) == os.path.realpath(source):
        return "shared"
    return "own" if os.path.lexists(path) else "none"


def link_settings(account: ClaudeAccount, source: Path, *, now: datetime) -> Path | None:
    """Make ``account``'s settings.json a link to ``source``; the copy of its own it kept.

    The account's own file is copied beside it first, as ``settings.json.own-<UTC stamp>``
    (:func:`_keep_beside`: ``-2``, ``-3`` and on within one second, never over a copy kept
    before), then the link is renamed over it in one step: a session starting meanwhile
    reads the old file or the shared one, never none. Refused (:class:`SharingError`) when its own
    file sets what decides its login (:func:`login_keys`), since the link would drop it.
    An own file that is not JSON is copied and replaced: Claude Code reads nothing from it.
    ``None`` when there was nothing to keep. The caller checks ``source`` itself.
    """
    target = settings_path(account)
    backup: Path | None = None
    if os.path.isfile(target):
        try:
            own: dict[str, Any] | None = read_settings(target, "its own settings.json")
        except SharingError:
            own = None
        login = login_keys(own) if own is not None else []
        if login:
            raise SharingError(
                f"its own settings.json sets {', '.join(login)}, which decide its login"
            )
        backup = _keep_beside(target, f"{SETTINGS_FILE}.own-{now:%Y%m%dT%H%M%SZ}")
    temporary = target.with_name(f".{SETTINGS_FILE}.link-{os.getpid()}")
    with contextlib.suppress(FileNotFoundError):
        temporary.unlink()
    os.symlink(source, temporary)
    try:
        os.replace(temporary, target)
    except OSError:
        with contextlib.suppress(OSError):
            temporary.unlink()
        raise
    return backup


def _keep_beside(path: Path, name: str) -> Path:
    """Copy ``path`` beside itself as ``name``, or ``name-2``, ``name-3`` and on when one is
    there, as a removed slot is kept (``claude_accounts.remove_account``); the copy.

    Created exclusively, so a copy kept before is never written over. Named to the second
    and copied over whatever held the name, a sync, an unshare and a sync again within one
    second replaced the account's own settings with the shared ones it was given back
    (review of #259, round 32, 8/9)."""
    counter = 1
    while True:
        kept = path.with_name(name if counter == 1 else f"{name}-{counter}")
        try:
            with path.open("rb") as own, kept.open("xb") as copy:
                shutil.copyfileobj(own, copy)
        except FileExistsError:
            counter += 1
            continue
        shutil.copystat(path, kept)
        return kept


def unlink_settings(account: ClaudeAccount, source: Path) -> bool:
    """Give ``account`` its own copy of the shared settings.json again; whether it had a link.

    The link is replaced by a file holding what the shared one holds now, so the account
    keeps the same settings and stops following the plain claude's.
    """
    if settings_state(account, source) != "shared":
        return False
    atomic.write_replacing(settings_path(account), Path(source).read_bytes())
    return True


# --- the plain claude's permissions, merged into a settings.json that cannot be linked ----
#
# A slot whose own settings.json decides its login (a Kimi-backed slot's ``apiKeyHelper`` and
# ``env``: ``agent_adapters.claude_provider``) can never link to the plain claude's, so it
# would never see the rules the human gave every account. Its session runs in acceptEdits
# (Kimi has no reviewer for auto mode), so every shell command no rule covers would wait for a
# person: a fleet agent stalled on its first ``git status``. The plain claude's ``permissions``
# lists are merged into its own file instead (:func:`merge_permissions`), and nothing else:
# never a login key, an ``env`` or a mode, which are the slot's.

PERMISSION_LISTS = ("allow", "ask", "deny", "additionalDirectories")
"""The ``permissions`` lists merged from the plain claude's: the rules and the folders."""
_RULE_LISTS = ("allow", "ask", "deny")

MERGED_RECORD = ".aisquare-merged-permissions.json"
"""Beside a slot's settings.json: the entries the last merge added (``{"added": {list:
[entry, …]}}``), so the next one tells the plain claude's from the slot's own. Without it a
rule dropped from the plain claude's stayed in the slot for good, or the slot's own were
taken for the plain claude's and dropped with them."""


def _entries(permissions: Mapping[str, Any], name: str) -> list[Any] | None:
    """``permissions[name]`` when it is a list; ``None`` when it is something else."""
    value = permissions.get(name, [])
    return value if isinstance(value, list) else None


def with_allowed(
    settings: Mapping[str, Any], rules: Sequence[str], *, retired: Sequence[str] = ()
) -> dict[str, Any]:
    """``settings`` (a parsed settings.json) with each of ``rules`` its ``permissions.allow``
    lacks added at its end, the block made where there is none, and each of ``retired`` taken
    out of it (rules rlx allowed once and no longer does: a Kimi slot's
    ``claude_provider.retired_board_rules``). A ``permissions`` that is not an object, or an
    ``allow`` that is not a list, is left as it is: what was meant by it is the owner's to say,
    and a list written over it would hide that."""
    merged = dict(settings)
    permissions = merged.get("permissions", {})
    allow = permissions.get("allow", []) if isinstance(permissions, dict) else None
    if not isinstance(allow, list):
        return merged
    gone = set(retired) - set(rules)
    kept = [entry for entry in allow if not (isinstance(entry, str) and entry in gone)]
    missing = [rule for rule in dict.fromkeys(rules) if rule not in kept]
    if missing or len(kept) != len(allow) or "permissions" not in merged:
        merged["permissions"] = {**permissions, "allow": [*kept, *missing]}
    return merged


def allowing(account: ClaudeAccount, rules: Sequence[str]) -> list[str]:
    """The entries of ``account``'s own ``allow`` that are one of ``rules``, string for
    string; nothing when its settings.json is missing or does not read."""
    try:
        settings = read_settings(settings_path(account), "its own settings.json")
    except (SharingError, OSError):
        return []
    permissions = settings.get("permissions")
    allow = permissions.get("allow") if isinstance(permissions, dict) else None
    if not isinstance(allow, list):
        return []
    return [entry for entry in allow if isinstance(entry, str) and entry in rules]


def allow_rules(
    account: ClaudeAccount, rules: Sequence[str], *, retired: Sequence[str] = ()
) -> bool:
    """Make sure ``account``'s own settings.json allows ``rules``, and no longer ``retired``
    (:func:`with_allowed`), and say whether it was written: nothing is when it is so already.
    A slot with no settings.json of its own is left alone. :class:`SharingError` when its file
    is a link (what it points to is not the slot's to write) or does not read as a JSON
    object."""
    target = settings_path(account)
    if target.is_symlink():
        raise SharingError("its settings.json is a link, not a file of its own")
    if not target.is_file():
        return False
    own = read_settings(target, "its own settings.json")
    allowed = with_allowed(own, rules, retired=retired)
    if allowed == own:
        return False
    atomic.write_replacing(target, json.dumps(allowed, indent=2) + "\n")
    return True


_BASH_RULE = re.compile(r"\s*Bash\s*(?:\((.*)\))?\s*", re.DOTALL)
_PREFIX_RULE = re.compile(r"Bash\((.+):\*\)")


def _bash_command(rule: str) -> tuple[str, bool] | None:
    """A Bash rule's command, spaces made single, and whether it is open (it matches what
    follows the command too): ``("", True)`` for every command (``Bash``, ``Bash(*)``).
    ``None`` for another tool's rule, and for a pattern that opens with ``*``
    (``Bash(* --force)``), which matches by what a command ends with, not by the command."""
    found = _BASH_RULE.fullmatch(rule)
    if found is None:
        return None
    body = (found.group(1) or "").strip()
    if body in ("", "*", ":*"):
        return "", True
    opened = body.endswith(":*") or "*" in body
    head = body[:-2] if body.endswith(":*") else body.split("*", 1)[0]
    head = " ".join(head.split())
    if opened and not head:
        return None
    return head, opened


def _commands(allowed: Sequence[str]) -> list[str]:
    """The commands of ``allowed``'s ``Bash(<command>:*)`` rules, spaces made single."""
    return [
        " ".join(found.group(1).split())
        for rule in allowed
        if (found := _PREFIX_RULE.fullmatch(rule)) is not None
    ]


def catches(rule: str, allowed: Sequence[str]) -> bool:
    """Whether ``rule`` would catch a command one of ``allowed`` (``Bash(<command>:*)``
    rules: rlx's board commands) lets through: Bash with no command (``Bash``, ``Bash(*)``),
    one of their commands or one within it (``Bash(aisquare board)``, ``Bash(aisquare task
    done:*)``), or an open command that starts one of theirs (``Bash(aisquare:*)``, ``Bash(rlx
    *)``). A pattern that opens with ``*`` and another tool's rule are not counted."""
    shape = _bash_command(rule)
    if shape is None:
        return False
    head, opened = shape
    return any(
        head == theirs or head.startswith(theirs + " ") or (opened and theirs.startswith(head))
        for theirs in _commands(allowed)
    )


def widens(rule: str, allowed: Sequence[str]) -> bool:
    """Whether ``rule`` covers more than one group of ``allowed`` does (``<program> <group>``,
    the first two words of their commands: ``aisquare task`` of ``aisquare task claim``):
    every command of a group it lets through and others besides (``Bash``, ``Bash(*)``,
    ``Bash(aisquare:*)``, ``Bash(rlx *)``). A rule on one group, one board command or part of
    one (``Bash(aisquare task:*)``, ``Bash(aisquare board)``, ``Bash(aisquare task done:*)``)
    does not: the owner asked about those commands, not about everything."""
    shape = _bash_command(rule)
    if shape is None:
        return False
    head, opened = shape
    groups = {" ".join(theirs.split()[:2]) for theirs in _commands(allowed)}
    return opened and any(group.startswith(head) and len(head) < len(group) for group in groups)


def overlaps(ask: str, allow: str) -> bool:
    """Whether a command ``allow`` lets through may be one the open Bash rule ``ask`` asks
    about: at the plain claude the ask wins for it. On the safe side: a command head that is a
    string prefix counts (``Bash(rlx *)`` over ``Bash(rlx fleet ls:*)``), and so does a Bash
    allow whose command cannot be read (one that opens with ``*``). Another tool's allow never
    does."""
    shape = _bash_command(ask)
    if shape is None or _BASH_RULE.fullmatch(allow) is None:
        return False
    allowing = _bash_command(allow)
    if allowing is None:
        return True
    head, _ = shape
    theirs, opened = allowing
    return not head or theirs.startswith(head) or (opened and head.startswith(theirs))


def denying(account: ClaudeAccount, rules: Sequence[str]) -> list[str]:
    """The entries of ``account``'s own ``deny`` that :func:`catches` a command one of
    ``rules`` allows: what Claude Code refuses there whatever the allow says. Nothing when its
    settings.json is missing or does not read."""
    try:
        settings = read_settings(settings_path(account), "its own settings.json")
    except (SharingError, OSError):
        return []
    permissions = settings.get("permissions")
    deny = permissions.get("deny") if isinstance(permissions, dict) else None
    if not isinstance(deny, list):
        return []
    return [entry for entry in deny if isinstance(entry, str) and catches(entry, rules)]


def merged_permissions(
    own: Mapping[str, Any],
    shared: Mapping[str, Any],
    added_before: Mapping[str, Sequence[str]],
    *,
    clear_of: Sequence[str] = (),
    withheld: Sequence[str] = (),
) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """``own`` (a slot's parsed settings) with ``shared``'s (the plain claude's)
    :data:`PERMISSION_LISTS` merged in, and what this merge added, per list.

    The slot's own entries are what its lists hold less what the last merge added
    (``added_before``); they are kept first, as they are. Each of the plain claude's entries
    follows unless the slot already holds it, and a rule the slot itself puts in any of
    ``allow``, ``ask`` or ``deny`` is never added to another of them: the slot's own decision
    wins over the plain claude's. An entry the last merge added that the plain claude's no
    longer has is dropped. A ``permissions`` that is not an object, or a list in it that is
    not a list, is left as the slot has it. Every other key of ``own``, inside
    ``permissions`` and out, is kept as it is.

    That holds for a rule as written, string for string. Claude Code ranks deny over ask over
    allow whatever file a rule comes from, so a broader rule of the plain claude's still beats
    the slot's own narrower allow. ``clear_of`` are rlx's own allow rules in the slot (a Kimi
    slot's ``claude_provider.board_rules()``), which are rlx's, not the owner's decision:

    - they never count as decided against a plain ``deny`` or ``ask``: one string-equal to
      them (``Bash(aisquare task claim:*)``) is merged like any other;
    - a plain ``deny`` is always merged, whatever it catches: what the owner denied stays
      denied (Claude Code refuses it over the allow), and a launch says which board commands
      it stops (``account_provider``);
    - a plain ``ask`` on one group of board commands, one board command or part of one
      (``Bash(aisquare task:*)``, ``Bash(aisquare task done:*)``) is merged: the owner asked to
      be asked about it;
    - a plain ``ask`` broader than one of them (:func:`widens`: ``Bash``, ``Bash(*)``,
      ``Bash(aisquare:*)``, ``Bash(rlx *)``) is not merged: it was written for a person at
      the plain claude, and would stop every board command an unattended agent runs. Nor is
      a plain ``allow`` it was overriding there (:func:`overlaps`, rlx's own rules aside): a
      command like ``rlx fleet ls`` then has no rule on the slot and asks, as it does at the
      plain claude, rather than running on an allow the ask had held back.

    ``withheld`` are allow rules no merge gives the slot, the plain claude's or not (a Kimi
    slot's ``claude_provider.retired_board_rules``: ``Bash(aisquare team:*)`` runs any program
    there, with no reviewer to ask)."""
    mine = own.get("permissions", {})
    if not isinstance(mine, dict):
        return dict(own), {name: list(entries) for name, entries in added_before.items()}
    theirs = shared.get("permissions")
    theirs = theirs if isinstance(theirs, dict) else {}
    kept: dict[str, list[Any]] = {}
    for name in PERMISSION_LISTS:
        current = _entries(mine, name)
        if current is None:
            continue
        before = set(added_before.get(name, ()))
        kept[name] = [e for e in current if not (isinstance(e, str) and e in before)]
    rlx_own = set(clear_of)
    decided = {e for name in _RULE_LISTS for e in kept.get(name, ()) if isinstance(e, str)}
    # What the owner decided in the slot: rlx's own allow rules are not that, so a plain deny
    # or ask equal to one is merged (Claude Code then refuses it, or asks, over the allow).
    by_owner = {
        e
        for name in _RULE_LISTS
        for e in kept.get(name, ())
        if isinstance(e, str) and not (name == "allow" and e in rlx_own)
    }
    asked = [e for e in _entries(theirs, "ask") or [] if isinstance(e, str)]
    too_broad = [e for e in asked if widens(e, clear_of)] if clear_of else []
    lists: dict[str, list[Any]] = {}
    added: dict[str, list[str]] = {}
    for name, entries in kept.items():
        if name in ("ask", "deny"):
            taken = by_owner
        elif name == "allow":
            taken = decided
        else:
            taken = {e for e in entries if isinstance(e, str)}
        offered = [e for e in _entries(theirs, name) or [] if isinstance(e, str)]
        if name == "allow" and withheld:
            offered = [e for e in offered if e not in withheld]
        if name == "ask":
            offered = [e for e in offered if e not in too_broad]
        elif name == "allow" and too_broad:
            offered = [
                e for e in offered if e in rlx_own or not any(overlaps(ask, e) for ask in too_broad)
            ]
        new = [e for e in dict.fromkeys(offered) if e not in taken]
        if new:
            added[name] = new
        if entries or new or name in mine:
            lists[name] = [*entries, *new]
    merged = dict(own)
    if lists or "permissions" in own:
        merged["permissions"] = {**mine, **lists}
    return merged, added


def _added_before(record: Path) -> dict[str, list[str]]:
    """What the last merge into a slot added (:data:`MERGED_RECORD`); nothing when it has
    none, or none that reads."""
    try:
        loaded: Any = json.loads(record.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    added = loaded.get("added") if isinstance(loaded, dict) else None
    if not isinstance(added, dict):
        return {}
    return {
        name: [entry for entry in entries if isinstance(entry, str)]
        for name, entries in added.items()
        if name in PERMISSION_LISTS and isinstance(entries, list)
    }


def merge_permissions(
    account: ClaudeAccount,
    source: Path,
    *,
    own_rules: Sequence[str] = (),
    retired: Sequence[str] = (),
) -> bool:
    """Merge the permissions of ``source`` (the plain claude's settings.json) into
    ``account``'s own settings.json (:func:`merged_permissions`), and record what was added
    (:data:`MERGED_RECORD`); whether the file changed. Nothing else in it is touched, and
    nothing of ``source`` but its permission lists is read into it.

    ``own_rules`` are rules the slot allows itself (a Kimi slot's
    ``claude_provider.board_rules()``): made sure of in its own allow first, so they are never
    taken for the plain claude's, and kept clear of a plain ask broader than they are and of
    the plain allows that ask overrode (``clear_of``). A plain deny, or a narrower ask, is
    merged whatever it catches, one equal to a rule of theirs too. ``retired`` (rules the slot
    allowed itself once and no longer does) are taken out of its allow, and never merged in
    (``withheld``).

    :class:`SharingError` when ``source`` cannot be read or holds no JSON object, when the
    account's own cannot, and when the account's is a link (whatever it points to is not the
    slot's to write)."""
    shared = read_settings(source, "the plain claude's settings.json")
    target = settings_path(account)
    if target.is_symlink():
        raise SharingError("its settings.json is a link, not a file of its own")
    own = read_settings(target, "its own settings.json") if target.exists() else {}
    record = account.config_dir / MERGED_RECORD
    before = _added_before(record)
    mine = with_allowed(own, own_rules, retired=retired) if own_rules or retired else own
    merged, added = merged_permissions(mine, shared, before, clear_of=own_rules, withheld=retired)
    if merged == own and added == before:
        return False
    if merged != own:
        atomic.write_replacing(target, json.dumps(merged, indent=2) + "\n")
    atomic.write_replacing(record, json.dumps({"added": added}, indent=2) + "\n")
    return merged != own


def merged_into(account: ClaudeAccount) -> bool:
    """Whether the plain claude's permissions were ever merged into ``account``'s settings."""
    return (account.config_dir / MERGED_RECORD).is_file()


# --- skills, agents, commands, CLAUDE.md, plugins: one copy, linked (P2-W7, #198) ---------
#
# What an agent shares is its adapter's (``SharePart``, ``AgentAccounts.share_parts``); linking
# one is every agent's, so these take the part itself (Claude Code's, by name, for the callers
# that spell it).

PartState = Literal["shared", "own", "none", "elsewhere"]

#: ``os.symlink`` and, on Windows where that needs a privilege, a junction for a directory:
#: injected by tests, the junction path through CPython's own ``_winapi.CreateJunction``.
_platform: Callable[[], str] = lambda: os.name  # noqa: E731


def _part(part: SharePart | str) -> SharePart:
    """``part`` as the adapter declares it, and only if it is one that is linked: a name is
    Claude Code's (``AgentAccounts.share_parts``, ``agent_adapters.claude_shared``), as the
    operator writes it.

    A merged part (``how="merge"``, an entry of ``""``) is no entry of any home: let through
    to :func:`link_part`, it would name the config dir itself and rename the slot's whole
    home aside. So every function below refuses it here, whoever forgot to ask."""
    if isinstance(part, str):
        from aisquare.core.agent_adapters import get_adapter
        from aisquare.core.claude_accounts import AGENT

        accounts = get_adapter(AGENT).accounts
        found = next(
            (p for p in (accounts.share_parts if accounts else ()) if p.name == part), None
        )
        if found is None:
            raise SharingError(f"Claude Code shares no part called {part}")
        part = found
    if part.how != "link":
        raise SharingError(f"{part.name} is {part.how}d, not linked: it has no entry to link")
    if not part.entry:
        raise SharingError(f"{part.name} names no entry in the agent's home to link")
    return part


def part_entry(config_dir: Path, part: SharePart | str) -> Path:
    return config_dir / _part(part).entry


def part_state(config_dir: Path, part: SharePart | str, source_dir: Path) -> PartState:
    """``shared`` when the entry links to the plain home's, ``elsewhere`` when it links to
    anything else, ``own`` when it is a real file or directory, ``none`` when absent. Any
    agent's part (:class:`~aisquare.core.agent_adapters.types.SharePart`); a name is Claude
    Code's."""
    entry = part_entry(config_dir, part)
    if _is_link(entry):
        same = os.path.realpath(entry) == os.path.realpath(part_entry(source_dir, part))
        return "shared" if same else "elsewhere"
    return "own" if os.path.lexists(entry) else "none"


def _written_target(link: Path) -> str:
    """Where ``link`` points, as written: Windows reads a link back with the extended-length
    ``\\\\?\\`` prefix (``\\\\?\\C:\\Users\\...``), which no operator typed."""
    target = os.readlink(link)
    if target.startswith("\\\\?\\UNC\\"):  # a share reads back as \\?\UNC\server\...
        return "\\\\" + target.removeprefix("\\\\?\\UNC\\")
    return target.removeprefix("\\\\?\\")


def _is_link(path: Path) -> bool:
    """A symlink, or on Windows a junction (which ``islink`` does not see), by its own
    ``lstat`` (:func:`paths.is_link_or_junction`): a junction by its reparse tag, which Python
    3.11's ``lstat`` has too, where ``os.path.isjunction`` is 3.12's (JF1). ``False`` where it
    cannot be looked at, as ``os.path.islink`` says."""
    try:
        return paths.is_link_or_junction(os.lstat(path))
    except (OSError, ValueError):
        return False


def link_part(
    config_dir: Path, part: SharePart | str, source_dir: Path, *, now: datetime
) -> Path | None:
    """Make ``config_dir``'s entry for ``part`` the plain home's; the copy of its own kept.

    Move-then-link: the slot's own file or directory is RENAMED beside itself as
    ``<entry>.own-<UTC stamp>`` (never written over: ``-2``, ``-3`` on), then the link
    is made. The plain claude's entry is created empty when it has none (a directory),
    so the slot follows whatever is added there later; a ``CLAUDE.md`` it has none of is
    refused instead, since an empty one would hide the slot's own. Already shared: a
    no-op, ``None``. An entry linked anywhere else is the operator's and is refused
    (:class:`SharingError`). Windows: a junction for a directory, and a ``CLAUDE.md`` is
    COPIED (no link without a privilege): it stops following the plain claude's.
    """
    entry = part_entry(config_dir, part)
    source = part_entry(source_dir, part)
    state = part_state(config_dir, part, source_dir)
    if state == "shared":
        return None
    if state == "elsewhere":
        raise SharingError(
            f"its {entry.name} links to {_written_target(entry)} — not ours to replace"
        )
    is_dir = _part(part).is_dir
    if is_dir:
        source.mkdir(parents=True, exist_ok=True)
        if state == "own" and entry.is_dir():
            # What the slot has and the plain claude lacks goes there first, never over an
            # entry it has: linked to an empty directory, a slot's own skills vanished from
            # it (review of #360). Its own stays kept beside it as well.
            _seed(entry, source)
    elif not source.is_file():
        raise SharingError(f"the plain home has no {source.name} to share")
    kept: Path | None = None
    if state == "own":
        kept = _free_beside(entry, f"{entry.name}.own-{now:%Y%m%dT%H%M%SZ}")
        os.replace(entry, kept)
    try:
        _make_link(source, entry, is_dir=is_dir)
    except OSError:
        if kept is not None:  # put it back: the slot keeps what it had
            os.replace(kept, entry)
        raise
    return kept


def _seed(own: Path, shared: Path) -> None:
    """Copy each entry of ``own`` that ``shared`` has no entry of that name for, a link as a
    link. A Windows junction is one too: ``is_symlink`` says it is none and ``copytree`` goes
    into one on purpose, so the plain home was given a copy of what it leads to (JF2). Each is
    linked again to where it leads, as the share links (:func:`_make_link`)."""
    for item in sorted(own.iterdir()):
        target = shared / item.name
        if target.exists() or target.is_symlink():
            continue
        if _is_junction(item):
            _link_again(item, target)
        elif item.is_dir() and not item.is_symlink():
            _copy_tree_keeping_links(item, target)
        else:
            shutil.copy2(item, target, follow_symlinks=False)


def _is_junction(path: Path) -> bool:
    """A Windows junction: a link by its own ``lstat`` (:func:`paths.is_link_or_junction`)
    that is no symbolic link."""
    try:
        info = os.lstat(path)
    except (OSError, ValueError):
        return False
    return paths.is_link_or_junction(info) and not stat.S_ISLNK(info.st_mode)


def _link_again(junction: Path, entry: Path) -> None:
    """A link at ``entry`` to where ``junction`` leads, as the share makes one."""
    _make_link(Path(_written_target(junction)), entry, is_dir=True)


def _copy_tree_keeping_links(source: Path, target: Path) -> None:
    """``copytree`` keeping each link as a link (``symlinks``), each Windows junction too:
    left out of the copy, and linked again where it was (:func:`_link_again`)."""
    junctions: list[Path] = []

    def leave_junctions(folder: str, names: list[str]) -> list[str]:
        here = Path(folder)
        left = [name for name in names if _is_junction(here / name)]
        junctions.extend(here / name for name in left)
        return left

    shutil.copytree(source, target, symlinks=True, ignore=leave_junctions)
    for junction in junctions:
        _link_again(junction, target / junction.relative_to(source))


def unlink_part(config_dir: Path, part: SharePart | str, source_dir: Path) -> Path | None:
    """Undo :func:`link_part`: remove the link and put the newest kept copy back; the copy
    restored, or ``None`` when the slot had none of its own (or was not linked)."""
    entry = part_entry(config_dir, part)
    if part_state(config_dir, part, source_dir) != "shared":
        return None
    _remove_link(entry)
    kept = sorted(
        entry.parent.glob(f"{entry.name}.own-*"), key=lambda p: (p.stat().st_mtime, p.name)
    )
    if not kept:
        return None
    os.replace(kept[-1], entry)
    return entry


def _free_beside(path: Path, name: str) -> Path:
    counter = 1
    while True:
        candidate = path.with_name(name if counter == 1 else f"{name}-{counter}")
        if not os.path.lexists(candidate):
            return candidate
        counter += 1


def _make_link(source: Path, entry: Path, *, is_dir: bool) -> None:
    try:
        os.symlink(source, entry, target_is_directory=is_dir)
        return
    except OSError:
        if _platform() != "nt":
            raise
    if is_dir:
        _junction(source, entry)
    else:
        shutil.copy2(source, entry)


def _junction(source: Path, entry: Path) -> None:
    """A directory junction (Windows): no privilege needed, unlike a symlink."""
    import importlib

    # CPython's own Windows module, by name: it exists nowhere else, so the type checker
    # on another platform sees no such attribute.
    winapi: Any = importlib.import_module("_winapi")
    winapi.CreateJunction(str(source), str(entry))


def _remove_link(entry: Path) -> None:
    if os.path.isdir(entry) and not os.path.islink(entry):
        os.rmdir(entry)  # a junction: rmdir removes the link, never the target's contents
    else:
        os.unlink(entry)


# --- memory: one directory per project, outside every .claude path (P2-W7) -----------------

MEMORY_INDEX = "MEMORY.md"


def memory_key(cwd: Path) -> str:
    """The project key Claude Code files a folder's transcripts and memory under:
    ``projects/<key>/``, the folder's path with every character but a letter or a digit a
    ``-`` (measured: ``/private/tmp/x.y`` is ``-private-tmp-x-y``)."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(cwd))


def merge_memory(sources: Iterable[tuple[str, Path]], target: Path) -> list[tuple[str, str]]:
    """Merge each ``(label, memory dir)`` into ``target``: nothing is ever overwritten.

    A file ``target`` lacks is copied; one with the same bytes is skipped; one that
    differs is kept as ``<stem>.<label><suffix>`` beside it. ``MEMORY.md`` (the index
    Claude Code reads first) is merged by line, each line once, in first-seen order.
    Returns ``(label, note)`` for each file kept under another name.
    """
    notes: list[tuple[str, str]] = []
    target.mkdir(parents=True, exist_ok=True)
    for label, source in sources:
        if not source.is_dir():
            continue
        for item in sorted(source.rglob("*")):
            if not item.is_file():
                continue
            relative = item.relative_to(source)
            dest = target / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            if relative.as_posix() == MEMORY_INDEX:
                _merge_lines(item, dest)
                continue
            if not dest.exists():
                shutil.copy2(item, dest)
            elif dest.read_bytes() != item.read_bytes():
                kept = _kept_name(dest, label, item.read_bytes())
                if kept is not None:
                    shutil.copy2(item, kept)
                    notes.append((label, f"{relative} differed: kept as {kept.name}"))
    return notes


def _kept_name(dest: Path, label: str, body: bytes) -> Path | None:
    """Where a differing ``dest`` from ``label`` is kept: ``<stem>.<label><suffix>``, then
    ``<stem>.<label>-2<suffix>`` and on, so a note stays a ``.md`` Claude Code reads (review
    of #360: ``note.slotb.md-2``); ``None`` when one of them already holds these bytes."""
    counter = 1
    while True:
        tag = label if counter == 1 else f"{label}-{counter}"
        candidate = dest.with_name(f"{dest.stem}.{tag}{dest.suffix}")
        if not candidate.exists():
            return candidate
        if candidate.read_bytes() == body:
            return None
        counter += 1


def _merge_lines(source: Path, dest: Path) -> None:
    """``source``'s lines ``dest`` lacks, after it, each once; blank lines are the index's
    layout and are kept, not deduplicated away (review of #360)."""
    have = dest.read_text(encoding="utf-8").splitlines() if dest.exists() else []
    seen = {line for line in have if line.strip()}
    added: list[str] = []
    for line in source.read_text(encoding="utf-8").splitlines():
        if line.strip():
            if line in seen:
                continue
            seen.add(line)
        added.append(line)
    while added and not added[0].strip():
        added.pop(0)
    while added and not added[-1].strip():
        added.pop()
    if added or not dest.exists():
        lines = have + added
        dest.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
