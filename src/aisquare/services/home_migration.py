"""The move of a home from before 0.10.2 to the new layout (#31, H2): ``~/.aisquare`` to
``~/.rlx``, or a home ``RLX_HOME``/``AISQUARE_HOME`` names in place, as docs/home-layout.md lays
it out.

WHEN: only when asked, by ``rlx upgrade`` (and the app's Update, which runs it) and its hidden
``rlx move-home``; never on an ordinary command's start (the manager's condition 1 on #31).
An old home keeps working as it is until then (H1).

ONLY WHEN THE HOME IS QUIET (:func:`running_on_home`): no rlx on it, no fleet agent of any of
its projects that may still run, no live pane on rlx's tmux server or one a launch record names,
no watcher, no Remote served from another process, no ``rlx launch`` waiting. Otherwise it
refuses, naming each, and nothing is touched.

HOW: every step is a rename on the same volume (never a copy and a delete) or a rewrite of what
holds a path, written down first in a journal kept in the home (:class:`Journal`,
``backups/home-migration/journal.json``), so a crash at any step resumes on the next run, or rolls
back. The steps, in order:

1. ``backup``: the store, checkpointed, copied by SQLite's backup API into the journal's folder,
   where it stays until the next release; and what a replay may start from today (the fleet rows
   whose launch records place them) and which managed accounts are signed in.
2. ``keychain``: on macOS, each managed Claude Code slot's login is copied to the Keychain item
   its new place names (``core.claude_accounts.keychain_service``), as Claude Code writes one,
   through ``security -i`` on its stdin, and read back by Claude Code's own lookup: the same
   bytes, or the move stops. A login too long for that line is never put on a command line: the
   slot is pinned to its old item's name instead (``core.claude_accounts.keychain_pin``).
3. ``move``: each old name at the home's top renamed to its new place (``paths.MOVES``); in a
   named home the store goes last, as the rename that makes it read as new; the default home
   then renames ``~/.aisquare`` to ``~/.rlx``, the rename that makes it read as new.
4. ``rewrite``: the paths the store, ``agents.json``, ``state.json``, ``config.toml`` and
   ``remote.json`` hold, in one transaction for the store; and every launch record re-issued by
   the seal code itself (``core.launch_seal.reissue``) with its paths moved. Each file is copied
   aside first.
5. ``check``: every fleet row whose replay was allowed before is allowed now, by the same check
   (``services.fleet._replay_refusal``, never loosened), and every account signed in before is
   signed in now; otherwise the move rolls back whole.
6. ``hooks``: each managed account's hooks written again for its new place (``agents
   refresh-hooks``, which records Codex's trust of them), or the paths in its settings moved.
7. ``link``: ``~/.aisquare`` left as a link to ``~/.rlx`` for one release (POSIX; a junction on
   Windows), so a stale reference (a shell snapshot, a script) still finds the home.
8. ``forget``: the old Keychain items deleted.
9. ``done``.

ROLLBACK is defined for every step before 8 (:func:`roll_back_move`): the link removed, each file
copied aside put back (every file a hook refresh writes among them), the store restored from its
backup, each rename reversed, the root's first, and the Keychain copies deleted and the pins
taken away, so the home is as it was. The roll-back is journaled too, phase by phase
(:data:`UNDO_PHASES`), so a crash during it is finished by the next run. A failure at any step
rolls back on its own; a crash leaves the journal, and the next run resumes (or ``--rollback``
rolls back). Only step 8 and after are forward-only: once the old items are deleted, the move
only goes on. A move back to a release before 0.10.2 after it finds no ``context.db`` in
``~/.aisquare`` and starts empty (:data:`DOWNGRADE_GAP`).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NoReturn

from pydantic import BaseModel, Field, ValidationError

from aisquare.core import claude_accounts as accounts_core
from aisquare.core import launch_seal, paths
from aisquare.core import program as prog
from aisquare.core.atomic import write_replacing
from aisquare.core.locking import acquire, open_lock_file, unlock
from aisquare.core.version import release_name
from aisquare.models import ClaudeAccount

if TYPE_CHECKING:
    from aisquare.core.daemons import Daemon
    from aisquare.core.tmux import TmuxServer

JOURNAL_VERSION = 1
FOLDER: tuple[str, ...] = paths.MOVE_JOURNAL[:-1]
"""The move's own folder under the home: its journal, the store's copy from before it, and each
file it rewrote as it was. Kept until the next release (the manager's condition 6 on #31)."""
JOURNAL_NAME = paths.MOVE_JOURNAL[-1]
JOURNAL_COPY = "journal-copy.json"
"""A second copy of the journal beside it, written after it each time. A journal that cannot be
read (a disk's rot, another writer) is taken up from its copy, which is the journal as it was or
one write behind it: the home as after a crash just before that write, which every step resumes
from (the reviewer's MAJOR 1, round 5: ``rlx move-home`` finishes it, so no one is told to move
a part-way move's journal aside)."""
STEPS = ("backup", "keychain", "move", "rewrite", "check", "hooks", "link", "forget", "done")
"""The journal's steps, in order (the module's docstring)."""
UNDO_PHASES = ("link", "aside", "store", "root", "renames", "made", "keychain", "folder")
"""A roll-back's phases, in order: each is written down once done, and each within it (a file put
back, a rename reversed) as it is done, so the next run finishes it where it stopped."""
FORWARD_ONLY = "forget"
"""The first step after which the move cannot be rolled back: the old Keychain items go."""
FIRST_RELEASE = "0.10.2"
"""The first release that reads a home in the new layout."""
DOWNGRADE_GAP = (
    f"rlx before {FIRST_RELEASE} keeps its home in ~/.aisquare, in the old layout: run after "
    "the move, it finds no context.db there and starts empty, so do not move back to one"
)
"""What a move back costs after the move (the manager's condition 7 on #31)."""
STORE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("project", "root"),
    ("project", "linked_repos"),
    ("fleet_agent", "cwd"),
    ("fleet_agent", "launch_spec"),
    ("fleet_agent", "first_prompt"),
    ("fleet_agent", "socket_path"),
    ("team_session", "transcript_path"),
    ("team_session", "account"),
    ("usage_session", "transcript_path"),
    ("claude_account", "config_dir"),
    ("agent_account", "config_dir"),
    ("project_explainability", "key_path"),
    ("brief", "data"),
    ("repo_profile", "root"),
    ("project_setting", "value"),
    ("ui_state", "value"),
    ("team_meta", "value"),
    ("metric", "snapshot_ref"),
)
"""The store's columns that hold a path, or a value with one in it (a launch spec, a brief, a
setting): each path under the old home is moved. The rest (notes, entries, prompts) is prose,
left as written and counted (:attr:`Moved.left`): ``~/.aisquare``'s link keeps a path in it
working for one release."""
HOME_FILES: tuple[Callable[[], Path], ...] = (
    paths.agents_registry_path,
    paths.state_path,
    paths.config_path,
    paths.remote_state_path,
)
"""The home's own files that may hold a path under it, asked of ``core.paths`` once the home is in
the new layout: the connected agents' directories, the accounts' and roles' directories in
config."""


NOT_MOVED = "the home was not moved: "
"""How ``rlx move-home`` begins a refusal that left the home as it was."""

STILL_PART_WAY = "the home's move is still part-way: "
"""How ``rlx move-home`` begins a refusal of a run that took up a move left part-way and could
not finish it (#75's MINOR C): the home is half moved, never "not moved", and the next run of
the move finishes it. ``services.lifecycle`` takes either off what the mover said."""


class MigrationRefused(Exception):
    """The move would not start: the home is not quiet, or it cannot be moved as it stands.
    Nothing was touched."""

    def __init__(self, reason: str, running: Sequence[str] = ()) -> None:
        super().__init__(reason)
        self.reason = reason
        self.running = tuple(running)
        self.resumed: list[str] = []
        """What a move that paused brought back before it refused."""
        self.part_way = False
        """The home's move was part-way and still is (:func:`_hold_part_way`): the home is
        not as it was, and the next run of the move finishes it (#75's MINOR C)."""


class MigrationFailed(Exception):
    """A step failed. ``rolled_back``: the home is as it was before the move; else the journal
    holds where it stopped, and the next run resumes it."""

    def __init__(self, reason: str, *, rolled_back: bool) -> None:
        super().__init__(reason)
        self.reason = reason
        self.rolled_back = rolled_back
        self.resumed: list[str] = []
        """What a move that paused brought back on the home as the failure left it."""
        self.part_way = False
        """Left part-way and held so (:func:`_hold_part_way`): its reason says what stays
        stopped until the next run of the move finishes it."""


# --- the journal -------------------------------------------------------------------------------


class Rename(BaseModel):
    """One rename, by the names under the home's root: written before it is made."""

    source: list[str]
    target: list[str]
    done: bool = False
    skipped: bool = False
    """Nothing was there to rename when its turn came."""
    undone: bool = False
    """Reversed by a roll-back."""


class Copied(BaseModel):
    """One Keychain item copied to the name the slot's new place hashes to."""

    agent: str
    slot: int
    account: str
    old: str
    new: str
    state: Literal["planned", "copying", "copied", "absent", "pinned", "forgotten"] = "planned"
    """``pinned``: too long to copy without a command line, so the slot is pinned to its old
    item's name instead (``core.claude_accounts.keychain_pin``), and nothing is copied."""
    existed: bool = False
    """The new item was there before, holding the same login: a roll-back leaves it."""


class Aside(BaseModel):
    """A file the move rewrote, copied aside first: where it is (by its names under the root,
    in the new layout) and where its copy is (under :data:`FOLDER`)."""

    place: list[str]
    copy_at: list[str]
    tree: bool = False
    created: bool = False
    """The move made the file (a hook refresh's trust record): a roll-back removes it."""
    restored: bool = False


class Journal(BaseModel):
    """What the move did so far, kept in the home it moves (:data:`FOLDER`), so it goes with the
    home's last rename and the next run finds it there.

    Rollback is defined at every step before :data:`FORWARD_ONLY` (:func:`roll_back_move`): the link
    removed, each file in :attr:`aside` put back, the store restored from its backup, each
    rename in :attr:`renames` reversed (the root's first), and each Keychain copy in
    :attr:`items` deleted and each pin taken away; each phase written down in :attr:`undone`.
    A check that fails after the rewrite (step ``check``: the fleet rows whose replay is allowed
    not the same as before, or an account signed out) rolls back whole. From
    :data:`FORWARD_ONLY` on (the old Keychain items deleted) the move only goes on."""

    version: int = JOURNAL_VERSION
    old_root: str
    new_root: str
    named: bool
    spellings: list[str]
    """The old root as a stored path may spell it (as given, resolved; ``~/.aisquare``)."""
    started_at: datetime
    steps: list[str] = Field(default_factory=list)
    """The steps done, in order."""
    forgetting: bool = False
    """Step :data:`FORWARD_ONLY` began: no roll-back from here."""
    rolling_back: bool = False
    undone: list[str] = Field(default_factory=list)
    """The roll-back's phases done (:data:`UNDO_PHASES`), so a crash in it is finished, never
    begun again over what it already put back (the tester's blocker 2 on #31)."""
    in_flight: int | None = None
    """The rename a crash may have stopped between making it and writing it down, as the
    roll-back found it when it began."""
    renames: list[Rename] = Field(default_factory=list)
    renames_planned: bool = False
    """:attr:`renames` was listed, from the home as it stood when the step began (the backup
    before it may have made a folder the home did not have, as any command does)."""
    made: list[list[str]] = Field(default_factory=list)
    """The folders the renames made for their targets, outermost first."""
    flipped: bool = False
    """The default home's root renamed (``~/.aisquare`` to ``~/.rlx``)."""
    linked: bool = False
    items: list[Copied] = Field(default_factory=list)
    aside: list[Aside] = Field(default_factory=list)
    accepted: list[str] = Field(default_factory=list)
    """The fleet rows whose replay was allowed before the move."""
    signed_in: list[str] = Field(default_factory=list)
    """The managed accounts signed in before the move (``agent:slot``)."""
    notes: list[str] = Field(default_factory=list)
    left: list[str] = Field(default_factory=list)

    @property
    def root(self) -> Path:
        """Where the home is now: the old root until the default home's root is renamed."""
        return Path(self.new_root if self.flipped else self.old_root)


def _move_folder(root: Path) -> Path:
    return root.joinpath(*FOLDER)


def _move_journal_path(root: Path) -> Path:
    return _move_folder(root) / JOURNAL_NAME


def _save_move_journal(journal: Journal) -> None:
    path = _move_journal_path(journal.root)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = journal.model_dump_json(indent=1) + "\n"
    for target in (path, path.with_name(JOURNAL_COPY)):
        _set_aside_unless_a_file(target)
        write_replacing(target, body, keep_mode=False)


ASIDE_MARK = ".unreadable-"
"""What a non-file at a journal's path is renamed aside with: ``journal.json.unreadable-<when>``."""


def _set_aside_unless_a_file(path: Path) -> None:
    """Whatever is at ``path`` that is not a regular file (a folder, a link, a FIFO) renamed
    aside beside it, ``<name>.unreadable-<when>``, and never deleted: no replace can go over
    it (``IsADirectoryError``), and the other of the two paths holds the journal (the tester's
    round-6 repros, #3173)."""
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return
    if stat.S_ISREG(mode):
        return
    when = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    os.rename(path, path.with_name(f"{path.name}{ASIDE_MARK}{when}"))


def _read_journal(path: Path) -> Journal | None:
    """The journal at ``path``, or ``None`` when it cannot be read as one."""
    try:
        journal = Journal.model_validate_json(paths.read_regular_text(path))
    except (OSError, ValueError, RecursionError):  # a ValidationError is a ValueError
        return None
    # A newer rlx's is not this one's to take up (the reviewer's m1, round 6): its fields
    # past this release's are dropped in the reading, and it would be resumed without them.
    return None if journal.version > JOURNAL_VERSION else journal


def _unfinished_move(root: Path) -> Journal | None:
    """The journal of a move of the home at ``root`` that has not finished, or ``None``. Read
    as ``paths.unfinished_home_move`` reads it, which every other command asks first: one that
    cannot be read, holds no journal, or is a newer rlx's is unfinished there too, so it is
    refused here (:func:`journal_refusal`), saying the way out. Read as none, it locked a
    person out for good: every command refused, and the move said there was nothing to do
    (the reviewer's round-3 MAJOR 2)."""
    path = _move_journal_path(root)
    if paths.unfinished_home_move_at(root) is None:
        return None
    why = journal_refusal(path)
    if why is not None:
        raise MigrationRefused(why)
    # Readable, or else its copy is (:data:`JOURNAL_COPY`): the run that takes it up writes the
    # journal again from it (:func:`_move_quiet_home`).
    journal = _read_journal(path) or _read_journal(path.with_name(JOURNAL_COPY))
    if journal is None:  # gone unreadable since: refused as it now reads
        raise MigrationRefused(journal_refusal(path) or "the move's journal could not be read")
    return journal


def journal_refusal(path: Path) -> str | None:
    """Why the unfinished move whose journal is ``path`` cannot be taken up by this rlx, with
    the way out; ``None`` for one it can finish or roll back."""
    try:
        text = paths.read_regular_text(path)  # a FIFO there never blocks
        loaded: Any = json.loads(text)
    except (OSError, ValueError, RecursionError) as exc:  # bytes not UTF-8 are a ValueError
        return _unless_its_copy_reads(path, exc)
    version = loaded.get("version") if isinstance(loaded, dict) else None
    if isinstance(version, int) and version > JOURNAL_VERSION:
        # Read before its shape: a newer release's journal may hold what this one lacks.
        return _newer_rlx_s(path, version)
    try:
        Journal.model_validate_json(text)
    except ValidationError as exc:
        return _unless_its_copy_reads(path, exc)
    return None


def _newer_rlx_s(path: Path, version: int) -> str:
    """The refusal of a newer rlx's unfinished move: never taken up by this one."""
    said = (
        f"a newer rlx's move of this home is unfinished (its journal is version "
        f"{version}): finish it with that release, or roll it back with it"
    )
    if _home_shows(path) == NOTHING_MOVED:
        said += (
            f"; the home shows nothing moved yet, so moving {paths.shown(path)} aside also "
            "lets this rlx run"
        )
    return said


def _unless_its_copy_reads(path: Path, exc: Exception) -> str | None:
    """``None`` when the journal's copy (:data:`JOURNAL_COPY`) can be taken up in its place;
    else why the move cannot be, with the way out the home's state allows. A newer rlx's copy
    is that release's move, refused as one (the reviewer's m1, round 6)."""
    copy = path.with_name(JOURNAL_COPY)
    try:
        loaded: Any = json.loads(paths.read_regular_text(copy))
    except (OSError, ValueError, RecursionError):
        loaded = None
    version = loaded.get("version") if isinstance(loaded, dict) else None
    if isinstance(version, int) and version > JOURNAL_VERSION:
        return _newer_rlx_s(path, version)
    if _read_journal(copy) is not None:
        return None
    return _unreadable_journal(path, exc)


#: Where a person reads how to tell, from the home itself, whether a move finished.
JOURNAL_DOCS = "docs/home-layout.md, “A journal rlx cannot read”"


NOTHING_MOVED, PART_WAY, MOVED = "nothing moved", "part-way", "moved"
"""What a home shows of its move, read from its top (:func:`_home_shows`)."""

_NEW_FOLDERS = ("accounts", "logs", "remote")
"""Folders at a home's top that only the new layout has. ``run/``, ``fleet/``, ``cache/`` and
``backups/`` are made in both layouts, so they tell nothing."""


def _home_shows(path: Path) -> str | None:
    """What the home whose move journal is ``path`` shows: :data:`NOTHING_MOVED` (no rename's
    target there, and no folder only the new layout has), :data:`PART_WAY` (that, and old names
    still at its top), :data:`MOVED` (no old name left: renamed, though a step after the
    renames may be left); ``None`` when its top cannot be listed. Each rename's target is there
    from the first rename on, a lock file into ``run/locks`` included (the reviewer's MAJOR 1,
    round 5: the store renames last, so its name told nothing)."""
    root = path.parents[len(FOLDER)]
    try:
        names = os.listdir(root)
    except OSError:
        return None
    old = any(paths.new_place(name) is not None for name in names)
    new = any(os.path.lexists(root.joinpath(*place)) for _, place in paths.MOVES) or any(
        os.path.isdir(root / folder) for folder in _NEW_FOLDERS
    )
    if not new:
        return NOTHING_MOVED
    return PART_WAY if old else MOVED


def _unreadable_journal(path: Path, exc: Exception) -> str:
    """Why neither the journal nor its copy can be taken up, and the one way out that is safe
    for what the home shows: only a home that shows nothing moved is told to move it aside."""
    if os.path.islink(path) and not os.path.exists(path):  # neither raises
        why = "a link to nothing"
    elif isinstance(exc, OSError) and exc.strerror:
        why = exc.strerror
    else:
        why = type(exc).__name__
    said = f"the home's move left a journal this rlx cannot read ({why}): {paths.shown(path)}. "
    if isinstance(exc, PermissionError):
        return said + (
            f"This user may not read it: make {paths.shown(path.parent)} readable again, and "
            "rlx takes the move up from it"
        )
    shows = _home_shows(path)
    if shows == NOTHING_MOVED:
        return said + (
            "The home shows nothing moved yet (no name in the new layout's places): move that "
            "file aside, and rlx runs again"
        )
    if shows is None:
        return said + (
            f"rlx cannot look into the home to tell how far the move got: see {JOURNAL_DOCS}"
        )
    state = "part-way" if shows == PART_WAY else "made, though maybe not finished"
    return said + (
        f"The home shows the move {state}, and its journal's copy cannot be read either, so "
        f"rlx cannot finish it or put it back by itself: leave the home as it is, and see "
        f"{JOURNAL_DOCS}"
    )


# --- where the home goes -----------------------------------------------------------------------


@dataclass(frozen=True)
class Plan:
    """The move a home needs: where it is, where it goes, and what is renamed."""

    old_root: Path
    new_root: Path
    named: bool
    renames: tuple[tuple[str, tuple[str, ...]], ...]
    """Each name at the old root's top and its place in the new layout."""
    journal: Journal | None = None
    """An unfinished move's journal: the next run resumes it."""

    @property
    def shown(self) -> str:
        """The move in words: ``~/.aisquare → ~/.rlx`` or ``<home>, in place``."""
        if self.named:
            return f"{paths.shown(self.old_root)}, in place"
        return f"{paths.shown(self.old_root)} → {paths.shown(self.new_root)}"


def planned_move() -> Plan | None:
    """The move this process's home needs (:func:`paths.home_of`), or ``None``: a home in the new
    layout with no unfinished move, or no home at all. Reads only. Raises
    :class:`MigrationRefused` for a home that cannot be moved as it stands: both ``~/.aisquare``
    and ``~/.rlx`` there, or a place in the new layout taken already."""
    default = _names_the_default_home()
    root, layout = paths.home_of(_without_home_variables() if default else None)
    named = paths.named_home() is not None and not default
    unfinished = _unfinished_move(root)
    if unfinished is not None:
        if not unfinished.named:
            # Found where it lies: under ~/.rlx, the root's rename was made, whatever a crash
            # between that rename and its line in the journal left the journal saying.
            unfinished.flipped = root == Path(unfinished.new_root)
        return Plan(
            Path(unfinished.old_root),
            Path(unfinished.new_root),
            unfinished.named,
            (),
            unfinished,
        )
    if layout == paths.NEW:
        old = Path.home() / paths.OLD_HOME_NAME
        # ~/.aisquare the move's link to ~/.rlx is no second home: a junction on Windows
        # without Developer Mode, which is_symlink says is none (JF1).
        if not named and root.is_dir() and old.is_dir() and not _a_link(old):
            raise MigrationRefused(
                f"both {paths.shown(old)} and {paths.shown(root)} are here: rlx uses "
                f"{paths.shown(root)}, and {paths.shown(old)} is left as it is"
            )
        return None
    if not root.is_dir():
        return None
    new_root = root if named else Path.home() / paths.HOME_NAME
    if not named and os.path.lexists(new_root):
        raise MigrationRefused(f"{paths.shown(new_root)} is there already")
    renames: list[tuple[str, tuple[str, ...]]] = []
    taken: list[str] = []
    for name in sorted(os.listdir(root)):
        place = paths.new_place(name)
        if place is None:
            continue
        target = root.joinpath(*place)
        if os.path.lexists(target) and not _an_empty_folder(target):
            taken.append(f"{name} (its place, {'/'.join(place)}, holds files already)")
        renames.append((name, place))
    if taken:
        raise MigrationRefused(f"{paths.shown(root)} cannot be laid out anew: {'; '.join(taken)}")
    return Plan(root, new_root, named, tuple(renames))


def _an_empty_folder(path: Path) -> bool:
    try:
        return path.is_dir() and not path.is_symlink() and not any(path.iterdir())
    except OSError:
        return False


# --- is the home quiet -------------------------------------------------------------------------


def running_on_home(*, but_the_service: bool = False) -> list[str]:
    """What runs on this home, each named with how it is stopped; ``[]`` for a quiet home (the
    manager's condition 2 on #31: the whole home, every project's). Reads only, and writes
    nothing: what cannot be asked is said as running, so a home that cannot be told quiet is
    not moved."""
    from aisquare.core import instance_scan, instances, launchers
    from aisquare.services import lifecycle, watch

    found: list[str] = []
    roll = instances.roll(prune=False)
    mine = instances.this_instance()
    for instance in roll.live:
        if but_the_service and instance.kind == "service":
            continue  # the move stops it, and starts it again after
        if mine is None or instance.id != mine.id:
            found.append(f"{instance.label}: quit it")
    for unread in roll.unreadable:
        found.append(f"an rlx this release cannot read (pid {unread.pid or '?'}): quit it")
    registered = {instance.pid for instance in roll.live}
    for ui in instance_scan.unregistered_uis(registered):
        found.append(f"rlx (pid {ui.pid}): quit it")
    live, _unlistened, fleet_error = lifecycle.running_fleet()
    if fleet_error is not None:
        found.append(f"the fleet, which could not be read ({fleet_error})")
    shut_down = prog.shell_advice(f" ({prog.word()} fleet shutdown --all)")
    found += [f"fleet agent {label}: stop it{shut_down}" for label in live]
    found += _rlx_server_panes()
    watcher = watch.running_pid()
    if watcher is not None:
        pid = f"pid {watcher}" if watcher > 0 else "its pid unknown"
        found.append(
            f"the watcher ({pid}): stop it{prog.shell_advice(f' ({prog.word()} watch --stop)')}"
        )
    remote = lifecycle.running_remote()
    if remote is not None:
        found.append(f"Remote, on in {remote}: turn it off")
    found += [f"{label}: end it" for label in lifecycle.running_launchers()]
    # The agents `rlx launch` became (POSIX exec), on a managed slot or the plain one: their
    # hooks write into the home and their login is refreshed in the Keychain item step 8
    # deletes (the reviewer's M4 on #31).
    found += [f"{session.label}: end it" for session in launchers.exec_sessions()]
    # A later release's process holding its lock under the home's `daemons/`: found up front
    # (`what_pauses`), and here too, for the check after the pause, a roll-back and the cache's
    # drop, as one may start between them (the reviewer's NIT 5 on #758, round 2).
    found += _later_daemons(paths.home_of()[0])
    return found


def _rlx_server_panes(but: Collection[str] = (), *, watcher: bool = False) -> list[str]:
    """The live panes on rlx's tmux server (today's config's socket) and on each server a
    launch record names, but the one this process runs in: anything on rlx's own server may
    run under the home (a fleet window, a sign-in, an editor). And but the windows the launch
    records of the fleet rows ``but`` place, each on its own server: the agents the move
    pauses itself, so what is left is what it cannot pause (:func:`what_pauses`, before it
    pauses anything; review of #758, MINOR 2). And, with ``watcher`` (the move stops the
    watcher that runs on the home), but the watcher's own window: ``watch --detach`` runs it
    in session ``asq-watch`` on the fleet's server (``watch.DETACHED_SESSION``), and its stop
    kills that session, so it is the watcher the move pauses, not a pane it cannot (the
    tester's MAJOR on #758, round 2: the owner's watcher runs so, and every entry refused)."""
    from aisquare.core import config as config_core
    from aisquare.core.tmux import TmuxError, TmuxUnavailable, asking_server
    from aisquare.services import watch

    servers: dict[tuple[str, str | None], None] = {}
    try:
        servers[(config_core.load_config().fleet.tmux_socket, None)] = None
    except Exception:  # an unreadable config: ask the default socket
        servers[("asq", None)] = None
    pausing = {launch_seal.digest(agent_id) for agent_id in but}
    theirs: list[tuple[str, str | None, str]] = []
    for digest, window in launch_seal.recorded_windows():
        if window.host == "rlxd":
            continue  # no tmux pane: its PTY is among rlxd's terminals (`rlxd_on_home`)
        servers[(window.tmux_socket, window.socket_path)] = None
        if digest in pausing:
            theirs.append((window.tmux_socket, window.socket_path, window.pane_id))

    def where_is(socket: str, path: str | None) -> tuple[TmuxServer, str]:
        server = asking_server(socket)
        if path is not None:
            server = server.at(Path(path))
        # One server, however it is spelled: today's config names it by its socket's name,
        # and a launch record by its path, and each of its panes was counted once for each
        # (0.10.2.1: "11 live panes on rlx's tmux server 'asq'", twice).
        try:
            return server, os.path.realpath(server.socket_path())
        except Exception:
            return server, f"{socket}\0{path}"

    paused: dict[str, set[str]] = {}
    for socket, path, pane_id in theirs:
        paused.setdefault(where_is(socket, path)[1], set()).add(pane_id)
    found: list[str] = []
    asked: set[str] = set()
    for socket, path in servers:
        server, where = where_is(socket, path)
        if where in asked:
            continue
        asked.add(where)
        try:
            panes = server.live_panes_or_raise()
        except TmuxUnavailable:
            break  # no tmux here: no pane can be live
        except TmuxError as exc:
            found.append(f"rlx's tmux server {socket!r}, which did not answer ({exc})")
            continue
        own = _own_pane_on(server)
        left_out = {own, *paused.get(where, set())}
        if watcher and panes:
            # Asked only while a watcher runs, and only of a server that holds panes; a server
            # that stops answering here leaves the window counted, a refusal before any pause.
            with contextlib.suppress(TmuxError):
                left_out |= {w.pane_id for w in server.list_windows(watch.DETACHED_SESSION)}
        count = sum(len(ids - left_out) for ids in panes.values())
        if count:
            windows = f"{count} live pane{'s' if count != 1 else ''}"
            if but:
                windows += " that no agent the move pauses runs in (a sign-in, an editor, or "
                windows += "another home's agents)"
            found.append(f"{windows} on rlx's tmux server {socket!r}: close them")
    return found


def _pane_pids_of(agents: Sequence[PausedAgent]) -> set[int]:
    """The pid tmux started in each of ``agents``' windows, where the window's launch record
    places it, on its own server: the agent ``rlx launch`` became there
    (``TmuxServer.pane_pid``: the launch execs the agent, so it is the pid that launch
    recorded as its session, ``launchers.execing``). A pane that cannot be asked is left out:
    its session is then said as one the move ends, as before."""
    from aisquare.core.tmux import TmuxError, asking_server

    wanted = {launch_seal.digest(agent.agent_id) for agent in agents}
    pids: set[int] = set()
    for digest, window in launch_seal.recorded_windows():
        if digest not in wanted:
            continue
        if window.host == "rlxd":
            from aisquare.services import fleet as fleet_service

            server = fleet_service.rlxd_server()
        else:
            server = asking_server(window.tmux_socket)
        if window.socket_path is not None:
            server = server.at(Path(window.socket_path))
        try:
            pid = server.pane_pid(window.handle)
        except TmuxError:
            continue
        if pid is not None:
            pids.add(pid)
    return pids


LATER_DAEMONS = "daemons"
"""The folder under the home where rlx's long-lived processes register (``core.daemons``, 0.11.0:
rlxd and its brain, a watcher, a server), one ``<id>.json`` and one ``<id>.lock`` each, live while
it holds its lock (``core.registry``'s rule). 0.10.2.1 read it as a later release's."""
_DAEMON_ID = re.compile(r"[0-9a-f]{12}")
_DAEMON_KIND = re.compile(r"[a-z][a-z_]{0,31}")


def _later_daemons(root: Path, *, handled: Collection[str] = ()) -> list[str]:
    """Each registered rlx process that runs on the home at ``root``: one that holds its
    ``<id>.lock`` under :data:`LATER_DAEMONS`, named in plain words from its ``<id>.json`` where
    that can be read, but those ``handled`` (their ids): what :func:`what_pauses` found the
    move stops and starts itself (#75: rlxd and its brain, the watcher, an agent's MCP server).
    The rest the move would neither pause nor bring back, so it is refused for them, before it
    pauses anything; it never stops or starts such a process (review of #758, MINOR 7). A lock
    no process holds is a dead one's, and refuses nothing; one whose holder cannot be told
    refuses as one held, so a home that cannot be told is not moved. After the pause nothing is
    ``handled``: whatever still runs then refuses the move (:func:`running_on_home`).
    """
    try:
        locks = sorted((root / LATER_DAEMONS).glob("*.lock"))
    except OSError:
        return []
    found: list[str] = []
    for lock in locks:
        if not _DAEMON_ID.fullmatch(lock.stem):
            continue  # its `.gate.lock`, held a moment while one registers: no process of its own
        if lock.stem in handled:
            continue
        held = _lock_file_held(lock)
        if held is False:
            continue
        named = _later_daemon_named(lock)
        if held is None:
            found.append(f"whether {named} runs on the home could not be told: quit it")
        else:
            found.append(f"{named} runs on the home: quit it")
    return found


def _lock_file_held(lock: Path) -> bool | None:
    """Whether a running process holds ``lock``, as a later release's own reader asks it
    (``core.registry``'s ``lock_held``): ``None`` when it cannot be told."""
    try:
        fd = open_lock_file(lock, create=False)
    except FileNotFoundError:
        return False
    except OSError:
        return None
    try:
        acquire(fd, wait_s=0)
    except TimeoutError:
        return True
    except OSError:
        return None
    else:
        with contextlib.suppress(OSError):
            unlock(fd)
        return False
    finally:
        os.close(fd)


_KINDS_SAID = {
    "rlxd": "rlxd",
    "brain": "rlxd's brain",
    "watch": "the watcher",
    "serve": "rlx's MCP server",
    "remote": "Remote",
    "board_watch": "a board watch",
}
"""How the move names a process of each kind this release registers (``core.daemons.KINDS``)."""


def _later_daemon_named(lock: Path) -> str:
    """The process holding ``lock``, in plain words, as the subject of ``… runs on the home``:
    ``the watcher (pid 4242)`` for a kind this release registers (#75), ``scheduler (pid 4242),
    an rlx process from rlx 0.12.0 this release does not know,`` for another, from its record
    where it can be read."""
    unknown = f"an rlx process this release does not know (it holds {LATER_DAEMONS}/{lock.name})"
    try:
        record = json.loads(lock.with_suffix(".json").read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return unknown
    if not isinstance(record, dict):
        return unknown
    kind, pid, version = record.get("kind"), record.get("pid"), record.get("version")
    if not isinstance(kind, str) or not _DAEMON_KIND.fullmatch(kind):
        return unknown
    known = kind in _KINDS_SAID
    said = _KINDS_SAID[kind] if known else kind.replace("_", " ")
    if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
        said += f" (pid {pid})"
    if known:
        return said
    if isinstance(version, str) and re.fullmatch(r"[0-9][0-9A-Za-z.+-]{0,31}", version):
        return f"{said}, an rlx process from {release_name(version)} this release does not know,"
    return f"{said}, an rlx process this release does not know,"


# --- rlxd, stopped first and started again after (#75) ----------------------------------------

RLXD = "rlxd"
"""rlxd's kind in the daemon registry (``core.daemons``)."""


def rlxd_on_home(*, timeout: float | None = None) -> tuple[Daemon | None, str | None]:
    """This host's rlxd, when one runs on the home: what the move stops before anything else
    and starts again after it, on the home where the move left it (#75). And why the move
    cannot, in plain words, when it cannot: the move is then refused with nothing stopped.

    It cannot while rlxd runs from another host sharing the home, where the move cannot stop
    it; when rlx could not start it again (``upgrade_daemons.restart_refusal``: no rlxd beside
    rlx, a record that is not rlxd's own command); when its runs and terminals cannot be read
    (it fails closed, as an upgrade does); and while it has any, which its stop would end.
    ``timeout`` is how long rlxd is asked for them (the check's short one by default)."""
    from aisquare.core import daemons as daemons_core
    from aisquare.core import registry
    from aisquare.services import upgrade_daemons

    live = daemons_core.list_live(kind=RLXD, prune=False)
    if not live:
        return None, None
    here = registry.host_name()
    mine = [daemon for daemon in live if daemon.host == here]
    if not mine:
        other = live[0]
        return None, (
            f"rlxd runs on the home from {other.host} (pid {other.pid}), where the move cannot "
            "stop it: stop it there"
        )
    record = mine[0]
    why = upgrade_daemons.restart_refusal(record)
    if why is not None:
        return record, (
            f"rlxd (pid {record.pid}) runs on the home, and the move could not start it again "
            f"after it ({why}): stop it"
        )
    wait = upgrade_daemons.CHECK_CALL_TIMEOUT_SECONDS if timeout is None else timeout
    found = upgrade_daemons.census(upgrade_daemons.find_rlxd(timeout=wait))
    if found.rlxd_error is not None:
        return record, (
            f"whether rlxd's runs and terminals would end could not be told "
            f"({found.rlxd_error}): stop rlxd"
        )
    if found.runs:
        them = "them" if len(found.runs) != 1 else "it"
        return record, (
            f"rlxd has {_count(len(found.runs), 'run')} in flight, which its stop for the move "
            f"would end: let {them} finish"
        )
    if found.ptys:
        them = "them" if len(found.ptys) != 1 else "it"
        return record, (
            f"rlxd has {_count(len(found.ptys), 'terminal')} open, which its stop for the move "
            f"would end: close {them}"
        )
    return record, None


def _handled_daemons(
    *, rlxd: Daemon | None, watcher: bool, stopped: Callable[[], set[int]]
) -> set[str]:
    """The registered processes of this host the move stops and starts itself, by id, which
    :func:`_later_daemons` leaves to it up front (#75): rlxd, and its brain, which stops with
    it; the watcher the pause stops; and each of rlx's MCP servers that an agent or a session
    the pause stops runs (``serve --stdio``, not restartable: it ends with its client, a process
    below one of ``stopped``'s pids)."""
    from aisquare.core import daemons as daemons_core
    from aisquare.core import registry

    here = registry.host_name()
    handled: set[str] = set()
    roots: set[int] | None = None
    for daemon in daemons_core.list_live(prune=False):
        if daemon.host != here:
            continue
        if daemon.kind in (RLXD, "brain"):
            if rlxd is not None:
                handled.add(daemon.id)
        elif daemon.kind == "watch":
            if watcher:
                handled.add(daemon.id)
        elif daemon.kind == "serve" and not daemon.restartable:
            roots = stopped() if roots is None else roots
            if _runs_below(daemon.pid, roots):
                handled.add(daemon.id)
    return handled


def _runs_below(pid: int, roots: Collection[int]) -> bool:
    """Whether process ``pid`` is one of ``roots`` or runs below one, by its parents
    (``core.procs.inspect``), 64 of them at most. One that cannot be read is not."""
    from aisquare.core import procs

    for _ in range(64):
        if pid in roots:
            return True
        found = procs.inspect(pid)
        if found is None or found.ppid <= 1 or found.ppid == pid:
            return False
        pid = found.ppid
    return False


def _rlxd_record(pause: Pause) -> Daemon | None:
    """The rlxd record the pause keeps (:attr:`Pause.rlxd`), as ``core.daemons`` reads one."""
    from aisquare.core import daemons as daemons_core

    if pause.rlxd is None:
        return None
    return daemons_core.Daemon.from_record(str(pause.rlxd.get("id")), pause.rlxd)


def _stop_rlxd(pause: Pause, root: Path, say: Callable[[str], None]) -> None:
    """Stop this host's rlxd on the home, first of all, before any agent pauses (#75). It is
    read live each time, whatever the record says (#75's MINOR 1): a run killed before its stop
    left one running, and one may have been started by hand since. Its runs and terminals are
    counted again, and one begun since refuses, nothing stopped. Then a helper an earlier
    refused move left to start it again is ended (``upgrade_daemons.end_pending_restarts``,
    #75's B2): the move starts it itself. Then ``rlxd stop``, waited for until it is gone
    (``upgrade_daemons.stop_daemon``). The record says it was asked before it is, so a run
    stopped part-way has the next run start it again.

    Raises :class:`_NotPaused` when it will not stop: it runs on, on the home as it is, and a
    helper starts it again should it end later (``upgrade_daemons.restart_when_gone``), as an
    upgrade's does; the move does not start."""
    from aisquare.services import upgrade_daemons

    record, blocked = rlxd_on_home()
    if blocked is not None:
        raise _NotPaused(blocked)
    if record is None:
        if pause.rlxd is not None and not pause.rlxd_stopped:
            pause.rlxd = None  # it ended by itself since it was read: nothing to start
            _save_pause(root, pause)
        return  # one the record says the move stopped is started again after it
    pause.rlxd = record.to_record()
    pause.rlxd_stopped = True
    _save_pause(root, pause)
    upgrade_daemons.end_pending_restarts(RLXD)
    say("stopping rlxd")
    try:
        upgrade_daemons.stop_daemon(record, upgrade_daemons.find_rlxd())
    except upgrade_daemons.Refused:
        pause.rlxd_stopped = False
        with contextlib.suppress(OSError):
            _save_pause(root, pause)
        with contextlib.suppress(OSError):
            upgrade_daemons.restart_when_gone(record)
        raise _NotPaused(
            f"rlxd (pid {record.pid}) did not stop within "
            f"{upgrade_daemons.STOP_TIMEOUT_SECONDS:.0f} s: it runs on, and starts again should it "
            "end"
        ) from None


def _start_rlxd_again(pause: Pause, root: Path, say: Callable[[str], None]) -> str | None:
    """Start the rlxd :func:`_stop_rlxd` stopped, from its record, on the home at ``root`` as
    the move left it: the new home after a move, the old one after a move refused or rolled
    back. It is told the home by #74's rule (``core.spawn.rlxd_env``, through
    ``upgrade_daemons.start_again``), and waited for until it answers ``status`` from a new
    pid. Returns what is said of it. It never raises: an rlxd that does not start again is said
    plainly, and the move stays as it is."""
    from aisquare.services import upgrade_daemons

    record = _rlxd_record(pause)
    if record is None or not pause.rlxd_stopped:
        return None
    running = _rlxd_running_here()
    if running is not None:
        # Started since by hand, or by whatever the move did not stop (#75's MINOR 1): one
        # rlxd runs per home, so it is said, never a second asked for.
        pause.rlxd_stopped = False
        with contextlib.suppress(OSError):
            _save_pause(root, pause)
        return f"rlxd runs already, on {paths.shown(root)} (pid {running.pid})"
    say("starting rlxd again")
    # The folder it ran in, while it is one outside the old home's root: one inside has moved.
    old, cwd = Path(pause.old_root), record.cwd
    if cwd is not None and (not os.path.isdir(cwd) or old == Path(cwd) or old in Path(cwd).parents):
        cwd = None
    try:
        problem = upgrade_daemons.start_again(replace(record, cwd=cwd), upgrade_daemons.find_rlxd())
    except Exception as exc:
        problem = _why_stopped(exc)
    pause.rlxd_stopped = False
    with contextlib.suppress(OSError):
        _save_pause(root, pause)
    if problem is None:
        return f"rlxd runs again, on {paths.shown(root)}"
    return (
        f"rlxd did not start again on {paths.shown(root)} ({problem}): start it by hand "
        "(rlxd serve --detach)"
    )


def _rlxd_running_here() -> Daemon | None:
    """This host's live rlxd in the home's registry, or ``None``."""
    from aisquare.core import daemons as daemons_core
    from aisquare.core import registry

    here = registry.host_name()
    live = daemons_core.list_live(kind=RLXD, prune=False)
    return next((daemon for daemon in live if daemon.host == here), None)


def move_holds_the_home() -> str | None:
    """Why a move of this process's home holds it, so that nothing it stopped may be started
    on it but by the move (#75's B2 and MINOR 2): ``"paused"`` while the record of what a
    pausing move paused is there (:data:`PAUSE_RECORD`: from before its first stop until all
    of it is back), ``"part-way"`` while its journal is unfinished; else ``None``. Reads two
    paths, never raises."""
    try:
        with _as_the_default_home():
            root = paths.home_of()[0]
            if paths.unfinished_home_move_at(root) is not None:
                return "part-way"
            if os.path.lexists(pause_record_path(root)):
                return "paused"
    except Exception:  # a home that cannot be read: held, as nothing should start on it
        return "unreadable"
    return None


def _own_pane_on(server: TmuxServer) -> str | None:
    """The pane this process runs in when it runs on ``server`` (``$TMUX`` names its socket),
    else ``None``: ``rlx upgrade`` typed in a window of rlx's own server is no pane to stop."""
    pane, socket = os.environ.get("TMUX_PANE"), os.environ.get("TMUX", "").split(",")[0]
    if not pane or not socket:
        return None
    try:
        same = os.path.realpath(socket) == os.path.realpath(server.socket_path())
    except Exception:
        return None
    return pane if same else None


# --- what the move pauses, and how it brings it back (0.10.2.1) -------------------------------
#
# A busy home is no longer refused: after one confirmation that says what will pause, the move
# pauses everything that runs on the home, moves it with the steps above, and resumes it all,
# every agent under its own label with its conversation resumed. Work in progress is cut
# mid-step: the owner's choice over "move when quiet" (the 0.10.2.1 hotfix).

PAUSE_RECORD = "home-move-pause.json"
"""The move's record of what it paused, in the home's ``run/`` folder (``paths.run_dir``):
written before anything is stopped, kept through the move, and removed once everything it
names is back.

Not in the move's journal, which is written once the pause is done: while that journal is open
every command but the move is refused and every hook does nothing, so a paused agent's own
``SessionEnd`` hook could not park its claims; and a roll-back takes the journal's folder away,
where the record must outlive it to resume the agents on the old home. ``run/`` is the same
folder in both layouts and goes with the home's rename, so the next run of the move finds it
wherever the move left the home (:func:`pause_left`)."""
PAUSE_VERSION = 1
WINDOW_QUIT_SECONDS = 20.0
"""How long another rlx window may take to quit when the move asks it to."""
STOP_WAIT_SECONDS = 10.0
"""How long the watcher, or a session rlx cannot resume, may take to end once told to."""
TURN_WAIT_SECONDS = 120.0
"""How long the pause waits, in all, for the agents in the middle of a step to reach the end of
it (:data:`BETWEEN_STEPS`) before it pauses the rest where they stand (the hub's condition (b)
on 0.10.2.1). One wait for the whole fleet, not one each, so the person who pressed Move waits
two minutes at most however many agents run. 120 s is Claude Code's own default limit on one
Bash tool call: the step an agent is on, a command it runs, usually ends within it. A step
longer than that (a long test run) is cut and the agent told so: the owner's choice over a move
that waits on a fleet with no end."""
TURN_POLL_SECONDS = 2.0
"""How often the pause looks again at the agents it waits for: the fleet's listing, as the app
reads it every second or two."""
BETWEEN_STEPS = frozenset({"waiting", "attention", "limited"})
"""The fleet's states (``fleet.list_agents``) in which an agent is between two steps: idle at its
prompt, waiting on the person, or at its usage limit. ``working`` is in a step; ``unknown`` may
be, so it is waited for as one."""

AgentWas = Literal["running", "limited", "paused"]


class PausedAgent(BaseModel):
    """One fleet agent of the home, as the move found it before it stopped anything."""

    project_id: str
    project: str
    """The project's name, as a person reads it."""
    agent_id: str
    """Its fleet row: the one the pause ends and the resume starts again."""
    label: str
    role: str
    task_id: str | None = None
    account_slot: int | None = None
    agent: str | None = None
    """The coding agent it runs (``claude-code``, ``codex``)."""
    worktree: str | None = None
    """The folder it runs in (``FleetAgent.cwd``)."""
    own_worktree: bool = False
    """Whether that folder is a git worktree of its own, whose stale ``index.lock`` the pause
    clears (:func:`_clear_stale_index_locks`)."""
    session_id: str | None = None
    was: AgentWas = "running"
    """``paused`` before the move: left paused, as it was. ``limited``: at its usage limit,
    which it is said to be again once it is back (its limit's reset kept)."""
    limit_resets_at: datetime | None = None
    state: Literal["recorded", "paused", "resumed", "left", "failed"] = "recorded"
    """``paused`` by the move; ``resumed`` after it; ``left`` (paused before the move, or gone
    since); ``failed``: it did not come back, and its row stays paused, restartable."""
    resumed_as: str | None = None
    """The row it came back as."""
    why: str | None = None
    cut: bool = False
    """Paused in the middle of a step: it did not reach the end of one within
    :data:`TURN_WAIT_SECONDS`, or its screen was not its idle, empty prompt when it was paused
    (:func:`_what_holds_its_prompt`). Its first message after the resume says so."""
    waiting_on: Literal["question", "draft"] | None = None
    """What its screen showed when it was paused, where the pause typed nothing: a ``question``
    (a permission prompt, a chooser, a menu the person opened) nobody answered, or a ``draft``
    the person had typed in its box and not sent (review of #758, MAJOR 1)."""


class Pause(BaseModel):
    """What the move paused (:data:`PAUSE_RECORD`), so a run that stops part-way is finished,
    the agents brought back, by the next run of the move (:func:`move_home`)."""

    version: int = PAUSE_VERSION
    paused_at: datetime
    old_root: str
    new_root: str
    named: bool
    agents: list[PausedAgent] = Field(default_factory=list)
    watcher: bool = False
    """The watcher ran: it is started again."""
    remote: str | None = None
    """Remote was on, served by this: it comes back with what serves it."""
    service: bool = False
    windows: list[str] = Field(default_factory=list)
    """The other rlx windows asked to quit, by name."""
    ended: list[str] = Field(default_factory=list)
    """The sessions rlx cannot resume that were ended, by name."""
    cleared: list[str] = Field(default_factory=list)
    """What the pause did with git's stale locks in the paused agents' worktrees, said after
    the move (:func:`_clear_stale_index_locks`)."""
    lost: list[PausedAgent] = Field(default_factory=list)
    """The fleet's lost rows (:attr:`WhatPauses.lost`): ``left`` once the pause ended them."""
    rlxd: dict[str, Any] | None = None
    """rlxd's record in the daemon registry (``core.daemons``), as the move found it running
    (#75): stopped before anything else, and started again from it after."""
    rlxd_stopped: bool = False
    """Whether the move asked that rlxd to stop and has not started it again (#75)."""

    @property
    def at(self) -> str:
        """When it paused, as a person's clock reads it: ``14:02``."""
        from aisquare.core.event_time import clock_minute

        return clock_minute(self.paused_at)


@dataclass(frozen=True)
class WhatPauses:
    """Everything that runs on the home, as the move pauses it (:func:`what_pauses`)."""

    agents: tuple[PausedAgent, ...] = ()
    """Every fleet agent of every project of the home: running, at its limit, or paused."""
    watcher: int | None = None
    """The watcher's pid (``-1`` unknown), when one runs."""
    remote: str | None = None
    windows: tuple[str, ...] = ()
    """The other rlx windows, by name: asked to quit."""
    service: bool = False
    sessions: tuple[str, ...] = ()
    """The sessions rlx started in a terminal (``rlx launch``): ended, and not resumed."""
    blocked: tuple[str, ...] = ()
    """What the move cannot pause, each in plain words: the move is refused for the first."""
    lost: tuple[PausedAgent, ...] = ()
    """The fleet's lost rows: live, their windows gone. They run nothing; the pause ends them,
    as reap does, and nothing resumes them (:func:`_end_lost`)."""
    rlxd: Daemon | None = None
    """This host's rlxd, when one runs (:func:`rlxd_on_home`): stopped first, started after."""

    @property
    def to_pause(self) -> tuple[PausedAgent, ...]:
        """The agents the move pauses: every one not paused already."""
        return tuple(agent for agent in self.agents if agent.was != "paused")

    @property
    def anything(self) -> bool:
        """Whether there is anything to pause that a person is asked about first: the service
        alone is not, as every move stops it and starts it again (#31)."""
        return bool(
            self.to_pause
            or self.watcher is not None
            or self.remote
            or self.windows
            or self.sessions
            or self.rlxd is not None
        )

    def lines(self) -> list[str]:
        """What will pause, grouped and de-duplicated, in rlx's words: no command to type."""
        found: list[str] = []
        by_project: dict[str, dict[str, None]] = {}
        for agent in self.to_pause:
            by_project.setdefault(agent.project, {})[agent.label] = None
        for project, labels in by_project.items():
            found.append(f"{_count(len(labels), 'agent')} on {project}: {_listed(list(labels))}")
        if self.watcher is not None:
            found.append("the watcher")
        if self.rlxd is not None:
            found.append("rlxd, the app's daemon")
        if self.remote:
            found.append(f"Remote ({self.remote})")
        if self.windows:
            found.append(
                f"{_count(len(self.windows), 'other rlx window')}: "
                f"{_listed(list(self.windows))}, which quit and stay closed"
            )
        if self.service:
            found.append("rlx's service")  # not "rlx service", which reads as a command (R13)
        if self.sessions:
            found.append(
                f"{_count(len(self.sessions), 'session')} rlx cannot resume: "
                f"{_listed(list(self.sessions))}, which end"
            )
        return list(dict.fromkeys(found))

    def paused_already(self) -> list[str]:
        """The agents paused before the move, by project: they stay paused."""
        by_project: dict[str, dict[str, None]] = {}
        for agent in self.agents:
            if agent.was == "paused":
                by_project.setdefault(agent.project, {})[agent.label] = None
        return [f"{_listed(list(labels))} on {project}" for project, labels in by_project.items()]

    def said(self) -> list[str]:
        """The confirmation, line by line: what pauses, what stays paused, and what it costs."""
        lines = [f"· {line}" for line in self.lines()]
        kept = self.paused_already()
        if kept:
            lines.append(f"Paused already, and left paused: {'; '.join(kept)}.")
        if self.lost:
            gone = "; ".join(f"{agent.label} on {agent.project}" for agent in self.lost)
            lines.append(
                f"These will be ended, as their windows are gone and they run nothing: {gone}."
            )
        if self.to_pause:
            lines.append(
                f"Each agent pauses once it finishes the step it is on, or in the middle of it "
                f"after {_wait_said()}; one at a question or with a draft in its box pauses at "
                "once, nothing answered or sent. Its conversation resumes after the move, under "
                "its own name."
            )
        return lines


def resumes_said(pause: Pause) -> list[str]:
    """What the next run of the move does on a home whose move was made by a run that stopped
    before it resumed what it paused (``lifecycle.RESUME_LEFT``), line by line, in rlx's words:
    the agents it RESUMES, by project, and the watcher and the service it starts again. It
    pauses nothing and moves nothing (:func:`_resume_a_finished_move`; the tester's MINOR on
    #758, where the dialog said they stay paused and it pauses the watcher and Remote)."""
    lines: list[str] = []
    by_project: dict[str, dict[str, None]] = {}
    for agent in pause.agents:
        if agent.state == "paused" and agent.was != "paused":
            by_project.setdefault(agent.project, {})[agent.label] = None
    for project, labels in by_project.items():
        lines.append(f"· {_count(len(labels), 'agent')} on {project}: {_listed(list(labels))}")
    if pause.watcher:
        lines.append("· the watcher, if it is not running")
    if pause.rlxd_stopped:
        lines.append("· rlxd, the app's daemon")
    if pause.service:
        lines.append("· rlx's service" + (", and Remote with it" if pause.remote else ""))
    kept = sorted(
        {f"{agent.label} on {agent.project}" for agent in pause.agents if agent.was == "paused"}
    )
    if kept:
        lines.append(f"Paused before the move, and left paused: {'; '.join(kept)}.")
    if by_project:
        lines.append(
            "Each agent's conversation resumes under its own name, told it was paused for the move."
        )
    return lines or ["Nothing is left to resume: the record of the pause is removed."]


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


def _listed(names: list[str], shown: int = 6) -> str:
    if len(names) <= shown:
        return ", ".join(names)
    return f"{', '.join(names[:shown])} and {len(names) - shown} more"


def what_pauses(*, but_the_service: bool = False) -> WhatPauses:
    """Everything that runs on this home, as the move pauses it: reads only. What cannot be
    read is :attr:`WhatPauses.blocked`, so a home that cannot be told is not moved."""
    from aisquare.core import instance_scan, instances, launchers
    from aisquare.services import lifecycle, watch

    blocked: list[str] = []
    roll = instances.roll(prune=False)
    mine = instances.this_instance()
    windows: list[str] = []
    service = False
    for instance in roll.live:
        if mine is not None and instance.id == mine.id:
            continue
        if instance.kind == "service":
            service = not but_the_service
            continue
        windows.append(instance.label)
        if not instance.askable:
            blocked.append(f"{instance.label} is a release that cannot be asked to quit: quit it")
    for unread in roll.unreadable:
        blocked.append(f"an rlx this release cannot read (pid {unread.pid or '?'}) runs: quit it")
    registered = {instance.pid for instance in roll.live}
    for ui in instance_scan.unregistered_uis(registered):
        blocked.append(f"an older rlx (pid {ui.pid}) runs: quit it")
    rlxd, rlxd_blocked = rlxd_on_home()
    if rlxd_blocked is not None:
        blocked.append(rlxd_blocked)
    agents, lost, unread_agents = _fleet_agents()
    blocked += unread_agents
    watcher = watch.running_pid()
    pausing = [agent for agent in agents if agent.was != "paused"]
    # Found before anything is paused, as 0.10.2 refused for them, less the agents' own windows
    # and the watcher's: found only after the pause, they cut the fleet for a move then refused
    # (#758, MINOR 2), and the watcher's window refused every move it would stop (round 2).
    blocked += _rlx_server_panes(
        but=[agent.agent_id for agent in pausing], watcher=watcher is not None
    )
    # Every fleet window runs `rlx launch`, which records itself as the agent it becomes
    # (`launchers.execing`): those are the agents the move pauses and resumes, never a
    # session it ends for good (the tester's MINOR B on #758, round 2: every agent was listed
    # twice, the second time as ending).
    launched = (*launchers.waiting_launchers(), *launchers.exec_sessions())
    fleet_pids = _pane_pids_of(pausing) if launched else set()
    sessions = [
        f"{session.agent} started in a terminal (pid {session.pid})"
        for session in launched
        if session.pid not in fleet_pids
    ]
    # 0.11.0's own registry (#75): rlxd and what the pause stops are left to the move; the
    # rest refuses it, before anything pauses.
    handled = _handled_daemons(
        rlxd=rlxd,
        watcher=watcher is not None,
        stopped=lambda: _pane_pids_of(pausing) | {session.pid for session in launched},
    )
    blocked += _later_daemons(paths.home_of()[0], handled=handled)
    remote = lifecycle.running_remote()
    if remote is not None and _remote_runs_on(stopped={instance.pid for instance in roll.live}):
        # Served by a process the pause stops neither as a window nor as the service: found
        # after the pause, it refused the move the fleet was paused for (the manager's ruling
        # on the tester's MAJOR, #758).
        blocked.append(f"Remote, on in {remote}, which the move cannot pause: turn it off")
    return WhatPauses(
        agents=tuple(agents),
        watcher=watcher,
        remote=remote,
        windows=tuple(windows),
        service=service,
        sessions=tuple(dict.fromkeys(sessions)),
        blocked=tuple(dict.fromkeys(blocked)),
        lost=tuple(lost),
        rlxd=rlxd,
    )


def _remote_runs_on(*, stopped: Collection[int]) -> bool:
    """Whether the process serving Remote is none of ``stopped`` (the rlx windows the pause
    asks to quit and the service it stops), by the note it wrote as it claimed the home
    (``remote_server.SERVE_NOTE_NAME``): a ``remote serve`` in a shell. A note that cannot be
    read says nothing: the check after the pause still asks."""
    from aisquare.services import remote_server

    note = paths.remote_state_path().with_name(remote_server.SERVE_NOTE_NAME)
    try:
        held = json.loads(note.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return False
    pid = held.get("pid") if isinstance(held, dict) else None
    return isinstance(pid, int) and not isinstance(pid, bool) and pid not in stopped


def _fleet_agents() -> tuple[list[PausedAgent], list[PausedAgent], list[str]]:
    """Every fleet agent of every project of this home that runs (at its limit or not) or is
    paused, as the fleet's own pause reads them (``fleet.bulk_plan``): each project's manager
    first. Every lost one (its row live, its window gone: closed by hand, its pane killed),
    which runs nothing and the pause ends (:func:`_end_lost`). And, in plain words, each one
    the move could not pause: a project that could not be read, an agent on a server rlx
    cannot reach, or the one this move runs in."""
    from aisquare.core.store import store_session
    from aisquare.services import fleet as fleet_service
    from aisquare.services import project as project_service

    if not paths.db_path().is_file():
        return [], [], []
    try:
        plan = fleet_service.bulk_plan("pause")
    except Exception as exc:
        return [], [], [f"the fleet could not be read ({_why_stopped(exc)})"]
    blocked = [
        f"the agents of {project_service.display_name(project)} could not be read ({why})"
        for project, why in plan.unread
    ]
    found: list[PausedAgent] = []
    lost: list[PausedAgent] = []
    seen: set[str] = set()
    with store_session() as store:
        for row in plan.rows:
            agent, status = row.agent, row.status
            if agent.id in seen:
                continue
            name = project_service.display_name(row.project)
            if status.state == "lost" and agent.ended_at is None:
                # Its window gone, its row live until a reap: it runs nothing, and is never
                # resumed, but counted as running after the pause it refused the move (the
                # tester's MAJOR on #758). Ended as part of the pause, as reap ends it.
                seen.add(agent.id)
                lost.append(
                    PausedAgent(
                        project_id=row.project.id,
                        project=name,
                        agent_id=agent.id,
                        label=agent.label,
                        role=agent.role,
                        task_id=agent.task_id,
                        session_id=agent.session_id,
                    )
                )
                continue
            if status.state == "paused":
                was: AgentWas = "paused"
            elif status.state not in fleet_service.PROCESS_STATES:
                continue  # exited: the listing that read it ended it; nothing runs
            elif row.skip is None or fleet_service.is_the_captains_row(agent):
                was = "limited" if status.state == "limited" else "running"
            elif row.skip == fleet_service.THIS_SESSION:
                blocked.append(f"the move runs in {agent.label}'s own window on {name}")
                continue
            elif status.held:
                blocked.append(f"{agent.label} on {name} runs on a tmux server rlx cannot reach")
                continue
            else:
                continue
            seen.add(agent.id)
            session = store.get_session(agent.session_id) if agent.session_id else None
            found.append(
                PausedAgent(
                    project_id=row.project.id,
                    project=name,
                    agent_id=agent.id,
                    label=agent.label,
                    role=agent.role,
                    task_id=agent.task_id,
                    account_slot=agent.account_slot,
                    agent=agent.agent,
                    worktree=str(agent.cwd),
                    own_worktree=agent.worktree,
                    session_id=agent.session_id,
                    was=was,
                    limit_resets_at=session.limit_resets_at if session is not None else None,
                )
            )
    return found, lost, blocked


def pause_record_path(root: Path) -> Path:
    """Where the move keeps its record of what it paused, in the home at ``root``."""
    return root / "run" / PAUSE_RECORD


def _read_pause(root: Path) -> Pause | None:
    try:
        pause = Pause.model_validate_json(paths.read_regular_text(pause_record_path(root)))
    except (OSError, ValueError, RecursionError):
        return None
    return None if pause.version > PAUSE_VERSION else pause


def _save_pause(root: Path, pause: Pause) -> None:
    path = pause_record_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_replacing(path, pause.model_dump_json(indent=1) + "\n", keep_mode=False)


def _forget_pause(root: Path) -> None:
    with contextlib.suppress(FileNotFoundError):
        pause_record_path(root).unlink()


def pause_left() -> Pause | None:
    """The record a run of the move left of what it paused and did not bring back (it
    stopped part-way), in this process's home: the next run of the move brings it back."""
    with _as_the_default_home():
        return _read_pause(paths.home_of()[0])


def _merged(left: Pause | None, now: WhatPauses, found: Plan) -> Pause:
    """The record of what this run pauses: a record a stopped run left, with what runs now
    added to it (an agent started since), each agent as the first run found it."""
    pause = left or Pause(
        paused_at=datetime.now(UTC),
        old_root=str(found.old_root),
        new_root=str(found.new_root),
        named=found.named,
    )
    known = {agent.agent_id for agent in pause.agents}
    pause.agents += [agent for agent in now.agents if agent.agent_id not in known]
    gone = {agent.agent_id for agent in pause.lost}
    pause.lost += [agent for agent in now.lost if agent.agent_id not in gone]
    pause.watcher = pause.watcher or now.watcher is not None
    pause.remote = pause.remote or now.remote
    pause.service = pause.service or now.service
    pause.windows = list(dict.fromkeys([*pause.windows, *now.windows]))
    if pause.rlxd is None and now.rlxd is not None:
        pause.rlxd = now.rlxd.to_record()
    return pause


# The seams the pause and the resume go through: the fleet's own pause and resume, the
# watcher's stop and start, another rlx window's quit, a session's end. The tests replace them.


def _pause_agent(agent: PausedAgent, *, force: bool) -> None:
    """The fleet's own pause (``fleet.pause_agent``): ``/exit``, its claims, worktree and
    session kept, its row ended ``paused``, recorded on the board. ``force``: its window killed
    with nothing typed (:func:`_what_holds_its_prompt`)."""
    from aisquare.services import fleet as fleet_service

    project = _project(agent.project_id)
    fleet_service.pause_agent(
        project, agent.label, agent_id=agent.agent_id, actor="user", force=force
    )


def _end_lost(agent: PausedAgent) -> bool:
    """End a lost row as reap ends it (``fleet.end_lost``): whether it is no longer live."""
    from aisquare.core.store import store_session
    from aisquare.services import fleet as fleet_service

    if fleet_service.end_lost(_project(agent.project_id), agent.agent_id) is not None:
        return True
    with store_session() as store:
        row = store.get_fleet_agent(agent.agent_id)
    return row is None or row.ended_at is not None  # ended meanwhile, by a reap or a listing


def _what_holds_its_prompt(agent: PausedAgent) -> str | None:
    """Why typing ``/exit`` and its Enter into ``agent``'s pane now could land anywhere but its
    idle, empty prompt, or ``None``: the fleet's own reading (``fleet.quiet_prompt_refusal``,
    what a quiet ``/compact`` asks), its screen read by its own agent. A dialog (a permission
    prompt, a chooser, a picker the person opened), a draft in its box, someone typing, a step
    under way, or a pane that cannot be read: each is a reason. The pause then types nothing,
    not even Esc, and kills its window: it never answers for the person (review of #758)."""
    from aisquare.core.store import store_session
    from aisquare.services import fleet as fleet_service

    with store_session() as store:
        row = store.get_fleet_agent(agent.agent_id)
    if row is None or row.ended_at is not None:
        return "its row is no longer live"
    try:
        return fleet_service.quiet_prompt_refusal(row)
    except Exception as exc:  # it never raises, by its word; a reading that did is no reading
        return f"its screen could not be read ({_why_stopped(exc)})"


def _waiting_on(why: str | None) -> Literal["question", "draft"] | None:
    """What :func:`_what_holds_its_prompt`'s ``why`` says the agent was waiting on: a dialog
    (``… is showing``) is a question, a draft or someone typing is a draft; anything else (a
    step under way, a pane not read) neither."""
    if why is None:
        return None
    if why.endswith(" is showing"):
        return "question"
    if why in ("a draft is in its input box", "someone is typing in its pane"):
        return "draft"
    return None


NOT_IDLE = "it is not idle at its prompt"
"""``fleet.quiet_prompt_refusal``'s word for a screen it read no further than "not its idle
prompt": a turn under way, and also a prompt or a draft its checks before it do not name."""


def _what_waits_on_its_screen(
    agent: PausedAgent, why: str | None
) -> Literal["question", "draft"] | None:
    """What ``agent``'s screen shows that the fleet's reading named only :data:`NOT_IDLE`: a
    prompt its own agent's reader names (``captain.screen.prompt_showing``: Claude Code's
    ``[y/N]`` line, a chooser, a trust question) is a question, and a Codex composer that holds
    text (:func:`_a_codex_draft`) is a draft. Read once more, and only for an agent the pause
    cuts; a turn under way, or a screen that cannot be read, is neither. Said and resumed as
    those are, not as a step cut in the middle (the tester's MINOR A on #758, round 2)."""
    if why != NOT_IDLE:
        return None
    from aisquare.core.agent_adapters.codex import CodexAdapter
    from aisquare.core.store import store_session
    from aisquare.services import fleet as fleet_service
    from aisquare.services.captain import screen as pane_screen

    try:
        with store_session() as store:
            row = store.get_fleet_agent(agent.agent_id)
        if row is None:
            return None
        placement = fleet_service.resolve_place(row)
        if not isinstance(placement, fleet_service.Placed):
            return None
        lines = placement.pane.captured()
    except Exception:  # a second reading that failed is no reading: said as the first one was
        return None
    if pane_screen.prompt_showing(placement.agent, lines) is not None:
        return "question"
    if placement.agent.agent == CodexAdapter.id and _a_codex_draft(
        pane_screen.strip_escapes(lines)
    ):
        return "draft"
    return None


def _a_codex_draft(rows: Sequence[str]) -> bool:
    """Whether ``rows``, Codex's visible screen, hold a draft in its composer: its last chevron
    row (U+203A) holds text that is not its empty composer's placeholder, with nothing under
    it but its footer (indented rows: the model and folder, a warning), as Codex draws a draft
    in either layout (0.162.1, 0.167.0: ``tests/fixtures/agent_screens/codex.json``). Its
    transcript browser, panels and dialogs draw other rows under it, or no composer at all."""
    from aisquare.core.agent_adapters import codex

    lines = [row.rstrip() for row in rows if row.strip()]
    composer = next(
        (at for at in range(len(lines) - 1, -1, -1) if lines[at].startswith(codex._CHEVRON)),
        None,
    )
    if composer is None or codex.dialog_on_screen(rows) is not None:
        return False
    text = lines[composer][len(codex._CHEVRON) :].strip()
    footer = lines[composer + 1 :]
    return (
        bool(text)
        and text not in codex._PLACEHOLDERS
        and 1 <= len(footer) <= 2
        and all(row.startswith("  ") for row in footer)
        and not any(row.strip().startswith(codex._IDLE_ENDS) for row in footer)
    )


def _resume_agent(agent: PausedAgent, line: str) -> str:
    """The fleet's own resume of a paused row (``fleet.restart``, as ``fleet resume`` makes
    it): under its label, role, task, account and worktree, its session resumed, launched as
    its record (re-issued by the move with the new home's paths) says, and ``line`` its first
    message. The row it came back as."""
    from aisquare.services import fleet as fleet_service

    project = _project(agent.project_id)
    receipt = fleet_service.restart(
        project,
        agent.label,
        agent_id=agent.agent_id,
        spawned_by="user",
        verb="resume",
        first_line=line,
    )
    return receipt.started.id


def _project(project_id: str) -> Any:
    from aisquare.core.store import store_session

    with store_session() as store:
        project = store.get_project(project_id)
    if project is None:
        raise MigrationFailed(f"its project ({project_id}) is gone", rolled_back=False)
    return project


def _limited_again(session_id: str | None, resets_at: datetime | None) -> None:
    """A resumed agent that was at its usage limit said so again, with its limit's reset."""
    from aisquare.core.store import store_session

    if session_id is None or resets_at is None or resets_at <= datetime.now(UTC):
        return
    with store_session() as store:
        store.mark_limited(session_id, resets_at)


def _ask_window_to_quit(label: str) -> bool:
    """Ask the rlx window named ``label`` to quit, as another rlx's gate asks (``core.instances``),
    and wait for it: whether it is gone."""
    from aisquare.core import instances

    me = instances.this_instance() or instances.describe_this_process()
    for instance in instances.other_instances(prune=False):
        if instance.label != label:
            continue
        try:
            instances.request_quit(instance, by=me)
        except OSError:
            return False
        return instances.wait_gone(instance, WINDOW_QUIT_SECONDS)
    return True  # gone already


def _stop_the_watcher() -> bool:
    """Stop the watcher (``watch.stop_detached``) and wait for it: whether it is gone."""
    from aisquare.services import watch

    watch.stop_detached()
    return _waited(lambda: watch.running_pid() is None, STOP_WAIT_SECONDS)


def _start_the_watcher() -> str | None:
    """Start the watcher again, as ``watch --detach`` starts it; why not, or ``None``."""
    from aisquare.services import watch

    if watch.running_pid() is not None:
        return None
    try:
        watch.detach()
    except Exception as exc:
        return _why_stopped(exc)
    return None


def _end_sessions() -> list[str]:
    """End each session rlx started in a terminal and cannot resume (``rlx launch``): asked to
    end as a closed terminal asks it, and waited for. The ones that would not end, named."""
    import signal

    from aisquare.core import launchers

    sessions = (*launchers.waiting_launchers(), *launchers.exec_sessions())
    for session in sessions:
        with contextlib.suppress(OSError):
            os.kill(session.pid, signal.SIGTERM)
    if not sessions:
        return []
    _waited(lambda: not (launchers.waiting_launchers() or launchers.exec_sessions()), 10.0)
    return [
        f"{session.agent} started in a terminal (pid {session.pid})"
        for session in (*launchers.waiting_launchers(), *launchers.exec_sessions())
    ]


def _sleep(seconds: float) -> None:
    import time

    time.sleep(seconds)


def _waited(done: Callable[[], bool], seconds: float) -> bool:
    """Whether ``done`` came true within ``seconds``, looked at every tenth of a second."""
    for _ in range(max(1, int(seconds * 10))):
        if done():
            return True
        _sleep(0.1)
    return done()


class _NotPaused(Exception):
    """One thing would not pause: the move resumes what it paused and refuses, saying it."""


def _pause_everything(pause: Pause, root: Path, say: Callable[[str], None]) -> None:
    """Stop what runs on the home, through the normal paths, the record written after each:
    the other rlx windows asked to quit, the watcher, every running fleet agent paused (each
    project's manager first, so it starts nothing meanwhile), and each session rlx cannot
    resume ended. The service is the move's own step (:func:`_stop_the_service`). Raises
    :class:`_NotPaused` for the first that will not stop. First, each lost row is ended
    (:func:`_end_lost`): it runs nothing, and is never resumed."""
    for agent in pause.lost:
        if agent.state != "recorded":
            continue
        named = f"{agent.label} on {agent.project}"
        say(f"ending {named}: its window is gone, and it runs nothing")
        if not _end_lost(agent):
            raise _NotPaused(f"{named}'s window is gone, and its row could not be ended")
        agent.state, agent.why = "left", "its window was gone: ended, as a reap ends it"
        _save_pause(root, pause)
    for label in pause.windows:
        say(f"asking {label} to quit")
        if not _ask_window_to_quit(label):
            raise _NotPaused(f"{label} did not quit when asked")
    if pause.watcher:
        say("stopping the watcher")
        if not _stop_the_watcher():
            raise _NotPaused("the watcher did not stop")
    for agent in pause.agents:
        if agent.state == "recorded" and agent.was == "paused":
            agent.state = "left"
    _pause_the_agents(pause, root, say)
    paused = [agent for agent in pause.agents if agent.state == "paused"]
    for line in _clear_stale_index_locks(paused):
        say(line)
        pause.cleared.append(line)
    _save_pause(root, pause)
    left = _end_sessions()
    if left:
        raise _NotPaused(f"{left[0]} did not end")


def _pause_the_agents(pause: Pause, root: Path, say: Callable[[str], None]) -> None:
    """Pause each agent :func:`_pause_everything` is to pause at the end of the step it is on:
    one between two steps (:data:`BETWEEN_STEPS`) at once, one in a step once it is between
    two, looked at every :data:`TURN_POLL_SECONDS`, and every one still in a step after
    :data:`TURN_WAIT_SECONDS` in all where it stands (:attr:`PausedAgent.cut`). One between two
    steps by its listing whose screen still draws its step (:data:`NOT_IDLE`, and no question
    or draft on it) is waited for as one in a step is. Each project's manager first, as the
    record lists them. One gone since it was recorded is left as it is. The record is written
    after each."""
    from aisquare.services.fleet import PROCESS_STATES

    waiting = [agent for agent in pause.agents if agent.state == "recorded"]
    deadline = _clock() + TURN_WAIT_SECONDS
    told: set[str] = set()
    while waiting:
        cut = _clock() >= deadline
        states = {} if cut else _turn_states(waiting)
        for agent in list(waiting):
            named = f"{agent.label} on {agent.project}"
            if not cut:
                state = states.get(agent.agent_id, "unread")
                if state is None or state == "paused" or state not in (*PROCESS_STATES, "unread"):
                    agent.state, agent.why = "left", "it was not running when the move paused"
                    waiting.remove(agent)
                    continue
                if state not in BETWEEN_STEPS:
                    if agent.agent_id not in told:
                        told.add(agent.agent_id)
                        say(f"waiting for {named} to finish its step (up to {_wait_said()})")
                    continue
            # Read right before the stop: only an idle, empty prompt is typed `/exit` into. A
            # dialog the person opens between this read and the `/exit` is the one window left,
            # as narrow as `fleet tell`'s.
            why = _what_holds_its_prompt(agent)
            waiting_on = _waiting_on(why) or _what_waits_on_its_screen(agent, why)
            if not cut and why == NOT_IDLE and waiting_on is None:
                # Between two steps by its listing, but its screen still in one (a spinner just
                # after its Stop): waited for as one in a step is, and cut only once the wait
                # runs out, as the confirmation says (the reviewer's MINOR 3 on #758, round 2).
                if agent.agent_id not in told:
                    told.add(agent.agent_id)
                    say(f"waiting for {named} to finish its step (up to {_wait_said()})")
                continue
            say(f"pausing {named}{_how_paused(cut or why is not None, waiting_on)}")
            try:
                _pause_agent(agent, force=why is not None)
            except Exception as exc:
                raise _NotPaused(f"{named} did not pause ({_why_stopped(exc)})") from exc
            agent.state, agent.cut, agent.waiting_on = "paused", cut or why is not None, waiting_on
            waiting.remove(agent)
            _save_pause(root, pause)
        if waiting:
            _sleep(TURN_POLL_SECONDS)


def _how_paused(cut: bool, waiting_on: Literal["question", "draft"] | None) -> str:
    """The end of the pause's ``pausing coder-1 on rlxs`` line: where it stood."""
    if waiting_on == "question":
        return " at a question on its screen, left unanswered: nothing typed"
    if waiting_on == "draft":
        return " with a draft in its box, not sent: nothing typed"
    return " in the middle of its step" if cut else ""


def _wait_said() -> str:
    minutes, seconds = divmod(int(TURN_WAIT_SECONDS), 60)
    return f"{minutes} min" if not seconds else f"{int(TURN_WAIT_SECONDS)} s"


def _turn_states(agents: Sequence[PausedAgent]) -> dict[str, str | None]:
    """Where each of ``agents`` is, as the fleet's listing reads it now (``fleet.list_agents``,
    one listing a project): ``{agent_id: state}``, ``None`` for one its listing no longer
    shows, and none for an agent of a project that could not be listed (waited for)."""
    from aisquare.services import fleet as fleet_service

    states: dict[str, str | None] = {}
    for project_id in dict.fromkeys(agent.project_id for agent in agents):
        try:
            statuses = fleet_service.list_agents(_project(project_id))
        except Exception:
            continue
        shown = {status.agent.id: status.state for status in statuses}
        for agent in agents:
            if agent.project_id == project_id:
                states[agent.agent_id] = shown.get(agent.agent_id)
    return states


def _clock() -> float:
    import time

    return time.monotonic()


def _git_dir(folder: Path) -> Path | None:
    """The git directory of the worktree at ``folder``: its ``.git`` folder, or the one its
    ``.git`` file names (``gitdir: …``, as ``git worktree add`` writes it)."""
    dot = folder / ".git"
    if dot.is_dir():
        return dot
    try:
        text = dot.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    if not text.startswith("gitdir:"):
        return None
    named = Path(text.removeprefix("gitdir:").strip())
    return named if named.is_absolute() else (folder / named).resolve()


def _lock_held(lock: Path) -> bool | None:
    """Whether a live process holds ``lock`` open: git holds its ``index.lock`` open from the
    moment it takes it to the moment it lets go of it, so one no process holds was left by a
    git that died mid-step. ``None`` when that cannot be told (no ``lsof``, a timeout, an
    error), which keeps the lock. On Windows a held file cannot be removed, so the removal
    itself tells, and nothing is asked."""
    import subprocess

    if sys.platform == "win32":
        return False
    from aisquare.core import spawn

    try:
        done = subprocess.run(
            ["lsof", "-w", "-t", "--", str(lock)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            env={**spawn.untraced_env(), "LC_ALL": "C"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.stdout.strip():
        return True
    if done.returncode == 1 and not done.stderr.strip():
        return False  # nobody has it open
    return None


def _clear_stale_index_locks(agents: Sequence[PausedAgent]) -> list[str]:
    """Remove git's ``index.lock`` from each paused agent's own worktree when no process holds
    it, as a git cut short by the pause (or before it) leaves it, and the agent's first
    ``git`` after the resume would stop on it. A lock a live process holds is kept, and one
    whose holder cannot be told too. What was done, a line each."""
    said: list[str] = []
    for agent in agents:
        if not agent.own_worktree or agent.worktree is None:
            continue
        git_dir = _git_dir(Path(agent.worktree))
        lock = git_dir / "index.lock" if git_dir is not None else None
        if lock is None or not lock.is_file():
            continue
        named = f"{agent.label}'s worktree on {agent.project}"
        held = _lock_held(lock)
        if held is not False:
            why = "a process holds it" if held else "rlx could not tell whether a process holds it"
            said.append(f"kept git's index.lock in {named}: {why} ({lock})")
            continue
        # Between `_lock_held`'s "no holder" and this unlink a git started in the worktree may
        # take the lock, and lose it here. Every agent there is paused by now, so only a git the
        # person starts in that instant can race it: accepted (review of #758, NIT 4).
        try:
            lock.unlink()
        except FileNotFoundError:
            continue  # let go of meanwhile
        except OSError as exc:
            said.append(f"kept git's index.lock in {named}: {_why_stopped(exc)}")
            continue
        said.append(f"removed git's stale index.lock in {named}, which no process held ({lock})")
    return said


@dataclass
class Resumed:
    """What the resume brought back, said once each (:func:`said_of_resume`)."""

    agents: list[str] = field(default_factory=list)
    """``coder-1 on rlxs``, each resumed."""
    left_paused: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    """``coder-1 on rlxs: why``: its row stays paused, and can be restarted."""
    notes: list[str] = field(default_factory=list)


def resume_line(pause: Pause, agent: PausedAgent) -> str:
    """The one first message a resumed agent is given: one line, as a resume types it, saying
    whether its step was cut (:attr:`PausedAgent.cut`), and what it was waiting on when it was
    (:attr:`PausedAgent.waiting_on`): never "Nothing was cut" for one paused at a question or a
    draft, which nobody answered and nobody sent."""
    check = "check it (re-read `aisquare board` and `git status`) and redo it if it did not"
    if agent.waiting_on == "question":
        return (
            f"You are {agent.label}: rlx paused you at {pause.at}, in the middle of a step, to "
            "move its home, and has resumed your session after the move. A question or a menu "
            "was open on your screen and nobody answered it: rlx typed nothing into it. That "
            f"step was cut and may not have finished: {check}, and ask again what you were "
            "waiting on before you go on."
        )
    if agent.waiting_on == "draft":
        return (
            f"You are {agent.label}: rlx paused you at {pause.at}, in the middle of a step, to "
            "move its home, and has resumed your session after the move. A message to you was "
            "typed in your input box and not sent: rlx sent nothing, so it never reached you. "
            f"That step was cut and may not have finished: {check}, and ask the person to send "
            "their message again."
        )
    if agent.cut:
        return (
            f"You are {agent.label}: rlx paused you at {pause.at}, in the middle of a step, to "
            "move its home, and has resumed your session after the move. That step may not "
            "have finished: check it (re-read `aisquare board` and `git status`) and redo it "
            "if it did not, then carry on where you left off."
        )
    return (
        f"You are {agent.label}: rlx paused you at {pause.at}, between two steps, to move its "
        "home, and has resumed your session after the move. Nothing was cut: carry on where "
        "you left off, and ask again anything you were waiting on an answer to."
    )


def _resume_everything(pause: Pause, root: Path, say: Callable[[str], None]) -> Resumed:
    """Bring back what :func:`_pause_everything` paused, on the home at ``root`` as the move
    left it: rlxd, which the move stopped first (:func:`_start_rlxd_again`, #75), the watcher,
    and every agent it paused under its own label (each project's manager last, as a resume
    brings it back), each given :func:`resume_line` once. An agent paused
    before the move stays paused. One that does not come back is said, and its row stays
    paused, restartable. The record is written after each, so a run stopped here resumes the
    rest; it is removed once nothing is left to bring back."""
    resumed = Resumed(notes=list(pause.cleared))
    resumed.notes += [
        f"ended {agent.label} on {agent.project}, whose window was gone: it ran nothing"
        for agent in pause.lost
        if agent.state == "left"
    ]
    rlxd = _start_rlxd_again(pause, root, say)
    if rlxd is not None:
        resumed.notes.append(rlxd)
    if pause.watcher:
        why = _start_the_watcher()
        if why is not None:
            resumed.notes.append(f"the watcher did not start again: {why}")
    for agent in sorted(pause.agents, key=lambda one: one.role == "manager"):
        named = f"{agent.label} on {agent.project}"
        if agent.was == "paused" or agent.state == "left":
            if agent.was == "paused":
                resumed.left_paused.append(named)
            continue
        if agent.state == "resumed":
            resumed.agents.append(named)
            continue
        if agent.state == "failed":
            resumed.failed.append(f"{named}: {agent.why}")
            continue
        if agent.state != "paused":
            continue  # never paused: the run stopped before it got to it, and it still runs
        say(f"resuming {named}")
        try:
            agent.resumed_as = _resume_agent(agent, resume_line(pause, agent))
        except Exception as exc:
            agent.state, agent.why = "failed", _why_stopped(exc)
            resumed.failed.append(f"{named}: {agent.why}")
        else:
            agent.state = "resumed"
            resumed.agents.append(named)
            if agent.was == "limited":
                with contextlib.suppress(Exception):
                    _limited_again(_session_of(agent.resumed_as), agent.limit_resets_at)
        with contextlib.suppress(OSError):
            _save_pause(root, pause)
    if pause.remote:
        resumed.notes.append(
            "Remote comes back with rlx's service"
            if pause.service
            else "Remote comes back once rlx is open again"
        )
    if pause.windows:
        resumed.notes.append(
            f"{_count(len(pause.windows), 'other rlx window')} quit for the move: open "
            f"{'it' if len(pause.windows) == 1 else 'them'} again"
        )
    _forget_pause(root)
    return resumed


def _session_of(agent_id: str | None) -> str | None:
    from aisquare.core.store import store_session

    if agent_id is None:
        return None
    with store_session() as store:
        row = store.get_fleet_agent(agent_id)
    return row.session_id if row is not None else None


def said_of_resume(resumed: Resumed) -> list[str]:
    """What the resume did, line by line, for a person."""
    lines: list[str] = []
    if resumed.agents:
        lines.append(f"resumed {_count(len(resumed.agents), 'agent')}: {', '.join(resumed.agents)}")
    if resumed.left_paused:
        lines.append(f"left paused, as before the move: {', '.join(resumed.left_paused)}")
    for failed in resumed.failed:
        lines.append(
            f"did not come back: {failed}; it stays paused: open it in rlx and press Resume"
        )
    return lines + resumed.notes


# --- moving the paths a file holds -------------------------------------------------------------

_DELIMITER = r"""/\\\s'"`;,:()\[\]{}<>|"""


class _Mover:
    """Moves each path under the old home in a value to its place in the new: the root to the
    new root, and the name below it by :func:`paths.new_place`. Any other value is left as it
    is. Idempotent: no new place starts with an old name."""

    def __init__(
        self, spellings: Sequence[str], new_root: str, *, home_spelled: str | None
    ) -> None:
        self._to: dict[str, str] = {spelling: new_root for spelling in spellings}
        if home_spelled is not None:
            self._to[home_spelled] = "~/" + paths.HOME_NAME
        for spelling, root in list(self._to.items()):
            if "\\" in spelling:  # a Windows path, as JSON or TOML escape it
                self._to[spelling.replace("\\", "\\\\")] = root.replace("\\", "\\\\")
        roots = "|".join(re.escape(root) for root in sorted(self._to, key=len, reverse=True))
        self._pattern = re.compile(
            rf"(?P<root>{roots})(?:(?P<sep>[/\\]{{1,2}})(?P<first>[^{_DELIMITER}]+))?"
            rf"(?=$|[{_DELIMITER}])"
        )

    def text(self, value: str) -> str:
        return self._pattern.sub(self._moved, value)

    def _moved(self, found: re.Match[str]) -> str:
        root = self._to[found.group("root")]
        first = found.group("first")
        if first is None:
            return root
        sep = found.group("sep")
        return root + sep + sep.join(paths.new_place(first) or (first,))

    def value(self, value: object) -> object:
        """``value`` (JSON's: a dict, a list, a string, …) with every string moved, keys too."""
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, list):
            return [self.value(item) for item in value]
        if isinstance(value, dict):
            return {self.text(str(key)): self.value(item) for key, item in value.items()}
        return value

    def stored(self, value: str) -> str:
        """A stored value moved: walked as JSON when it is a JSON object or array, else as
        text. One with nothing to move comes back as it is."""
        if value.lstrip()[:1] in ("{", "["):
            try:
                loaded = json.loads(value)
            except ValueError:
                return self.text(value)
            moved = self.value(loaded)
            if moved == loaded:
                return value
            compact = '": ' not in value and '", "' not in value
            return json.dumps(moved, ensure_ascii=False, separators=(",", ":") if compact else None)
        return self.text(value)


def _mover_of(journal: Journal) -> _Mover:
    spelled = None if journal.named else "~/" + paths.OLD_HOME_NAME
    return _Mover(journal.spellings, journal.new_root, home_spelled=spelled)


def _home_spellings(root: Path) -> list[str]:
    found = [str(root)]
    with contextlib.suppress(OSError):
        resolved = os.path.realpath(root)
        if resolved not in found:
            found.append(resolved)
    if sys.platform == "win32":
        found += [spelling.replace("\\", "/") for spelling in list(found)]
    return found


# --- the move ----------------------------------------------------------------------------------


@dataclass
class Moved:
    """What a move did."""

    old_root: Path
    new_root: Path
    named: bool
    backup: Path
    """The store's copy from before the move, kept until the next release."""
    copied: list[str] = field(default_factory=list)
    """The Keychain logins copied, by account (``claude-code 2``)."""
    pinned: list[str] = field(default_factory=list)
    """The logins too long to copy, kept under their old names by a pin (``claude-code 4``)."""
    notes: list[str] = field(default_factory=list)
    left: list[str] = field(default_factory=list)
    """What still names the old home, left as written (``team_event.text: 3``)."""
    linked: bool = False
    cache_dropped: bool = False
    resumed: list[str] = field(default_factory=list)
    """What the move paused and brought back after it (:func:`said_of_resume`)."""
    finished_earlier: bool = False
    """The home had moved already: a run before this one moved it and stopped before it
    brought back what it paused, which this run did."""

    def as_json(self) -> dict[str, Any]:
        """The move as ``--json`` reports it (``rlx upgrade`` reads it back from the new
        install's ``move-home``)."""
        return {
            "moved": True,
            "old_home": str(self.old_root),
            "home": str(self.new_root),
            "in_place": self.named,
            "backup": str(self.backup),
            "keychain_copied": list(self.copied),
            "keychain_pinned": list(self.pinned),
            "linked": self.linked,
            "left": list(self.left),
            "notes": list(self.notes),
            "cache_dropped": self.cache_dropped,
            "downgrade": DOWNGRADE_GAP,
            "resumed": list(self.resumed),
            "finished_earlier": self.finished_earlier,
        }


MOVE_LOCK_PREFIX = ".rlx-home-move-"
"""The move lock's name, before its digest: a hidden file beside the home it is for."""
_MOVE_LOCK_TRIES = 5
"""Takes of the move lock that may find its file removed by a holder as it let go."""
ANOTHER_MOVE = "another move of this home, or a drop of its cache, is running"


@contextlib.contextmanager
def _one_at_a_time(old_root: str, *, named: bool) -> Iterator[None]:
    """Hold this home's move lock (:func:`move_lock_path`); refuse while another move holds it.

    Removed as it is let go, so no lock is left behind a move (#62: one was left in the
    system's temp folder per home ever moved, thousands of them where a suite's homes came and
    went). A process that took the lock of a file its holder had just removed takes the one
    there now, so two movers still never hold it at once."""
    lock = move_lock_path(old_root, named=named)
    fd = _take_the_move_lock(lock)
    try:
        yield
    finally:
        _let_go_of_the_move_lock(lock, fd)


def move_lock_path(old_root: str, *, named: bool) -> Path:
    """The move lock of the home at ``old_root``: ``.rlx-home-move-<digest>.lock`` in the folder
    that holds the home, outside the tree the move renames (Windows renames no folder with a
    file open in it), and found the same way by every process: not in the temp folder, which
    can be another for each agent (#57).

    A home a variable names is keyed by its real path, its folder too, so a link to it or
    another spelling of it is the same home (the tester's NB2 on #31). The default home keeps
    its own spelling, ``~/.aisquare``: its real path is ``~/.rlx`` once linked, so a run that
    came after the link and before the move was done would have held another lock."""
    key = os.path.realpath(old_root) if named else old_root
    digest = hashlib.sha256(key.encode("utf-8", "surrogatepass")).hexdigest()[:16]
    return Path(key).parent / f"{MOVE_LOCK_PREFIX}{digest}.lock"


def _take_the_move_lock(lock: Path) -> int:
    """The move lock taken, at once or not at all, as a descriptor :func:`_let_go_of_the_move_lock`
    closes. Raises :class:`MigrationRefused` while another process holds it, or when it cannot
    be made (a folder the home is in that its user may not write)."""
    for _ in range(_MOVE_LOCK_TRIES):
        try:
            fd = open_lock_file(lock, mode=0o600)
        except OSError as exc:
            raise MigrationRefused(_no_move_lock(lock, exc)) from exc
        try:
            acquire(fd, wait_s=0)
        except TimeoutError:
            os.close(fd)
            raise MigrationRefused(ANOTHER_MOVE) from None
        except OSError as exc:
            os.close(fd)
            raise MigrationRefused(_no_move_lock(lock, exc)) from exc
        except BaseException:
            os.close(fd)
            raise
        if _still_the_file(fd, lock):
            return fd
        os.close(fd)  # its holder removed it as it let go: the lock is the file there now
    raise MigrationRefused(ANOTHER_MOVE)


def _no_move_lock(lock: Path, exc: OSError) -> str:
    return f"its lock beside the home could not be taken ({lock}: {exc.strerror or exc})"


def _still_the_file(fd: int, lock: Path) -> bool:
    """Whether ``fd`` is the file at ``lock`` still: not one a holder removed as it let go."""
    try:
        there = os.stat(lock)
    except OSError:
        return False
    held = os.fstat(fd)
    return (there.st_dev, there.st_ino) == (held.st_dev, held.st_ino)


def _let_go_of_the_move_lock(lock: Path, fd: int) -> None:
    """The move lock let go and its file removed. On POSIX it is removed while still held, so a
    process that opens it after this finds none, or a new one, and one that opened it before
    sees it gone once it holds it (:func:`_still_the_file`). Windows removes no file open
    anywhere: let go first, then removed unless another process has it open, which removes it
    in its turn."""
    if sys.platform == "win32":
        with contextlib.suppress(OSError):
            unlock(fd)
        os.close(fd)
        with contextlib.suppress(OSError):
            os.unlink(lock)
        return
    try:
        if _still_the_file(fd, lock):
            with contextlib.suppress(OSError):
                os.unlink(lock)
    finally:
        os.close(fd)  # and the lock with it


def _names_the_default_home(environment: Mapping[str, str] | None = None) -> bool:
    """Whether ``RLX_HOME`` or ``AISQUARE_HOME`` names ``~/.aisquare`` itself: the fleet hands
    every window it opens the home by both names, resolved (``services.fleet``), and a shell
    started from one inherits them. Such a home is the default one, moved to ``~/.rlx`` and
    linked: laid out in place, the next rlx without the variable read ``~/.aisquare`` as an old
    home with no store, and made an empty one (the tester's blocker 3 on #31)."""
    named = paths.named_home(environment)
    return named is not None and paths._names_the_old_default(named, Path.home())


def _without_home_variables() -> dict[str, str]:
    """This process's environment without the two home variables: the default home's rule."""
    return {
        name: value
        for name, value in os.environ.items()
        if name not in (paths.RLX_HOME_ENV, paths.HOME_ENV_VAR)
    }


@contextlib.contextmanager
def _as_the_default_home() -> Iterator[None]:
    """For a move of the default home a variable names (:func:`_names_the_default_home`), the
    variables set aside while it runs, so every path ``core.paths`` builds follows the default
    home's rule (``~/.aisquare`` until its rename, ``~/.rlx`` after), and put back after."""
    if not _names_the_default_home():
        yield
        return
    kept = {
        name: os.environ.pop(name)
        for name in (paths.RLX_HOME_ENV, paths.HOME_ENV_VAR)
        if name in os.environ
    }
    try:
        yield
    finally:
        os.environ.update(kept)


def move_home(
    *,
    drop_cache: bool = False,
    say: Callable[[str], None] = lambda line: None,
    pause: bool = False,
) -> Moved | None:
    """Move this process's home to the new layout, or resume a move a crash left: the steps
    of the module's docstring. ``None`` when the home needs no move. Raises
    :class:`MigrationRefused` (nothing touched) while the home is not quiet or cannot be moved,
    and :class:`MigrationFailed` when a step fails: rolled back before
    :data:`FORWARD_ONLY`, else left for the next run to finish.

    With ``pause`` (0.10.2.1), a busy home is not refused: what runs on it is paused, the home
    moved, and all of it resumed (:func:`_pause_move_resume`); the caller asked first."""
    with _as_the_default_home():
        if pause:
            return _pause_move_resume(drop_cache=drop_cache, say=say)
        return _move_home(drop_cache=drop_cache, say=say)


def _pause_move_resume(*, drop_cache: bool, say: Callable[[str], None]) -> Moved | None:
    """:func:`move_home` with ``pause``, holding the home's move lock throughout, so a second
    run (another click) is refused while this one pauses, moves or resumes:

    1. what runs on the home is read (:func:`what_pauses`) and recorded (:data:`PAUSE_RECORD`)
       before anything is stopped; the move is refused, nothing stopped, for what it cannot
       pause;
    2. rlxd is stopped first (:func:`_stop_rlxd`, #75), then the rest paused
       (:func:`_pause_everything`), and the service stopped as every move stops it: what will
       not stop has what was stopped resumed, and the move refused for it;
    3. the home is moved by the steps of the module's docstring, unchanged;
    4. everything is resumed (:func:`_resume_everything`), rlxd first: on the new home after
       the move, on the old one after a move that was rolled back. A move left part-way (it
       failed after :data:`FORWARD_ONLY`, or its roll-back stopped, or a run refused while its
       journal is unfinished: :func:`_hold_part_way`) resumes nothing, starts nothing, and
       keeps the record: every command is refused on such a home, and the next run finishes
       it and resumes them.

    A run that stopped part-way (a crash, a kill) left the record: the next run takes it up,
    finishes the move as :func:`_unfinished_move` has it, and resumes what it names; one that
    stopped after the move, before the resume, has the resume made by the next run alone."""
    found = planned_move()
    left = _read_pause(paths.home_of()[0])
    if found is None:
        if left is None:
            return None
        return _resume_a_finished_move(left, say)
    with _one_at_a_time(str(found.old_root), named=found.named):
        root = found.journal.root if found.journal is not None else found.old_root
        try:
            # A move part-way is read no further than its journal: nothing can have started on
            # such a home (every command is refused on it), and its store is not opened where
            # it may be in neither layout's place.
            now = what_pauses() if found.journal is None else WhatPauses()
        except Exception as exc:
            raise MigrationRefused(
                f"whether anything runs on the home could not be told ({_why_stopped(exc)})"
            ) from exc
        if now.blocked:
            if left is not None:
                _refused_after_pausing(left, found, say, now.blocked[0])
            raise MigrationRefused(now.blocked[0])
        pause = _merged(left, now, found)
        try:
            _save_pause(root, pause)
        except OSError as exc:
            raise MigrationRefused(
                f"its record of what it pauses could not be written ({_why_stopped(exc)})"
            ) from exc
        if found.journal is None:
            say(f"pausing what runs on the home: {found.shown}")
        # From the first stop on, whatever raises has what was paused resumed, never a fleet left
        # stopped: a record that cannot be written (a full disk), a watcher whose stop raised,
        # a service whose stop raised what it does not say (review of #758, MINOR 3).
        try:
            # rlxd first (#75): one that will not stop refuses the move with nothing paused.
            _stop_rlxd(pause, root, say)
            _pause_everything(pause, root, say)
        except _NotPaused as exc:
            _refused_after_pausing(pause, found, say, str(exc))
        except Exception as exc:
            _refused_after_pausing(pause, found, say, f"the pause stopped ({_why_stopped(exc)})")
        try:
            # Started again after the move when this run stopped it, or when the record says
            # it ran: a run that stopped part-way stopped it already.
            stopped = _stop_the_service() or pause.service
        except MigrationRefused as exc:
            _refused_after_pausing(pause, found, say, exc.reason)
        except Exception as exc:
            # It may have stopped: started again when it ran, as it is only when none runs, and
            # never on a home part-way moved, whose next run starts it (the record says it ran).
            why = f"rlx's service did not stop ({_why_stopped(exc)})"
            if pause.service and not _part_way(found):
                why = f"{why}; {_start_the_service_again()}"
            _refused_after_pausing(pause, found, say, why)
        try:
            still = _what_still_runs()
            if still is not None:
                raise MigrationRefused(still)
            moved = _move_locked(found, drop_cache=drop_cache, say=say)
        except MigrationFailed as exc:
            if not exc.rolled_back:
                # Left part-way: nothing is started on a home half moved, rlx's service no
                # more than rlxd or an agent; the record keeps its stop (#75's MINOR D).
                _hold_part_way(pause, found, exc, service=stopped)
                raise
            if stopped:
                exc.reason = f"{exc.reason}; {_start_the_service_again()}"
                exc.args = (exc.reason,)
            exc.resumed = said_of_resume(_resume_everything(pause, Path(pause.old_root), say))
            raise
        except MigrationRefused as exc:
            if _part_way(found):
                # Its journal unfinished (a write that failed as a run took it up, a refusal
                # after the pause): nothing is started on a home half moved (#75's B1).
                _hold_part_way(pause, found, exc, service=stopped)
                raise
            if stopped:
                exc.reason = f"{exc.reason}; {_start_the_service_again()}"
                exc.args = (exc.reason,)
            exc.resumed = said_of_resume(_resume_everything(pause, _home_now(found), say))
            raise
        service_said = _start_the_service_after_the_move(ran=stopped)
        if service_said is not None:
            moved.notes.append(service_said)
        say("resuming what the move paused")
        moved.resumed = said_of_resume(_resume_everything(pause, moved.new_root, say))
        return moved


def _home_now(found: Plan) -> Path:
    """Where the home is now, by what is on disk: the new root once the default home's root
    was renamed (the old name gone, or a link to the new one once step ``link`` made it),
    else the old."""
    old = found.old_root
    renamed = not os.path.lexists(old) or _a_link(old)
    if not found.named and os.path.isdir(found.new_root) and renamed:
        return found.new_root
    return old


def _part_way(found: Plan) -> bool:
    """Whether the home's move is part-way now, by its journal on disk
    (``paths.unfinished_home_move_at``) at either root: one a run took up, or one this run
    began and could not take back."""
    roots = {found.old_root, found.new_root}
    return any(paths.unfinished_home_move_at(root) is not None for root in roots)


def _hold_part_way(
    pause: Pause, found: Plan, refused: MigrationRefused | MigrationFailed, *, service: bool
) -> None:
    """A refusal that leaves the home's move part-way, its journal unfinished (#75's B1), or
    a failure that does (one not rolled back, MINOR D): on a home half moved, where every
    command is refused, nothing is brought back or started (no agent, not the watcher, not
    rlxd, not the service), and the record of what was paused is kept, rlxd's stop and the
    service's in it, so the next run of the move finishes it and brings all of it back. The
    exception says so, and is marked part-way (MINOR C)."""
    pause.service = pause.service or service
    with contextlib.suppress(OSError):
        _save_pause(_home_now(found), pause)
    held = []
    if any(agent.state == "paused" for agent in pause.agents) or pause.watcher:
        held.append("what it paused stays paused")
    if pause.rlxd_stopped:
        held.append("rlxd stays stopped")
    if pause.service:
        held.append("rlx's service stays stopped")
    said = ", ".join(held) or "nothing is started on it"
    refused.reason = (
        f"{refused.reason}. The home's move is part-way: {said} until the move is run again, "
        "which finishes it and brings everything back"
    )
    refused.args = (refused.reason,)
    refused.part_way = True


def _refused_after_pausing(
    pause: Pause, found: Plan, say: Callable[[str], None], reason: str
) -> NoReturn:
    """What was paused resumed, on the home as it stands, and the move refused for ``reason``:
    nothing of the home was moved. Unless its move is part-way (:func:`_hold_part_way`):
    then nothing is resumed, and the record is kept for the next run."""
    refused = MigrationRefused(reason)
    if _part_way(found):
        _hold_part_way(pause, found, refused, service=False)
        raise refused
    refused.resumed = said_of_resume(_resume_everything(pause, _home_now(found), say))
    raise refused


def _resume_a_finished_move(pause: Pause, say: Callable[[str], None]) -> Moved:
    """The home moved, and the run that moved it stopped before it brought back what it paused:
    brought back now, under the move's lock."""
    with _one_at_a_time(pause.old_root, named=pause.named):
        root = paths.home_of()[0]
        # The service, which the run stopped and may not have started again (it is started
        # again only when none runs), or one that starts at login (SV1).
        service_said = _start_the_service_after_the_move(ran=pause.service)
        notes = [service_said] if service_said is not None else []
        say("resuming what the move paused")
        resumed = said_of_resume(_resume_everything(pause, root, say))
    return Moved(
        Path(pause.old_root),
        root,
        pause.named,
        _move_folder(root) / paths.OLD_STORE,
        notes=notes,
        resumed=resumed,
        finished_earlier=True,
    )


def _what_still_runs() -> str | None:
    """What still runs on the home once everything was paused and the service stopped, in one
    plain line, or ``None``: the move is made only on a quiet home, as ever."""
    try:
        running = running_on_home()
    except Exception as exc:  # a home that cannot be told quiet is not moved
        return f"whether anything runs on the home could not be told ({_why_stopped(exc)})"
    if not running:
        return None
    first = re.sub(r":\s*(stop it|close them|quit it|end it|turn it off)\b.*$", "", running[0])
    return f"after the pause, this still runs on the home: {first}"


def _move_home(*, drop_cache: bool, say: Callable[[str], None]) -> Moved | None:
    """:func:`move_home`, the home's variables as the move reads them."""
    found = planned_move()
    if found is None:
        return None
    stopped = _stop_the_service()
    try:
        moved = _move_quiet_home(found, drop_cache=drop_cache, say=say)
    except (MigrationRefused, MigrationFailed) as exc:
        # Never started on a home half moved, as the pausing move holds it (#19, SP1): rlxd,
        # which runs it now, reads no move's journal, and would serve the home as it stands.
        held = (isinstance(exc, MigrationFailed) and not exc.rolled_back) or _part_way(found)
        if stopped and held:
            exc.reason = (
                f"{exc.reason}; rlx's service stays stopped until the move is run again, "
                "which finishes it"
            )
            exc.args = (exc.reason,)
        elif stopped:
            exc.reason = f"{exc.reason}; {_start_the_service_again()}"
            exc.args = (exc.reason,)
        raise
    service_said = _start_the_service_after_the_move(ran=stopped)
    if service_said is not None:
        moved.notes.append(service_said)
    return moved


def _stop_the_service() -> bool:
    """Stop the rlx service (``services.service_host``) for the move, as a quit request does:
    whether one ran. It lives on the home the move renames, so the move stops it first and
    starts it again after (the owner's brief, item 4), on the home where the move left it.
    :class:`MigrationRefused` when it will not stop."""
    from aisquare.services import service_host

    try:
        return service_host.stop_service()
    except service_host.ServiceError as exc:
        raise MigrationRefused(str(exc)) from exc  # the caller says what it did not do


def _start_the_service_after_the_move(*, ran: bool) -> str | None:
    """The service once the home is moved, and in a finished move's resume (SV1): started again
    when it ran before the move (``ran``: this run stopped it, or the move's record says it
    ran), and started now when it did not but starts at login, as the next login would start
    it, so the tray shows now and not only from that login, or is on by default with no item
    yet (``service_login.on_by_default``, SV2). ``None`` when none: a service the person turned
    off stays off. A move refused or rolled back starts only what it stopped.

    One that did not run starts from its login item as this install writes it for the home
    where it now is (``service_login.refresh_the_item``, as ``rlx service start`` refreshes it
    first): an upgrade's move runs before the upgrade refreshes the item, and launchd keeps the
    job it loads as it was loaded until the next login. Never raises, as
    :func:`_start_the_service_again`."""
    if ran:
        return _start_the_service_again()
    from aisquare.services import service_host, service_login

    try:
        if not service_login.the_service_runs_here():  # native Windows: rlxd, started already
            service_login.refresh_the_item()
            return None
        at_login = service_login.starts_at_login()
        # Or with no item yet, nothing chosen on the default home: on by default (SV2).
        if not at_login and not service_login.on_by_default():
            return None
        service_login.refresh_the_item()
    except Exception as exc:  # never a fleet left paused for it
        return f"the {service_host.SERVICE} was not started ({_why_stopped(exc)})"
    return _start_the_service_again(ran=False, by_default=not at_login)


def _start_the_service_again(*, ran: bool = True, by_default: bool = False) -> str:
    """Start the rlx service :func:`_stop_the_service` stopped (``ran``), or one that did not
    run and starts at login (:func:`_start_the_service_after_the_move`), by this install: what
    the move says of it. It never raises: each caller resumes the fleet after it, and a service
    that would not start (its log folder or file not made, its process not started: an
    ``OSError`` as well as a ``ServiceError``) is said, never a fleet left paused for it (the
    reviewer's MINOR 2 on #758, round 2)."""
    from aisquare.services import service_host

    try:
        service = service_host.start_service()
    except service_host.ServiceError as exc:
        return service_host.not_started(str(exc), again=ran)
    except Exception as exc:
        again = " again" if ran else ""
        return f"the {service_host.SERVICE} did not start{again} ({_why_stopped(exc)})"
    if not ran:
        why = service_host.why_it_runs_now(by_default)
        return f"the {service_host.SERVICE} runs now (pid {service.pid}), {why}"
    return f"the {service_host.SERVICE} runs again (pid {service.pid})"


def _move_quiet_home(found: Plan, *, drop_cache: bool, say: Callable[[str], None]) -> Moved:
    """:func:`move_home` once the service is stopped: refused unless the home is quiet."""
    try:
        running = running_on_home()
    except Exception as exc:  # a home that cannot be told quiet is not moved
        raise MigrationRefused(
            f"whether anything runs on the home could not be told ({_why_stopped(exc)})"
        ) from exc
    if running:
        raise MigrationRefused(f"{len(running)} thing(s) run on this home", running)
    with _one_at_a_time(str(found.old_root), named=found.named):
        return _move_locked(found, drop_cache=drop_cache, say=say)


def _move_locked(found: Plan, *, drop_cache: bool, say: Callable[[str], None]) -> Moved:
    """The move's steps, the home quiet and its move lock held by the caller."""
    journal = found.journal
    if journal is None:
        journal = Journal(
            old_root=str(found.old_root),
            new_root=str(found.new_root),
            named=found.named,
            spellings=_home_spellings(found.old_root),
            started_at=datetime.now(UTC),
        )
        try:
            _save_move_journal(journal)
        except OSError as exc:
            _forget_a_journal_never_begun(journal)
            raise MigrationRefused(
                f"its journal could not be written ({_why_stopped(exc)})"
            ) from exc
        say(f"moving the home: {found.shown}")
    elif journal.rolling_back:
        _roll_back_or_refuse(journal)
        raise MigrationFailed("a roll-back a crash stopped was finished", rolled_back=True)
    else:
        # Written again first: one taken up from its copy has its journal whole again, even
        # when every step is done and no step writes it (:data:`JOURNAL_COPY`).
        try:
            _save_move_journal(journal)
        except OSError as exc:
            raise MigrationRefused(_stopped_writing(exc, journal, "run the move again")) from exc
        say(f"resuming the home's move: {found.shown}")
    try:
        _run_move_steps(journal, say)
    except MigrationRefused:
        raise
    except Exception as exc:
        if journal.forgetting:
            raise MigrationFailed(_why_stopped(exc), rolled_back=False) from exc
        say(f"the move stopped ({_why_stopped(exc)}): rolling it back")
        try:
            _roll_back_move(journal)
        except Exception as undo:
            raise MigrationFailed(
                f"{_why_stopped(exc)}; and its roll-back stopped too "
                f"({_why_stopped(undo)}): run it again to finish the roll-back",
                rolled_back=False,
            ) from undo
        raise MigrationFailed(_why_stopped(exc), rolled_back=True) from exc
    moved = Moved(
        Path(journal.old_root),
        Path(journal.new_root),
        journal.named,
        _move_folder(journal.root) / paths.OLD_STORE,
        copied=[
            f"{item.agent} {item.slot}"
            for item in journal.items
            if item.state in ("copied", "forgotten")
        ],
        pinned=[f"{item.agent} {item.slot}" for item in journal.items if item.state == "pinned"],
        notes=list(journal.notes),
        left=list(journal.left),
        linked=journal.linked,
    )
    if drop_cache:
        try:
            _drop_the_cache()
            moved.cache_dropped = True
        except MigrationRefused as exc:
            moved.notes.append(f"the cache was not dropped: {exc.reason}")
    return moved


def _why_stopped(exc: BaseException) -> str:
    if isinstance(exc, MigrationFailed):
        return exc.reason
    if isinstance(exc, OSError):
        return f"{exc.filename or ''}: {exc.strerror or exc}".lstrip(": ")
    return str(exc) or type(exc).__name__


_MOVE_STEPS: dict[str, Callable[[Journal], None]] = {}


def _move_step(name: str) -> Callable[[Callable[[Journal], None]], Callable[[Journal], None]]:
    def register(function: Callable[[Journal], None]) -> Callable[[Journal], None]:
        _MOVE_STEPS[name] = function
        return function

    return register


def _run_move_steps(journal: Journal, say: Callable[[str], None]) -> None:
    for name in STEPS:
        if name in journal.steps:
            continue
        if name != "done":
            _MOVE_STEPS[name](journal)
        journal.steps.append(name)
        _save_move_journal(journal)


@_move_step("backup")
def _back_up_store(journal: Journal) -> None:
    """The store copied by SQLite's backup API, after a checkpoint, into the journal's folder;
    and what the check after the rewrite compares with."""
    root = journal.root
    store = root / paths.OLD_STORE
    copy = _move_folder(root) / paths.OLD_STORE
    copy.parent.mkdir(parents=True, exist_ok=True)
    if store.is_file():
        with contextlib.closing(sqlite3.connect(str(store), timeout=5.0)) as source:
            source.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            with contextlib.closing(sqlite3.connect(str(copy))) as target:
                source.backup(target)
                verdict = target.execute("PRAGMA integrity_check").fetchone()
        if verdict is None or verdict[0] != "ok":
            raise MigrationFailed("the store's backup did not read back whole", rolled_back=False)
    journal.accepted = _replayable_rows()
    journal.signed_in = _signed_in_slots()


@_move_step("keychain")
def _copy_logins(journal: Journal) -> None:
    """Each managed slot's Keychain item copied to the name its new place hashes to, as Claude
    Code writes one, and read back by its own lookup (the manager's condition 8 on #31)."""
    if not journal.items:
        journal.items = _logins_to_copy(journal)
        _save_move_journal(journal)
    for item in journal.items:
        if item.state in ("copied", "absent", "pinned"):
            continue
        old = accounts_core.keychain_item_data(item.old, item.account)
        if old.unreadable is not None:
            raise MigrationFailed(
                f"the login of {item.agent} account {item.slot} could not be read: "
                f"{old.unreadable}",
                rolled_back=False,
            )
        if old.data is None:
            item.state = "absent"
            _save_move_journal(journal)
            continue
        if item.state == "planned" and not accounts_core.keychain_copy_fits(
            item.new, item.account, old.data
        ):
            # Too long for `security -i`'s line, and never put on a command line: the slot keeps
            # its old item's name instead (the owner's brief's alternative, #2071's note).
            _pin_the_slot(item, journal)
            continue
        if item.state == "planned":
            there = accounts_core.keychain_item_data(item.new, item.account)
            if there.data is not None:
                if there.printed != old.printed:
                    raise MigrationFailed(
                        f"the Keychain already holds another login under {item.new!r}",
                        rolled_back=False,
                    )
                item.existed = True
            item.state = "copying"
            _save_move_journal(journal)
        if not item.existed:
            why = accounts_core.add_keychain_item(item.new, item.account, old.data)
            if why is not None:
                raise MigrationFailed(
                    f"the login of {item.agent} account {item.slot} was not copied: {why}",
                    rolled_back=False,
                )
        copy = accounts_core.keychain_item_data(item.new, item.account)
        if copy.data is None or copy.printed != old.printed:
            raise MigrationFailed(
                f"the copy of {item.agent} account {item.slot}'s login read back differently",
                rolled_back=False,
            )
        item.state = "copied"
        _save_move_journal(journal)
    accounts_core.forget_keychain_reads()


def _the_slot(item: Copied) -> ClaudeAccount:
    """``item``'s account where the home keeps it now, in whichever layout it is in."""
    return accounts_core._managed(item.slot, item.agent)


def _pin_the_slot(item: Copied, journal: Journal) -> None:
    """Pin ``item``'s slot to the directory its item is named by now, its raw
    ``CLAUDE_CONFIG_DIR`` before the move (``core.claude_accounts.pin_keychain_dir``), so after
    the move Claude Code and rlx still name the old item; nothing is copied, nothing deleted."""
    account = _the_slot(item)
    raw = accounts_core.launch_env(account)[accounts_core.CONFIG_DIR_VAR]
    accounts_core.pin_keychain_dir(account, raw)
    item.state = "pinned"
    _save_move_journal(journal)


def _logins_to_copy(journal: Journal) -> list[Copied]:
    """The Keychain items the move copies: each managed slot whose item is named by its config
    dir (Claude Code's), on macOS, under ``CLAUDE_SECURESTORAGE_CONFIG_DIR`` none (it names
    the item then, wherever the slot is)."""
    if not accounts_core.keychain_platform():
        return []
    mover = _mover_of(journal)
    account_name = accounts_core.keychain_account()
    found: list[Copied] = []
    for account in accounts_core.all_managed_accounts():
        old = accounts_core.keychain_item(account)
        if old is None:
            continue
        there = Path(mover.text(str(account.config_dir)))
        new = accounts_core.keychain_item(account.model_copy(update={"config_dir": there}))
        if new is None or new == old:
            continue
        found.append(
            Copied(agent=account.agent, slot=account.slot, account=account_name, old=old, new=new)
        )
    return found


def _planned_renames(root: Path) -> list[Rename]:
    """Each old name at ``root``'s top and its new place, the store last of all: in a named home,
    its rename is the one that makes the home read as new (``paths.layout_of``), its sidecars
    just before it."""
    found = [
        (name, place) for name in os.listdir(root) if (place := paths.new_place(name)) is not None
    ]
    found.sort(
        key=lambda entry: (
            entry[0] == paths.OLD_STORE,
            entry[0].startswith(paths.OLD_STORE),
            entry[0],
        )
    )
    return [Rename(source=[name], target=list(place)) for name, place in found]


def _rename_once(source: Path, target: Path) -> None:
    """One rename of the move (a seam the tests crash between)."""
    os.rename(source, target)


@_move_step("move")
def _rename_names(journal: Journal) -> None:
    """Each old name renamed to its new place, the store last; the default home's root then
    renamed to ``~/.rlx``. Each written down before it is made, and found made on a resume."""
    root = Path(journal.old_root)
    if not journal.renames_planned and not journal.flipped:
        journal.renames = _planned_renames(root)
        journal.renames_planned = True
        _save_move_journal(journal)
    for rename in journal.renames:
        if rename.done or journal.flipped:
            continue
        source, target = root.joinpath(*rename.source), root.joinpath(*rename.target)
        if not os.path.lexists(source):
            # Made before a crash, or nothing there now (a lock let go, a sidecar the
            # checkpoint took).
            rename.done = os.path.lexists(target)
            rename.skipped = not rename.done
            _save_move_journal(journal)
            continue
        for depth in range(1, len(rename.target)):
            parent = root.joinpath(*rename.target[:depth])
            if not parent.exists():
                journal.made.append(rename.target[:depth])
                _save_move_journal(journal)
                parent.mkdir()
        if _an_empty_folder(target):
            target.rmdir()
        _rename_once(source, target)
        rename.done = True
        _save_move_journal(journal)
    if not journal.named and not journal.flipped:
        new_root = Path(journal.new_root)
        if os.path.lexists(new_root) and not os.path.lexists(root):
            journal.flipped = True  # made before a crash
        else:
            _rename_once(root, new_root)
            journal.flipped = True
        _save_move_journal(journal)


@_move_step("rewrite")
def _rewrite_paths(journal: Journal) -> None:
    """The paths the store holds, in one transaction; the home's own files; and every launch
    record, re-issued by the seal code with its paths moved."""
    mover = _mover_of(journal)
    store = paths.db_path()
    if store.is_file():
        connection = sqlite3.connect(str(store), timeout=5.0)
        with contextlib.closing(connection), connection:  # one transaction, then closed
            _move_store_paths(connection, mover, journal.spellings)
            journal.left = _paths_left_in(connection, mover, journal.spellings)
    for place in HOME_FILES:
        _move_file_paths(journal, place(), mover)
    seals = paths.launch_seals_dir()
    if seals.is_dir():
        _copy_aside(journal, seals, tree=True)
        failed, skipped = launch_seal.reissue(mover.value)
        if failed:
            raise MigrationFailed(
                f"the launch records were not re-issued: {'; '.join(failed)}", rolled_back=False
            )
        journal.notes += [f"a launch record left as written ({one})" for one in skipped]


def _text_columns(connection: sqlite3.Connection) -> dict[str, list[str]]:
    tables = [
        name
        for (name,) in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND sql NOT LIKE "
            "'CREATE VIRTUAL TABLE%' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '%_fts%'"
        )
    ]
    found: dict[str, list[str]] = {}
    for table in tables:
        found[table] = [
            row[1]
            for row in connection.execute(f'PRAGMA table_info("{table}")')
            if (row[2] or "").upper() in ("TEXT", "")
        ]
    return found


def _rows_naming(
    connection: sqlite3.Connection, table: str, column: str, spellings: Sequence[str]
) -> list[tuple[int, str]]:
    where = " OR ".join(f'instr("{column}", ?) > 0' for _ in spellings)
    return [
        (rowid, value)
        for rowid, value in connection.execute(
            f'SELECT rowid, "{column}" FROM "{table}" WHERE {where}', tuple(spellings)
        )
        if isinstance(value, str)
    ]


def _move_store_paths(
    connection: sqlite3.Connection, mover: _Mover, spellings: Sequence[str]
) -> None:
    columns = _text_columns(connection)
    for table, column in STORE_COLUMNS:
        if column not in columns.get(table, []):
            continue
        for rowid, value in _rows_naming(connection, table, column, spellings):
            moved = mover.stored(value)
            if moved != value:
                connection.execute(
                    f'UPDATE "{table}" SET "{column}" = ? WHERE rowid = ?', (moved, rowid)
                )


def _paths_left_in(
    connection: sqlite3.Connection, mover: _Mover, spellings: Sequence[str]
) -> list[str]:
    """Each column outside :data:`STORE_COLUMNS` that still names a path under the old home,
    with how many rows: prose, left as written."""
    rewritten = set(STORE_COLUMNS)
    left: list[str] = []
    for table, names in _text_columns(connection).items():
        for column in names:
            if (table, column) in rewritten:
                continue
            count = sum(
                1
                for _rowid, value in _rows_naming(connection, table, column, spellings)
                if mover.stored(value) != value
            )
            if count:
                left.append(f"{table}.{column}: {count}")
    return left


SLOT_FILE_LIMIT = 8 * 1024 * 1024
"""The largest file at a slot's top the hook step copies aside: settings and trust records are
small; a transcript or a history is never one a refresh writes."""


def _slot_files(directory: Path) -> set[Path]:
    """The regular files at ``directory``'s top (no link followed) up to :data:`SLOT_FILE_LIMIT`."""
    found: set[Path] = set()
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return found
    for entry in entries:
        try:
            if entry.is_file(follow_symlinks=False) and entry.stat().st_size <= SLOT_FILE_LIMIT:
                found.add(Path(entry.path))
        except OSError:
            continue
    return found


def _made_by_the_move(journal: Journal, made: set[Path]) -> None:
    """Record each file in ``made`` as one the move created: a roll-back removes it."""
    root = journal.root
    for path in sorted(made):
        place = list(path.relative_to(root).parts)
        if any(aside.place == place for aside in journal.aside):
            continue
        journal.aside.append(Aside(place=place, copy_at=[], created=True))
    if made:
        _save_move_journal(journal)


def _copy_aside(journal: Journal, path: Path, *, tree: bool = False) -> None:
    """Copy ``path`` aside before it is rewritten, once: a roll-back puts it back."""
    root = journal.root
    place = list(path.relative_to(root).parts)
    if any(aside.place == place for aside in journal.aside):
        return
    copy_at = [*FOLDER, "files", *place]
    copy = root.joinpath(*copy_at)
    copy.parent.mkdir(parents=True, exist_ok=True)
    if tree:
        if copy.exists():
            shutil.rmtree(copy)
        shutil.copytree(path, copy, symlinks=True)
    else:
        shutil.copy2(path, copy)
    journal.aside.append(Aside(place=place, copy_at=copy_at, tree=tree))
    _save_move_journal(journal)


def _move_file_paths(journal: Journal, path: Path, mover: _Mover) -> None:
    """``path``'s paths under the old home moved, the file copied aside first; a JSON file
    walked, any other as text."""
    try:
        body = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return
    moved = mover.stored(body) if path.suffix == ".json" else mover.text(body)
    if moved == body:
        return
    _copy_aside(journal, path)
    write_replacing(
        path, moved if moved.endswith("\n") or not body.endswith("\n") else moved + "\n"
    )


@_move_step("check")
def _check_the_move(journal: Journal) -> None:
    """The fleet rows whose replay the fleet's own check allows are the same rows after the move
    as before it, every one, and every account signed in before is signed in now: else the move
    rolls back whole. The same, not merely kept: a row the check refused before and allows
    after was let through by the move, which loosens the seal check (the manager's condition 4
    on #31: never loosen it)."""
    before, after = set(journal.accepted), set(_replayable_rows())
    if before != after:
        lost, gained = sorted(before - after), sorted(after - before)
        said = []
        if lost:
            said.append(f"{', '.join(lost)} could no longer be restarted from its launch record")
        if gained:
            said.append(f"{', '.join(gained)}, refused before, would be restarted after")
        raise MigrationFailed(
            f"after the rewrite, the fleet's seal check changed its answer: {'; '.join(said)}",
            rolled_back=False,
        )
    accounts_core.forget_keychain_reads()
    signed_out = sorted(set(journal.signed_in) - set(_signed_in_slots()))
    if signed_out:
        raise MigrationFailed(
            f"after the move, {', '.join(signed_out)} read as signed out", rolled_back=False
        )


def _replayable_rows() -> list[str]:
    """The fleet rows of every project whose replay the fleet allows from their launch records
    now (``services.fleet._replay_refusal``, the check every restart, switch and hand-over
    passes), the home their agent ran under found where the record says."""
    from aisquare.core.store import store_session
    from aisquare.services import fleet as fleet_service

    if not paths.db_path().is_file():
        return []
    accepted: list[str] = []
    with store_session() as store:
        for project in store.list_projects(all=True, include_forgotten=True):
            for row in store.fleet_agents(project.id):
                record = launch_seal.read(row.id)
                if isinstance(record, str) or fleet_service._replay_refusal(project, record):
                    continue
                home = (record.session.home if record.session else None) or record.account_home
                if home and not Path(home).is_dir():
                    continue
                accepted.append(row.id)
    return sorted(accepted)


def _signed_in_slots() -> list[str]:
    return sorted(
        f"{account.agent}:{account.slot}"
        for account in accounts_core.all_managed_accounts()
        if accounts_core.signed_in(account, fresh=True)
    )


@_move_step("hooks")
def _write_hooks_again(journal: Journal) -> None:
    """Each managed account's hooks written again for its new place, where it holds rlx's:
    ``agents refresh-hooks``, which also records Codex's trust of what it writes; else the
    paths under the old home in its settings moved (the manager's condition 5 on #31)."""
    from aisquare.core import agents as agent_core
    from aisquare.services import agents as agents_service

    mover = _mover_of(journal)
    for account in accounts_core.all_managed_accounts():
        spec = agent_core.spec(account.agent, account.config_dir)
        settings = spec.settings_path if spec is not None else None
        if settings is None or not settings.is_file():
            continue
        # What a refresh may write, all of it set aside first: the settings, and beside them
        # Codex's trust of the hooks (its config.toml's [hooks.state], its trust record) and
        # agents.json's record of what was connected. Before, only the settings were, and a
        # roll-back left the trust of the new hooks over the old (the tester's blocker 1).
        before = _slot_files(account.config_dir)
        for path in sorted(before):
            _copy_aside(journal, path)
        registry = paths.agents_registry_path()
        if registry.is_file():
            _copy_aside(journal, registry)
        try:
            if agent_core.hook_commands(account.agent, account.config_dir):
                try:
                    agents_service.refresh_hooks(account.agent, account.config_dir)
                    continue
                except (KeyError, ValueError, OSError) as exc:
                    journal.notes.append(
                        f"{account.agent} account {account.slot}'s hooks were not written again "
                        f"({_why_stopped(exc)}): their paths were moved instead"
                    )
            _move_file_paths(journal, settings, mover)
        finally:
            _made_by_the_move(journal, _slot_files(account.config_dir) - before)


@_move_step("link")
def _link_old_home(journal: Journal) -> None:
    """``~/.aisquare`` left as a link to ``~/.rlx`` for one release (a junction on Windows,
    which makes a symbolic link only with Developer Mode on)."""
    if journal.named:
        return
    old, new = Path(journal.old_root), Path(journal.new_root)
    if os.path.lexists(old) and _a_link(old):
        journal.linked = True
        return
    if os.path.lexists(old):
        # Made again between the root's rename and this step (an asq-statusline under the
        # variable, say): kept aside, never deleted, and the link made (the tester's N2).
        aside = old.with_name(f"{old.name}-made-during-the-move-{datetime.now(UTC):%Y%m%dT%H%M%S}")
        _rename_once(old, aside)
        journal.notes.append(
            f"{paths.shown(old)} was made again during the move: what it held is kept at "
            f"{paths.shown(aside)}"
        )
    try:
        os.symlink(new, old, target_is_directory=True)
    except OSError:
        if sys.platform != "win32" or not _make_junction(new, old):
            journal.notes.append(
                f"{paths.shown(old)} could not be left as a link to {paths.shown(new)}: "
                "a stale reference to it no longer finds the home"
            )
            return
    journal.linked = True


def _a_link(path: Path) -> bool:
    """Whether ``path`` is a symbolic link or a Windows junction, by its own ``lstat``
    (:func:`paths.is_link_or_junction`): what :func:`_link_old_home` leaves at ``~/.aisquare``,
    a junction where Windows makes no symbolic link (no Developer Mode). A junction is told by
    its reparse tag, which Python 3.11's ``lstat`` has too, where ``os.path.isjunction`` is
    3.12's (JF1). ``False`` where it cannot be looked at, as ``os.path.islink`` says."""
    try:
        return paths.is_link_or_junction(os.lstat(path))
    except (OSError, ValueError):
        return False


def _make_junction(target: Path, link: Path) -> bool:
    try:
        import _winapi  # type: ignore[import-not-found,unused-ignore]

        create: Callable[[str, str], None] = getattr(_winapi, "CreateJunction")  # noqa: B009
        create(str(target), str(link))
    except (ImportError, AttributeError, OSError):
        return False
    return True


@_move_step("forget")
def _forget_old_logins(journal: Journal) -> None:
    """The old Keychain items deleted, now that every copy read back and the move checked out:
    forward-only from here."""
    journal.forgetting = True
    _save_move_journal(journal)
    for item in journal.items:
        if item.state != "copied":
            continue
        why = accounts_core.delete_keychain_item(item.old, item.account)
        if why is not None:
            journal.notes.append(
                f"the old Keychain item {item.old!r} was not deleted ({why}): delete it in "
                "Keychain Access"
            )
        item.state = "forgotten"
        _save_move_journal(journal)
    accounts_core.forget_keychain_reads()


# --- rolling back ------------------------------------------------------------------------------


def roll_back_move(journal: Journal | None = None) -> bool:
    """Put the home back as it was before an unfinished move, every step undone in reverse:
    whether there was one to undo. Refused (:class:`MigrationFailed`) once the old Keychain
    items began to go (:data:`FORWARD_ONLY`). Each undo is found done on a re-run, so a crash
    here is finished by the next run."""
    with _as_the_default_home():
        if journal is not None:
            return _roll_back_or_refuse(journal)
        found = planned_move()
        if found is None or found.journal is None:
            return False
        try:
            running = running_on_home()
        except Exception as exc:
            raise MigrationRefused(
                f"whether anything runs on the home could not be told ({_why_stopped(exc)})"
            ) from exc
        if running:
            raise MigrationRefused(f"{len(running)} thing(s) run on this home", running)
        with _one_at_a_time(str(found.old_root), named=found.named):
            return _roll_back_or_refuse(found.journal)


def _roll_back_or_refuse(journal: Journal) -> bool:
    """:func:`_roll_back_move`, a file it could not write said, with the way out, never a
    traceback (the tester's round-6 repros, #3173): each undo is written down as it is done,
    so the next roll-back goes on from where this one stopped."""
    try:
        return _roll_back_move(journal)
    except OSError as exc:
        raise MigrationRefused(_stopped_writing(exc, journal, "roll it back again")) from exc


def _stopped_writing(exc: OSError, journal: Journal, again: str) -> str:
    """Why a run stopped at a file it could not write, and the way out: the file named."""
    where = Path(exc.filename) if exc.filename else _move_journal_path(journal.root)
    why = exc.strerror or type(exc).__name__  # the file is named already
    return (
        f"{paths.shown(where)} could not be written ({why}): free space on its "
        f"disk, or make its folder writable, then {again}: it goes on from where it stopped"
    )


def _forget_a_journal_never_begun(journal: Journal) -> None:
    """A fresh move whose journal (or its copy) could not be written: whichever was written
    taken away again, so the home reads as never moved, as the refusal says. Best effort:
    what stays is said by the next command (an unfinished journal)."""
    path = _move_journal_path(journal.root)
    for target in (path, path.with_name(JOURNAL_COPY)):
        with contextlib.suppress(OSError):
            if stat.S_ISREG(os.lstat(target).st_mode):
                target.unlink()
    for folder in (path.parent, path.parent.parent):  # backups/home-migration, backups/
        with contextlib.suppress(OSError):
            folder.rmdir()


def _roll_back_move(journal: Journal | None = None) -> bool:
    """:func:`roll_back_move`, the home's variables as the move reads them."""
    if journal is None:
        found = planned_move()
        journal = found.journal if found is not None else None
        if journal is None:
            return False
    if journal.forgetting:
        raise MigrationFailed(
            "the move deleted the old Keychain items already: it can only be finished",
            rolled_back=False,
        )
    if not journal.rolling_back:
        journal.rolling_back = True
        # Which rename a crash may have stopped between making it and writing it down: read
        # once, as the forward run left the journal, never again from a half-reversed one.
        journal.in_flight = next(
            (at for at, r in enumerate(journal.renames) if not r.done and not r.skipped), None
        )
        _save_move_journal(journal)
    for phase in UNDO_PHASES:
        if phase in journal.undone:
            continue
        _UNDO[phase](journal)
        if phase == "folder":
            return True  # the journal went with the folder: the home is as it was
        journal.undone.append(phase)
        _save_move_journal(journal)
    return True


def _undo_link(journal: Journal) -> None:
    """The link ``~/.aisquare`` → ``~/.rlx`` removed, when the move made it: one the journal
    says it made, or, after a crash between making it and writing that down, the link or
    junction (:func:`_a_link`) at ``~/.aisquare`` once the root was renamed. ``os.unlink``
    removes a junction as it does a link (JF1)."""
    old_root = Path(journal.old_root)
    if journal.linked or (not journal.named and journal.flipped and _a_link(old_root)):
        with contextlib.suppress(FileNotFoundError):
            old_root.unlink()
        journal.linked = False


def _undo_aside(journal: Journal) -> None:
    """Each file the move rewrote put back from its copy, and each it made removed, at the
    places they had when it did (the new layout's: the renames are reversed after), each one
    written down as it is done."""
    root = journal.root
    for aside in reversed(journal.aside):
        if aside.restored:
            continue
        place = root.joinpath(*aside.place)
        if aside.created:
            with contextlib.suppress(FileNotFoundError):
                place.unlink()
        else:
            copy = root.joinpath(*aside.copy_at)
            if os.path.lexists(copy):
                if aside.tree:
                    shutil.rmtree(place, ignore_errors=True)
                    shutil.copytree(copy, place, symlinks=True)
                else:
                    shutil.copy2(copy, place)
        aside.restored = True
        _save_move_journal(journal)


def _undo_store(journal: Journal) -> None:
    _restore_the_store(journal)


def _undo_root(journal: Journal) -> None:
    """The default home's root renamed back to ``~/.aisquare``; the journal goes with it."""
    old_root, new_root = Path(journal.old_root), Path(journal.new_root)
    if journal.flipped:
        if os.path.lexists(new_root) and not os.path.lexists(old_root):
            _rename_once(new_root, old_root)
        journal.flipped = False


def _undo_renames(journal: Journal) -> None:
    """Each rename made, and the one in flight, reversed where its target is and its source is
    not, each written down as it is."""
    old_root = Path(journal.old_root)
    for at in range(len(journal.renames) - 1, -1, -1):
        rename = journal.renames[at]
        if rename.undone or not (rename.done or at == journal.in_flight):
            continue
        source, target = old_root.joinpath(*rename.source), old_root.joinpath(*rename.target)
        if os.path.lexists(target) and not os.path.lexists(source):
            _rename_once(target, source)
        rename.undone = True
        _save_move_journal(journal)


def _undo_made(journal: Journal) -> None:
    """The folders the renames made for their targets, removed while they are empty."""
    old_root = Path(journal.old_root)
    for parts in reversed(journal.made):
        with contextlib.suppress(OSError):
            old_root.joinpath(*parts).rmdir()


def _undo_keychain(journal: Journal) -> None:
    """Each Keychain copy deleted, and each pin taken away (its marker back at its old place)."""
    for item in journal.items:
        if item.state in ("copying", "copied") and not item.existed:
            why = accounts_core.delete_keychain_item(item.new, item.account)
            if why is not None:
                raise MigrationFailed(
                    f"the copy {item.new!r} was not deleted ({why})", rolled_back=False
                )
        elif item.state == "pinned":
            accounts_core.pin_keychain_dir(_the_slot(item), None)
        item.state = "planned"
        _save_move_journal(journal)
    accounts_core.forget_keychain_reads()


def _undo_folder(journal: Journal) -> None:
    """The move's own folder removed, its journal last: until then a crash finishes this."""
    folder = _move_folder(Path(journal.old_root))
    record = _move_journal_path(Path(journal.old_root))
    for entry in list(folder.iterdir()) if folder.is_dir() else []:
        if entry == record or ASIDE_MARK in entry.name:  # set aside, never deleted
            continue
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry, ignore_errors=True)
        else:
            with contextlib.suppress(FileNotFoundError):
                entry.unlink()
    with contextlib.suppress(FileNotFoundError):
        record.unlink()
    with contextlib.suppress(OSError):
        folder.rmdir()
    with contextlib.suppress(OSError):
        folder.parent.rmdir()  # backups/, when the move made it


_UNDO: dict[str, Callable[[Journal], None]] = {
    "link": _undo_link,
    "aside": _undo_aside,
    "store": _undo_store,
    "root": _undo_root,
    "renames": _undo_renames,
    "made": _undo_made,
    "keychain": _undo_keychain,
    "folder": _undo_folder,
}


def _restore_the_store(journal: Journal) -> None:
    """The store, wherever the move left it, given back what its backup holds."""
    copy = _move_folder(journal.root) / paths.OLD_STORE
    if not copy.is_file():
        return
    root = journal.root
    places: list[tuple[str, ...]] = [(paths.OLD_STORE,)]
    places += [tuple(r.target) for r in journal.renames if r.source == [paths.OLD_STORE]]
    for parts in places:
        store = root.joinpath(*parts)
        if store.is_file():
            with (
                contextlib.closing(sqlite3.connect(str(copy))) as source,
                contextlib.closing(sqlite3.connect(str(store), timeout=5.0)) as target,
            ):
                source.backup(target)
            return


def cache_size() -> int:
    """How many bytes this home's cache holds (``paths.cache_dir``): regenerable, so the move
    offers to drop it (the owner's brief, must-handle 5). Links are not followed."""
    total = 0
    for directory, _dirs, files in os.walk(paths.cache_dir()):
        for name in files:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(directory, name)).st_size
    return total


def shown_size(size: int) -> str:
    """``size`` bytes as a person reads it: ``5.6 GB``, ``340 MB``, ``12 KB``."""
    value = float(size)
    for unit in ("bytes", "KB", "MB", "GB"):
        if value < 1000 or unit == "GB":
            return f"{value:.0f} {unit}" if unit in ("bytes", "KB") else f"{value:.1f} {unit}"
        value /= 1000
    return f"{value:.1f} TB"


def drop_cache() -> None:
    """:func:`_drop_the_cache`, for the commands: ``rlx move-home --drop-cache`` and the offer
    after a move (``rlx upgrade``). It holds the home's move lock, as a move does, so neither a
    move nor another drop runs beside it (the reviewer's n4, round 4); a move's own drop is
    made under the lock the move holds."""
    key, named = _move_lock_key()
    with _one_at_a_time(key, named=named):
        _drop_the_cache()


def mover_log_path(pid: int) -> Path:
    """Where ``rlx upgrade`` has the detached mover (``services.lifecycle``) write what it
    does, ``pid`` the upgrade's own: beside the move lock (:func:`move_lock_path`), outside
    the tree the move renames and the same path for both processes, never the temp folder,
    which can be another for each (#57). Removed once read."""
    key, named = _move_lock_key()
    lock = move_lock_path(key, named=named)
    return lock.with_name(f"{lock.stem}-{pid}.log")


def _move_lock_key() -> tuple[str, bool]:
    """What a move of this process's home holds its lock by (:func:`_one_at_a_time`), and
    whether a variable names it: the home's root before any move, ``~/.aisquare`` for the
    default home and the folder a variable names for any other, as :func:`planned_move` plans
    it."""
    named = paths.named_home()
    if named is not None and not _names_the_default_home():
        return str(named), True
    return str(Path.home() / paths.OLD_HOME_NAME), False


def _drop_the_cache() -> None:
    """This home's cache removed, only while nothing runs on the home: it holds each managed
    slot's ``CLAUDE_CODE_TMPDIR`` (a live session's scratch, a background task's output, the
    worktrees agents keep there), so it is dropped as the move is made, the rlx service stopped
    first and started again after (the tester's blocker 2, round 4). Raises
    :class:`MigrationRefused`, naming what runs, and drops nothing then."""
    stopped = _stop_the_service()
    try:
        try:
            running = running_on_home()
        except Exception as exc:
            raise MigrationRefused(
                f"whether anything runs on the home could not be told ({_why_stopped(exc)})"
            ) from exc
        if running:
            raise MigrationRefused(
                f"the cache holds the scratch of what runs ({len(running)} thing(s))", running
            )
        _remove_the_cache(paths.cache_dir())
    finally:
        if stopped:
            _start_the_service_again()


def _remove_the_cache(cache: Path) -> None:
    """``cache`` renamed aside, then removed: an agent that starts once the home was found quiet
    makes a cache of its own, which the removal never reaches, so what goes unseen is one
    rename, not the walk of the whole cache. Where the rename is refused (Windows, a file open
    in it) it is removed where it is. One a crash left aside goes too."""
    for left in cache.parent.glob(f"{cache.name}.dropping-*"):
        shutil.rmtree(left, ignore_errors=True)
    aside = cache.with_name(f"{cache.name}.dropping-{os.getpid()}")
    try:
        os.rename(cache, aside)
    except FileNotFoundError:
        return
    except OSError:
        aside = cache
    shutil.rmtree(aside, ignore_errors=True)


def said_of_move(moved: Moved) -> list[str]:
    """What a move did, line by line, for a person (``rlx upgrade``, ``rlx move-home``)."""
    if moved.finished_earlier:
        return [
            f"the home had moved already ({paths.shown(moved.new_root)}), and what its move "
            "paused is back",
            *moved.notes,
            *moved.resumed,
        ]
    lines = [f"the home moved: {paths.shown(moved.old_root)} → {paths.shown(moved.new_root)}"]
    if moved.named:
        lines = [f"the home was laid out anew, in place: {paths.shown(moved.new_root)}"]
    if moved.copied:
        lines.append(f"Keychain logins copied to their new place: {', '.join(moved.copied)}")
    if moved.pinned:
        lines.append(
            "Keychain logins too long to copy without a command line, kept under their old "
            f"names (CLAUDE_SECURESTORAGE_CONFIG_DIR pinned for them): {', '.join(moved.pinned)}"
        )
    if moved.linked:
        lines.append(
            f"{paths.shown(moved.old_root)} is a link to {paths.shown(moved.new_root)} until "
            "the next release"
        )
    lines.append(
        f"the store as it was before is kept at {paths.shown(moved.backup)} until the next release"
    )
    if moved.left:
        lines.append(
            "left as written, naming the old home (notes and prose): " + ", ".join(moved.left)
        )
    if moved.cache_dropped:
        lines.append("the cache was dropped: rlx makes it again as it needs it")
    lines += moved.notes
    lines += moved.resumed
    lines.append(DOWNGRADE_GAP)
    return lines
