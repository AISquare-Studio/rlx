"""``rlx tidy``: free the disk rlx's ended agents and sessions left, by rules that know no language.

The owner's disk tidy (#58, brief ``disk-tidy.md``): 82 GB of one Mac was rlx leftovers, ended
reviewers' scratch checkouts with their build output, trees reap kept for an untracked
``target/``, and lock files. Every rule is here, and each decides from what rlx already knows or
a standard says, never from a directory's name:

- **liveness**, which rlx owns: fleet rows (live, paused, ended), the processes running, board
  sessions and their transcripts;
- **git's own truth**: a checkout goes only when every commit in it is reachable from a ref,
  and changed or untracked work is never thrown away (reap's ``_why_kept``);
- **the Cache Directory Tagging spec** (``core.cachedir``): a tagged directory is regenerable.

The rules (:data:`RULES`):

**rlx tidy never deletes a standalone git repository** (manager #3585, for 0.10.2): every round
of review found a new way whole-checkout deletion could lose commits. A clone (a ``.git``
folder), a bare repository and a bundle are kept, whatever they hold. The owner's middle rule
(hub #4443): a LINKED worktree in an ended session (a ``.git`` FILE its main repository lists)
is git's to remove, as reap removes an ended agent's: ``git worktree remove`` in its main
repository, under reap's own rule (``fleet._why_kept``), and never by tidy's own delete.

1. **Ended agents' worktrees**: reap's worktree half, the trees ``fleet.ended_trees`` chooses,
   each judged by ``fleet._why_kept`` and removed by ``fleet._reap_tree`` under reap's branch
   lock. A tree's untracked ``CACHEDIR.TAG`` output keeps it no longer; it is deleted first,
   kept tree or not. A tree that holds any repository but its own is kept and named.
2. **Ended sessions' temp trees**, under the ``CLAUDE_CODE_TMPDIR`` rlx gives each managed
   Claude slot (``claude-<uid>/<project>/<session id>/``; slot 1 and Codex have none of rlx's).
   A session is ENDED on CURRENT positive evidence alone: its board row's ``ended_at``, set and
   not cleared by a resume; every row naming it ended (``fleet-held:`` ids included) and none
   made after; no live or paused row working in its directory, or carrying on the agent that
   ran it (:func:`_carried_on`); no running process naming it;
   and nothing of it moved for :data:`ENDED_IDLE`. Then its caches go: ``CACHEDIR.TAG``
   folders strictly inside it, holding no repository at any depth, in no tag-at-a-root, and
   tracking nothing in a checkout around them. Each LINKED worktree in it (hub #4443,
   :func:`_linked_worktree`) that reap's rule finds nothing only in (``fleet._why_kept``: no
   tracked change, no untracked file but ``CACHEDIR.TAG`` output, its HEAD on the main
   repository's default branch or a remote one; no tracked edit ``status`` is told not to see;
   no ref of its own alone reaching a commit) goes whole, ignored files and all, through ``git
   worktree remove`` in its main repository, which removes its entry there and no other's
   (:func:`_free_linked`); one git refuses stays, with git's words. Every other repository in
   it is KEPT and listed with its size, with why: a standalone one always
   (:data:`NEVER_A_REPOSITORY`), a worktree for reap's reason or its main's (:data:`MAIN_GONE`,
   :data:`NOT_A_WORKTREE`, :data:`WORKTREE_LOCKED`).
   The whole directory goes only once it ended :data:`EVIDENCE_TTL` ago, nothing in it moved
   since (:func:`_unsettled`) and it holds no repository at all; one over for so long that stays
   is named with why. A copy of a source tree whose ``.git`` is an EMPTY file is no repository
   here, and goes with the directory (:class:`_Copies`). The directory is renamed before it is
   deleted, so a delete cut off is finished by the next plan (:data:`GOING`). The per-agent
   ``TMPDIR`` is rule 5's.
   Claude Code now names a session's scratch folder by a number instead
   (``claude-<uid>/s/<number>/``, DK1). It is judged by the same rules under the one session
   the number follows from (:func:`_numbers`), and by three that keep more: nothing of it goes
   before that session and its agent have been over for :data:`RESUMABLE`; a process that names
   the folder keeps it. A number that follows from no session, or from two, is never judged.
   The first periodic pass that would free any of either kind frees none, and lists them
   (:func:`_list_a_day_ahead`): the largest of both had stayed until then, and said nothing.
   Whether the session is over is asked once more right before each delete, after the walks that
   come first, and with the projects there are then (:func:`_guarded`): in a folder of a million
   files they take minutes, in which an agent can come back.
3. **Idle live coders' build output**: a live coder whose board session has waited
   ``[tidy] idle_build_hours`` with no task in doing loses the tagged directories in its
   worktree, never one that is a PEP 405 environment (``core.cachedir.is_environment``: the one
   standard-marker exception, since a live agent runs its commands from it).
4. **Stale home-migration locks** in the system's temp directories (on macOS its per-user
   one and ``/tmp``), found whatever this process's ``TMPDIR`` is (each agent has its own):
   ``rlx-home-migration-<16 hex>.lock``,
   this user's, untouched for :data:`LOCK_AGE`, and free (taken at once, then unlinked while
   held).
5. **Ended agents' own temp directories** (#57, ruling #3494): ``<home>/tmp/<key>/``, each
   agent's ``TMPDIR``, when ``agent_tmp.ended_dirs`` finds its agent ended (that module's own
   liveness: the process it was made for gone, and a fleet agent's newest row ended, not
   paused, past ``agent_tmp.GRACE``). One that holds a repository is kept, each repository
   named with its size; any other goes whole, its owner record beside it. The end paths (reap,
   the watcher, every listing: ``agent_tmp.sweep_ended``) remove them too, and keep the same
   ones by the same test (``cachedir.holds_repository``); tidy frees what they have not reached
   yet, and names what both keep.
6. **Ended pytest runs** (A7, OA6 PR 3; the owner's yes of 2026-12-05), only in a periodic
   pass that begins over its limit (:func:`periodic_pass`), freed largest first with the rest
   of what it frees: a ``pytest-<N>`` folder directly in ``pytest-of-<this user>`` in a system
   temp directory (:func:`_pytest_roots`), never one of the newest :data:`PYTEST_KEEPS` there
   (pytest's own keep), and only one that has ended (:func:`_run_ended`): its lock gone or
   naming a process that runs no more, and nothing at its top two levels moved for
   :data:`RUN_QUIET`. It goes whole, as pytest's own cleanup frees a run, the repositories its
   tests made included: a run's folder is pytest's throwaway, which pytest itself deletes once
   newer runs follow. ``rlx tidy`` by hand never frees one, nor does a pass under the limit.
   They count toward the limit, but the project's manager is asked about agents' work only
   where rlx's own folders alone are over it (:func:`_after`). Where tidy deletes nothing
   (native Windows, :data:`DELETES`) they are neither counted nor freed (:func:`_roots`).
7. **Persona copies left behind** (SL-1): a staging folder a persona copy makes beside the
   persona it becomes (``services.personas._publish``), ``.<name>.new-<12 hex>``
   (:data:`STAGING_NAME`), directly in the personas folder, its drafts or their retries
   (:func:`_staging_folders`), this user's, and with nothing in it or of it moved for
   :data:`STAGING_AGE`: a copy is capped, and takes seconds. It goes whole, but one that holds
   a repository, or a part tidy cannot see into, is kept and named (:data:`STAGING_KEPT`): a
   failed import of a folder that held rlx's home left one of 91 GB, nested five levels deep,
   with the home's clones copied in it.

8. **Ended sessions' message folders**: the folder a session of an agent with a message door
   takes its messages from (``MessageDoor.root``), by the agent's own session id, once no live or
   paused row's launch record names that session, no running process does, and nothing in it
   moved for :data:`ENDED_IDLE`. A start that resumes the session makes it anew. With a live
   row's record, or the processes, that cannot be read, none goes.

**Never touched:** anything outside rlx-owned roots (each project's ``.aisquare-worktrees``,
the accounts' temp root, the agents' temp root, the session ids' names in the message folders'
root, and those lock names in the system temp directories, and the ``pytest-<N>`` names in this
user's ``pytest-of-<user>`` there); a project's own checkout, and what lies in one (rlx's home
is one where the captain or a Bossman has run: it keeps all but those roots); ``~/.claude``; a
paused agent's anything; nothing else in the system temp directories (another user's runs,
anything not named as a run, agents' scratch folders there). Every delete goes through
:func:`_remove`, which refuses a path outside the roots
:func:`plan` computed, the roots themselves, and any symlink, whose target is never followed;
but a worktree, which git alone removes (rule 1 through reap, rule 2 through
:func:`_free_linked`), once those roots allow its path and it is no link.

:func:`plan` decides and reads only; :func:`apply` carries out exactly the plan's items, each
re-checked just before (still there, still in its root, its session or agent still ended),
one that no longer holds skipped and said so, never swapped for another.
"""

from __future__ import annotations

import contextlib
import functools
import getpass
import json
import os
import re
import shutil
import stat
import sys
import time
import uuid
from collections.abc import Callable, Iterable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from aisquare.core import (
    atomic,
    cachedir,
    claude_accounts,
    launch_seal,
    locking,
    paths,
    process_table,
    procs,
)
from aisquare.core.agent_adapters import registered
from aisquare.core.config import TidySettings, load_config
from aisquare.core.store import FLEET_HELD, ContextStore, store_session
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import agent_tmp, managers
from aisquare.services import fleet as fleet_service

ENDED_WORKTREE = "ended worktree"
ENDED_WORKTREE_CACHE = "ended worktree cache"
SESSION_CHECKOUT = "session checkout"
SESSION_CACHE = "session cache"
SESSION_DIR = "session dir"
IDLE_BUILD_CACHE = "idle build cache"
MIGRATION_LOCK = "migration lock"
PERSONA_STAGING = "persona staging"
MESSAGE_FOLDER = "message folder"
AGENT_TMPDIR = "agent tmpdir"
PYTEST_RUN = "pytest run"
RULES = (
    ENDED_WORKTREE,
    ENDED_WORKTREE_CACHE,
    SESSION_CHECKOUT,
    SESSION_CACHE,
    SESSION_DIR,
    IDLE_BUILD_CACHE,
    MIGRATION_LOCK,
    PERSONA_STAGING,
    MESSAGE_FOLDER,
    AGENT_TMPDIR,
    PYTEST_RUN,
)
"""Every rule, in the order a plan lists them."""

EXPLICIT_ENDS = ("stopped", "died")
"""How a fleet row ends on rlx's own word (``FleetAgent.ended_by``): the only ends tidy takes for
a session's end (review of #58, M2)."""
ENDED_IDLE = timedelta(hours=2)
"""How long nothing of a session may have moved before it is ended. An agent's own temp
directory is ended by ``agent_tmp.ended_dirs`` (rule 5), which owns its liveness."""
RESUMABLE = timedelta(hours=24)
"""How long a session is over before anything of its NUMBERED scratch folder goes (DK1): as long
as its agent stays listed with *Restart*, which takes its session up again
(``fleet.RECENTLY_ENDED``). A review's follow-up works on in the first one's folder, too."""
LOOK_AGAIN = timedelta(hours=24)
"""How long a periodic pass leaves a numbered folder it found nothing to free in: they hold
millions of files, and an hourly walk of them all is the watcher's day (WT1, DK1)."""
ANNOUNCED = timedelta(hours=24)
"""How long after it listed them a periodic pass begins to free sessions' scratch folders (DK1)."""
EVIDENCE_TTL = timedelta(days=7)
"""How long an ended session's small files (logs, notes) are kept before its directory goes."""
LOCK_AGE = timedelta(hours=24)
"""How old a home-migration lock must be before it is taken for left behind."""
LOCK_NAME = re.compile(r"rlx-home-migration-[0-9a-f]{16}\.lock")
STAGING_NAME = re.compile(r"\..+\.new-[0-9a-f]{12}")
"""A persona copy's staging folder, as ``services.personas._staging_dir`` names it beside the
persona it becomes (rule 7): ``.<name>.new-`` and twelve hex digits."""
STAGING_AGE = timedelta(hours=1)
"""How long nothing in a persona's staging folder, or of it, may have moved before rule 7 takes
it for left behind. A copy is capped (``personas.COPY_MAX_FILES``, ``COPY_MAX_BYTES``) and is
renamed into place, or removed, within seconds."""
STAGING_KEPT = (
    "a persona copy left behind that holds a git repository, or a part tidy cannot see into: "
    "rlx won't delete a repository, so remove it by hand if you don't need it"
)
"""Why rule 7 keeps a staging folder (manager #3585: tidy never deletes a repository): a copy
of a folder that held clones holds copies of them."""
GOING = ".rlx-going-"
"""What tidy puts before the name of a session's whole folder as it deletes it
(:func:`_remove`): a name nothing else makes, so what bears it was judged, and only goes."""
WORKTREES_DIR = ".aisquare-worktrees"
"""The folder under each project's root where the fleet makes its agents' trees."""
_DARWIN_USER_TEMP_DIR = 65537
"""``_CS_DARWIN_USER_TEMP_DIR``, which ``os.confstr`` takes by number on macOS."""
PYTEST_ROOT_PREFIX = "pytest-of-"
"""The folder pytest makes its runs in, in the system temp directory, before the user's name
(``_pytest/tmpdir.py``: ``pytest-of-<getpass.getuser()>``)."""
PYTEST_RUN_NAME = re.compile(r"pytest-([0-9]+)")
"""A run's own folder in it, numbered by pytest (``_pytest/pathlib.py``, ``make_numbered_dir``):
the one name rule 6 admits there, as rule 4 admits its lock's."""
PYTEST_KEEPS = 3
"""How many of the newest runs pytest keeps by its own rule (``tmp_path_retention_count``'s
default, read by ``cleanup_candidates``): never freed, whatever their state."""
PYTEST_LOCK = ".lock"
"""The file a run holds while it runs, naming its pid (``create_cleanup_lock``); pytest removes
it as the run's session ends."""
RUN_QUIET = timedelta(minutes=10)
"""How long nothing at a run's top two levels may have moved before rule 6 takes it for ended:
``agent_tmp.GRACE``'s ten minutes."""
RUNS_SAID = (
    "pytest's runs in the system temp count with rlx's folders. While those are over their "
    "limit, rlx's own pass frees the ended runs, never a live one nor the newest three; tidy by "
    "hand frees none"
)
"""Rule 6 in ``rlx tidy``'s words (manager #8668), where this user has a ``pytest-of-<user>``
and tidy deletes: why a dry run lists no run, and when one goes (R13: no key, no command)."""


def _now() -> datetime:
    return datetime.now(UTC)


def _settings() -> TidySettings:
    """``[tidy]``; with a config that cannot be read, the coder rule and the periodic job OFF
    (review of #58): a rule that deletes fails closed."""
    try:
        return load_config().tidy
    except Exception:
        return TidySettings(idle_build_hours=0, every_minutes=0)


ROOT_TAG = (
    "a CACHEDIR.TAG at the root of what tidy judges authorises nothing (CARGO_TARGET_DIR or "
    "UV_CACHE_DIR there, pytest -o cache_dir=.): ignored, git alone judges it"
)
"""What a plan says of the tags it ignores (review of #58, C2): :attr:`Plan.ignored`."""
NEVER_A_REPOSITORY = "rlx won't delete a repository: remove it by hand if you don't need it"
"""Why a STANDALONE repository is kept wherever tidy finds one (manager #3585, as ruled again
in hub #4443): a clone's ``.git`` folder (or a ``.git`` link), a bare repository, a bundle, and
a session folder that is a checkout itself. An agent's own temp (rule 5) keeps every
repository so. A session's linked worktrees are reap's rule's to judge
(:func:`_linked_worktree`)."""
A_PROJECTS = "it holds, or lies in, a project's own folder, and tidy deletes nothing of one: kept"
"""Why a path that a rule would free stays (:meth:`Plan.add`)."""
MADE_ANEW = "its session was resumed meanwhile, and has made it anew"
"""Said of a folder that went, where there is one of its name again."""
A_REPOSITORY_NOW = "skipped: a repository is there now"
AGENT_BACK = "skipped: the agent is no longer ended"
"""Why a delete's last look kept what the plan would have freed."""
PLAIN_COPY = (
    "a plain copy, as its .git is an empty file and names no repository: it goes with its "
    "session's folder, not by itself"
)
"""What is said of a copy of a source tree in a session's folder that does not go now: a review
makes such copies, with all they need to run, and they were the largest part of a scratch folder
(:class:`_Copies`)."""
EMPTIED = (
    "its .git is empty, but a project still lists it as its worktree: `git worktree repair` "
    "there brings it back, so it is kept"
)
"""Why a tree with an empty ``.git`` is kept all the same: a crash or a full disk can empty a real
worktree's, and the work in it is then nowhere else."""
MAIN_GONE = (
    "a worktree whose main repository is gone: git cannot remove it, so it is kept "
    "(remove it by hand if you don't need it)"
)
"""Why a session's worktree whose ``.git`` names a main repository that is no longer there is
kept: only ``git worktree remove`` in its main removes a worktree, never tidy's own delete."""
NOT_A_WORKTREE = "its .git names no worktree a main repository lists: kept"
"""Why a session's checkout whose ``.git`` file is not a worktree its main repository lists is
kept: a gitdir outside a main's ``.git/worktrees`` (a submodule's, a hand-made one), one its
main has forgotten, or a main git does not answer for."""
WORKTREE_LOCKED = "its main repository has it locked, and git removes no locked worktree: kept"
"""Why a session's worktree its main repository has locked is kept: git refuses to remove it."""
UNSEEN_THROUGH = (
    "part of it cannot be read, or is another disk: kept, as a repository could be there"
)
"""Why a folder tidy cannot see all the way into is kept, with no repository found in it: part
of it could not be read (#3804) or is another filesystem (M3). One reason for every rule that
says it (manager #4001): an ended agent's temp directory (#57), a session's tagged cache
(tester #3875 (d))."""
DELETES = sys.platform != "win32"
"""Whether tidy deletes here. Not on native Windows (manager #3647): it reports and lists, and
removes nothing; the fleet there runs in WSL, where tidy deletes. Its periodic pass still runs
there, and reads the size of rlx's folders as anywhere else (OA6): it plans and counts, and
frees nothing (:func:`apply` reports each item instead)."""
FREES_NOTHING_HERE = "rlx frees none of it by itself on native Windows"
"""What the words on the size against a limit add where tidy deletes nothing (OA6,
:data:`DELETES`): the Doctor's disk row and ``rlx tidy`` (R13: no key, no command)."""
REPORTS_ONLY = "tidy only reports on native Windows: the fleet runs in WSL, so run it there"
"""What a report on native Windows says of each item it would free (:data:`DELETES`). It names
no release (tester #8386): it said 0.10.2 in the releases after."""


# --- what may be deleted -------------------------------------------------------------------


class Refused(Exception):
    """A delete :func:`_remove` would not do: the path is outside rlx's roots, or a link."""


class Unfinished(Exception):
    """A folder set aside to be deleted (:data:`GOING`) that could not go whole."""


def _real(path: Path) -> Path | None:
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return None


@dataclass(frozen=True)
class Roots:
    """Where :func:`_remove` may delete, resolved when the plan was made."""

    trees: frozenset[Path] = frozenset()
    """Each project's ``.aisquare-worktrees``."""
    temp: frozenset[Path] = frozenset()
    """The accounts' temp root and the agents' temp root."""
    locks: frozenset[Path] = frozenset()
    """The system temp directories the migration locks are looked for in, for those alone."""
    personas: frozenset[Path] = frozenset()
    """The folders a persona copy is staged in (rule 7, :func:`_staging_folders`): a staging
    folder's name directly in one, that name alone, as :attr:`locks` admits a lock's."""
    doors: frozenset[Path] = frozenset()
    """The folders agents keep one message folder a session in (rule 8, ``MessageDoor.root``): a
    native session id's name directly in one, that name alone."""
    checkouts: frozenset[Path] = frozenset()
    """Every project's own root, forgotten ones included: never deleted, nor anything that
    holds one, nor anything inside one but its ``.aisquare-worktrees``."""
    home: Path | None = None
    """rlx's home, where it is one of :attr:`checkouts`: the board the captain and a Bossman
    work on is a project at the home itself, and the accounts' and the agents' temp roots lie in
    it, so that nothing of any ended session ever went there. It keeps nothing of rlx's own
    folders in it (:meth:`_kept_by`), and all else a project keeps: itself, what holds it, and
    what lies in it that no rule names. ``None`` where the home is no project."""
    runs: frozenset[Path] = frozenset()
    """Each system temp directory's ``pytest-of-<this user>`` (rule 6, A7): a ``pytest-<N>``
    folder directly in one, that name alone, as :attr:`locks` admits a lock's. Counted in the
    size the limit reads, but never where its free space is read (:func:`free_bytes`): a system
    temp can be memory (a tmpfs ``/tmp``), not the disk rlx's own folders are on."""

    def allows(self, path: Path) -> bool:
        """Whether ``path`` (its real place) lies strictly inside a tree or temp root (or is a
        migration lock's name in a lock directory, or a pytest run's in a ``pytest-of-<user>``),
        holds no project's root, and lies inside no project's root but through its
        ``.aisquare-worktrees`` (review of #58, M-c: containment, not equality)."""
        parent = _real(path.parent)
        if parent is None:
            return False
        here = parent / path.name
        if here in self.trees or here in self.temp or here in self.runs:
            return False
        staged = parent in self.personas and STAGING_NAME.fullmatch(path.name)
        if staged or (parent in self.doors and launch_seal.native_id(path.name)):
            # Rules 7's and 8's names alone, and never one in a project's own checkout.
            return not any(self._kept_by(checkout, here) for checkout in self.checkouts)
        if parent in self.locks and LOCK_NAME.fullmatch(path.name):
            return True
        run = parent in self.runs and PYTEST_RUN_NAME.fullmatch(path.name) is not None
        in_trees = any(here.is_relative_to(root) for root in self.trees)
        in_temp = any(here.is_relative_to(root) for root in self.temp)
        for checkout in self.checkouts:
            if checkout.is_relative_to(here):
                return False  # is, or holds, a project's own checkout
            if in_trees or (in_temp and not self._kept_by(checkout, here)):
                continue
            if here.is_relative_to(checkout):
                return False
        return in_trees or run or in_temp

    def _kept_by(self, checkout: Path, here: Path) -> bool:
        """Whether the project at ``checkout`` keeps ``here``, a path one of rlx's own folders
        holds: one that is it or holds it, and one in it, but where the project is rlx's home
        (:attr:`home`) and no person's repository. Asked at the plan and at the delete alike."""
        if checkout.is_relative_to(here):
            return True
        return here.is_relative_to(checkout) and (
            checkout != self.home or _is_a_repository(checkout)
        )


OTHER_REPOSITORIES = (".hg", ".jj", ".svn")
"""What marks a repository of another system than git, beside or without a ``.git``."""


def _is_a_repository(folder: Path) -> bool:
    """Whether ``folder`` is a repository of any kind at its root: a ``.git`` of any kind, a link
    or an empty file too, a bare one's shape, or another system's mark."""
    return any(
        _there(folder / name) for name in (".git", *OTHER_REPOSITORIES)
    ) or cachedir._is_bare_repository(folder)


def _remove(path: Path, roots: Roots, *, aside: bool = False) -> None:
    """THE one delete: ``path`` (a directory and all it holds, or a file), when ``roots``
    allows it; :class:`Refused` for a link, a Windows junction among them
    (``paths.is_link_or_junction``, JF2), or a path they do not. Links inside a directory are
    unlinked, never followed (``cachedir.remove_dir``).

    ``aside``: a directory is first renamed in its own folder (:data:`GOING`). That one step
    decides it: cut off after it, the delete is finished by the next plan (:func:`_going`), where
    each file that went had made the rest look used just now, for seven days more.
    :class:`Unfinished` when it then does not go whole."""
    info = os.lstat(path)
    if paths.is_link_or_junction(info):
        raise Refused(f"{path} is a link: tidy deletes no link's target, nor the link")
    if not roots.allows(path):
        raise Refused(f"{path} is outside rlx's own folders")
    parent = _real(path.parent)
    if parent is None:
        raise Refused(f"{path}'s folder cannot be read")
    if not shutil.rmtree.avoids_symlink_attacks:  # pragma: no cover - not on POSIX
        if stat.S_ISDIR(info.st_mode):
            cachedir.remove_dir(path)
        else:
            os.unlink(path)
        return
    # The folder checked, pinned: opened without following a link and compared, so a parent
    # swapped for a link after the check deletes nothing elsewhere (review of #58, the race).
    fd = os.open(parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
    try:
        if os.fstat(fd).st_ino != os.lstat(parent).st_ino:
            raise Refused(f"{path}'s folder changed while tidy looked")
        here = os.lstat(path.name, dir_fd=fd)
        if (here.st_dev, here.st_ino) != (info.st_dev, info.st_ino) or stat.S_ISLNK(here.st_mode):
            raise Refused(f"{path} changed while tidy looked")
        if stat.S_ISDIR(here.st_mode):
            name = path.name
            if aside:
                name = GOING + path.name
                os.rename(path.name, name, src_dir_fd=fd, dst_dir_fd=fd)
            try:
                # A cache's tag last (#59), and with rests: one folder can hold a million files.
                cachedir.remove_dir(name, dir_fd=fd, pace=cachedir.Pace())
            except OSError as exc:
                if not aside:
                    raise
                if not _there(parent / name):
                    return  # a person's tidy beside the pass finished it
                raise Unfinished(f"part of it is left, as {parent / name}: {exc}") from exc
        else:
            os.unlink(path.name, dir_fd=fd)
    finally:
        os.close(fd)


def _there(path: Path) -> bool:
    try:
        os.lstat(path)
    except OSError:
        return False
    return True


# --- the plan --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Item:
    """One path a plan frees, the rule that picked it, and what it takes on disk."""

    rule: str
    path: Path
    bytes: int
    board: str | None = None
    """The board it counts to (#59's receipt): its agent's, or its session's; a lock's none."""


@dataclass(frozen=True)
class Kept:
    """One path a rule looked at and keeps, with why, and its size where that helps a person
    decide (a repository rlx won't delete)."""

    rule: str
    path: Path
    why: str
    bytes: int | None = None


@dataclass
class _Action:
    items: list[Item]
    run: Callable[[], str | None]
    """Carries the items out; ``None`` when it did, else why it did not (re-checked first)."""
    aside: bool = False
    """It renames its one folder before it deletes it (:func:`_remove`), and raises where a part
    is left: one that has the name once it is done is another, made meanwhile."""


@dataclass
class Plan:
    """What :func:`apply` frees, in order, and what the rules keep, with why."""

    items: list[Item] = field(default_factory=list)
    kept: list[Kept] = field(default_factory=list)
    roots: Roots = field(default_factory=Roots)
    actions: list[_Action] = field(default_factory=list)
    branches: list[tuple[Path, str]] = field(default_factory=list)
    """``(repo, branch)``: the ``fleet/…`` branches reap's sweep deletes once the planned trees
    are gone (``fleet.sweep_plan``), shown in the dry run and deleted, those alone, by apply."""
    sweeps: list[Callable[[fleet_service.ReapReport], None]] = field(default_factory=list)
    ignored: list[Path] = field(default_factory=list)
    """Roots whose CACHEDIR.TAG authorises nothing (:data:`ROOT_TAG`), said apart from what is
    kept, so a freed tree is never also named under ``kept`` (tester #3577, m1)."""
    size_kept: bool = True
    """Whether a kept repository is listed with its size (:func:`plan`'s ``size_kept``)."""
    whose: dict[Path, str] = field(default_factory=dict)
    """Each numbered scratch folder judged, by whose it is and since when its session is over
    (DK1): its name says nothing to a person."""
    listed: list[Item] = field(default_factory=list)
    """What the first periodic pass that may free a kind of scratch folder would free of it, and
    only lists (:func:`_list_a_day_ahead`)."""
    copies: dict[Path, int] = field(default_factory=dict)
    """How many plain copies of a source tree go with a session's whole folder
    (:class:`_Copies`): most of what it takes, and said where it is named."""

    def of(self, path: Path) -> str | None:
        """Whose scratch folder ``path`` is in, or is (:attr:`whose`), and what of note goes
        with it (:attr:`copies`)."""
        said = [next((self.whose[at] for at in (path, *path.parents) if at in self.whose), None)]
        count = self.copies.get(path)
        if count:
            said.append(
                f"{count} plain {'copy' if count == 1 else 'copies'} of a source tree in it, "
                "with an empty .git"
            )
        return "; ".join(each for each in said if each) or None

    @property
    def bytes(self) -> int:
        return sum(item.bytes for item in self.items)

    def counts(self) -> dict[str, int]:
        found = {rule: 0 for rule in RULES}
        for item in self.items:
            found[item.rule] += 1
        return {rule: n for rule, n in found.items() if n}

    def add(self, items: list[Item], run: Callable[[], str | None], *, aside: bool = False) -> None:
        """Plan ``items``, which go together, unless the delete would refuse one of them
        (:meth:`Roots.allows`, the one question it asks too): then that is kept, with why, so
        neither a dry run nor the first list promises what stays."""
        refused = [item for item in items if not self.roots.allows(item.path)]
        for item in refused:
            self.kept.append(Kept(item.rule, item.path, A_PROJECTS, item.bytes))
        if items and not refused:
            self.items.extend(items)
            self.actions.append(_Action(items, run, aside))


@dataclass
class Report:
    """What :func:`apply` did: each item freed, or not and why, and what reap's branch sweep
    deleted beside the trees."""

    freed: list[Item] = field(default_factory=list)
    anew: set[Path] = field(default_factory=set)
    """Of :attr:`freed`, where a folder of that name is again by now (:data:`MADE_ANEW`)."""
    not_freed: list[tuple[Item, str]] = field(default_factory=list)
    kept: list[Kept] = field(default_factory=list)
    branches_deleted: list[tuple[Path, str]] = field(default_factory=list)
    left: list[Item] = field(default_factory=list)
    """What a pass that began over its limit left for a later one, once it was down to its stop
    line (OA6, :func:`apply`'s ``down_to``): never tried, so neither freed nor failed."""
    failed: list[tuple[Item, str]] = field(default_factory=list)
    """Of :attr:`not_freed`, what failed to go (OA6): its delete raised, or said it was done
    and the path is still there. Not a re-check that declined it (``skipped: …``, a tree reap
    keeps): that is rlx choosing to keep it, and nothing failed."""

    @property
    def bytes(self) -> int:
        return sum(item.bytes for item in self.freed)


def plan(*, now: datetime | None = None, size_kept: bool = True, into: Plan | None = None) -> Plan:
    """Every path ``rlx tidy`` would free now, with its rule and size, and every path a rule
    keeps, with why. Reads only: nothing is deleted, and no lock is taken. ``size_kept``: a
    kept repository's size, for a person deciding what to remove by hand; the periodic job
    (#59) asks without, or each pass would walk again every repository tidy never deletes.
    ``into``: the plan filled in as the rules go, so a look cut short (``cachedir.OutOfTime``,
    the Doctor's, #60) keeps what it had found: each item whole, a lower bound. Its deadline
    (``cachedir.walking_until``) is asked before each project's git steps, each tree, the
    branch sweep and each walk, so none starts once it has passed. One already running (a
    git call, up to its own timeout) finishes first: the deadline stops what comes next."""
    at = now or _now()
    config = _settings()
    with store_session() as store:
        projects = store.list_projects(all=True)
        # Liveness from every row there is, a forgotten project's too (review of #58, M2):
        # forgetting refuses only live rows, so a paused agent can sit in one.
        every = _every_row(store)
        result = into if into is not None else Plan()
        result.roots = _roots(projects, store.list_projects(all=True, include_forgotten=True))
        result.size_kept = size_kept
        commands = _command_lines()
        for project in projects:
            cachedir.in_time()  # no project's git steps start past a budgeted look's deadline
            _ended_worktrees(store, project, result)
            if config.idle_build_hours > 0:
                rows = [row for row in every if row.project_id == project.id]
                _idle_build_output(store, project, rows, config, at, result)
        _going(result)
        _session_trees(store, every, commands, at, result)
    _ended_message_folders(every, commands, at, result)
    _stale_locks(at, result)
    _left_staging(at, result)
    _agent_tmpdirs(at, result)
    # Last: the largest folders by far, and a budgeted look (the Doctor's) ends in them.
    _numbered_trees(commands, at, result)
    return result


def _every_row(store: ContextStore) -> _Rows:
    return _Rows(
        row
        for project in store.list_projects(all=True, include_forgotten=True)
        for row in store.fleet_agents(project.id)
    )


def apply(made: Plan, *, down_to: tuple[int, int] | None = None) -> Report:
    """Carry out ``made``, exactly, and decide nothing again: each action re-checks its items
    first and never frees more than planned (a tree planned kept loses its caches alone), and an
    item still there afterwards is reported with why. Then the planned branches, those alone.

    ``down_to``: ``(total, stop)``, for a periodic pass that began over its limit (OA6): the
    actions largest first, and none begun once ``total``, less what was freed, is at ``stop`` or
    under. What that leaves is :attr:`Report.left`, for a later pass, and reap's branch sweep
    waits for that pass too: a branch it planned to delete may be a left tree's."""
    report = Report(kept=list(made.kept))
    if not DELETES:
        report.not_freed = [(item, REPORTS_ONLY) for item in made.items]
        return report
    actions = made.actions
    if down_to is not None:
        actions = sorted(actions, key=lambda action: -sum(item.bytes for item in action.items))
    for action in actions:
        if down_to is not None and down_to[0] - report.bytes <= down_to[1]:
            report.left.extend(action.items)
            continue
        raised = left = False
        try:
            why = action.run()
        except (OSError, Refused, Unfinished, ValueError, fleet_service.FleetError) as exc:
            why, raised, left = str(exc), True, isinstance(exc, Unfinished)
        gone = action.aside and why is None
        for item in action.items:
            there = _there(item.path)
            if left or (there and not gone):
                report.not_freed.append((item, why or "still there"))
                if raised or why is None:
                    report.failed.append((item, why or "still there"))
            else:
                report.freed.append(item)
                if there:
                    report.anew.add(item.path)
    if report.left:
        return report
    reaped = fleet_service.ReapReport()
    for sweep in made.sweeps:
        try:
            sweep(reaped)
        except fleet_service.FleetError:
            continue
    report.branches_deleted = list(reaped.branches_deleted)
    return report


def _reals(found: Iterable[Path]) -> frozenset[Path]:
    return frozenset(real for real in map(_real, found) if real is not None)


def _home_among(checkouts: frozenset[Path]) -> Path | None:
    home = _real(paths.aisquare_home())
    return home if home in checkouts else None


def _with_projects_now(roots: Roots, store: ContextStore) -> Roots:
    """``roots`` with the projects there are now beside those of its plan: a pass can take hours,
    and a person start an agent in an old scratch folder meanwhile."""
    every = store.list_projects(all=True, include_forgotten=True)
    checkouts = roots.checkouts | _reals(project.root for project in every)
    return replace(roots, checkouts=checkouts, home=_home_among(checkouts))


def _a_projects_now(path: Path, roots: Roots, store: ContextStore) -> bool:
    """Whether a project that was not there at the plan keeps ``path``."""
    return roots.allows(path) and not _with_projects_now(roots, store).allows(path)


def _roots(projects: Iterable[ProjectInfo], every: Iterable[ProjectInfo]) -> Roots:
    checkouts = _reals(project.root for project in every)
    return Roots(
        trees=_reals(project.root / WORKTREES_DIR for project in projects),
        temp=_reals((claude_accounts.tmp_root(), paths.agent_tmp_root())),
        locks=_reals(_system_temp_dirs()),
        personas=_reals(_staging_folders()),
        doors=_reals(each.message_door.root() for each in registered() if each.message_door),
        checkouts=checkouts,
        home=_home_among(checkouts),
        # Review of #872, MINOR 2: where tidy deletes nothing (native Windows), pytest's runs
        # are not counted either, so no limit is read against a size rlx cannot free there.
        runs=_reals(_pytest_roots()) if DELETES else frozenset(),
    )


# --- 1. ended agents' worktrees: reap's worktree half ---------------------------------------


def _untracked_caches(tree: Path) -> list[Path]:
    """The caches among ``tree``'s untracked entries, as reap deletes them: each entry that is
    one, or the caches inside one that holds nothing else."""
    _failed, untracked, _other = fleet_service._untracked_caches(tree)
    return [
        found
        for entry in untracked
        for found in ([entry] if cachedir.is_cache(entry) else cachedir.cache_dirs(entry))
    ]


def _ended_worktrees(store: ContextStore, project: ProjectInfo, result: Plan) -> None:
    trees = fleet_service.ended_trees(store, project)
    if trees is None:
        return
    if isinstance(trees, fleet_service.RootUnseen):
        result.kept.append(Kept(ENDED_WORKTREE, trees.root, trees.why))
        return
    going: list[Path] = []
    for agent in trees.candidates:
        cachedir.in_time()
        tree = agent.cwd
        try:
            if not fleet_service._present(tree):
                continue
        except OSError as exc:
            result.kept.append(Kept(ENDED_WORKTREE, tree, f"not looked at: {exc.strerror}"))
            continue
        if not result.roots.allows(tree):
            result.kept.append(
                Kept(ENDED_WORKTREE, tree, f"not under {WORKTREES_DIR}: reap judges it")
            )
            continue
        if os.path.islink(tree):
            result.kept.append(Kept(ENDED_WORKTREE, tree, fleet_service.LINKED_TREE))
            continue
        if not _there(tree / ".git"):
            # Asked there, git would answer for the repository above it (review of #58).
            result.kept.append(Kept(ENDED_WORKTREE, tree, "it has no .git of its own: kept"))
            continue
        if cachedir.is_cache_dir(tree):
            result.ignored.append(tree)
        try:
            why = fleet_service._why_kept(trees.root, tree, trees.default)
            caches = _untracked_caches(tree)
        except fleet_service.FleetError as exc:
            result.kept.append(Kept(ENDED_WORKTREE, tree, f"git could not be asked ({exc})"))
            continue
        board = agent.board or agent.project_id
        if why is None:
            going.append(tree)
            items = [Item(ENDED_WORKTREE, tree, cachedir.allocated_bytes(tree), board)]
        else:
            result.kept.append(Kept(ENDED_WORKTREE, tree, why))
            items = [
                Item(ENDED_WORKTREE_CACHE, c, cachedir.allocated_bytes(c), board) for c in caches
            ]
        result.add(
            items,
            _reap_one(project, agent, trees, remove=why is None, caches=caches, roots=result.roots),
        )
    unplaced = fleet_service._unplaced_trees_kept(trees.placed, trees.owners, trees.in_use)
    result.kept.extend(Kept(ENDED_WORKTREE, tree, why) for tree, why in unplaced)
    root, common, default = trees.root, trees.common, trees.default
    rows = store.fleet_agents(project.id)
    cachedir.in_time()  # the branch sweep asks git of each branch: not past the deadline either
    try:
        done, _kept = fleet_service.sweep_plan(root, common, default, rows, gone=going)
    except fleet_service.FleetError:
        return
    if not done:
        return
    result.branches.extend((root, branch) for branch in done)

    def sweep(report: fleet_service.ReapReport) -> None:
        fleet_service._delete_swept(root, common, done, report)

    result.sweeps.append(sweep)


def _reap_one(
    project: ProjectInfo,
    agent: FleetAgent,
    trees: fleet_service.EndedTrees,
    *,
    remove: bool,
    caches: list[Path],
    roots: Roots,
) -> Callable[[], str | None]:
    def run() -> str | None:
        with store_session() as store:
            now = store.get_fleet_agent(agent.id)
            if now is None or now.paused_at is not None or now.ended_at is None:
                return "skipped: the agent is paused or back since the plan"
            removed, kept = fleet_service._reap_tree(
                store,
                project,
                agent,
                trees.default,
                trees.common,
                trees.read_at,
                remove=remove,
                caches=caches,
                allows=roots.allows,
            )
        if removed or not remove:
            return None if removed else kept
        return kept or "another agent is at the tree now"

    return run


# --- 2. ended sessions' temp trees ------------------------------------------------------------


def _command_lines() -> list[str] | None:
    """Every running process's command line, every user's and every terminal's or none (``ps
    -A``, POSIX), read once; ``None`` where they cannot be read (no ``ps``, as on Windows, or it
    did not answer): then no session is taken for ended."""
    if sys.platform == "win32":
        return None
    listed = process_table._run(["ps", "-A", "-ww", "-o", "args="])
    if listed is None or listed.returncode != 0:
        return None
    return [line for line in listed.stdout.splitlines() if line.strip()]


def _named_running(identifier: str, commands: list[str] | None) -> bool | None:
    """Whether a running process names ``identifier`` on its command line (``--session-id``,
    ``--resume``); ``None`` when the processes could not be read."""
    if commands is None:
        return None
    return any(identifier in line for line in commands)


def _mtime(path: Path) -> datetime | None:
    try:
        return datetime.fromtimestamp(os.lstat(path).st_mtime, UTC)
    except OSError:
        return None


def _last_moved(directory: Path, *more: datetime | None) -> datetime | None:
    """When anything of ``directory`` last moved: its own and its entries' modification times,
    and ``more`` (a board session's last hook, its transcript's time)."""
    times = [_mtime(directory), *more]
    try:
        with os.scandir(directory) as listing:
            times.extend(_mtime(Path(entry.path)) for entry in listing)
    except OSError:
        pass
    known = [moment for moment in times if moment is not None]
    return max(known) if known else None


def _held_by(rows: Iterable[FleetAgent]) -> bool:
    """Whether any of ``rows`` is live or paused: its session is not ended."""
    return any(row.ended_at is None or row.paused_at is not None for row in rows)


def _is_session_id(name: str) -> bool:
    try:
        uuid.UUID(name)
    except ValueError:
        return False
    return True


def _session_dirs(root: Path) -> list[Path]:
    """``<slot>/claude-<uid>/<project>/<session id>/`` under the accounts' temp root, links
    never followed, and only a directory named by a session id: anything else there is not
    ours to judge."""
    found: list[Path] = []
    for slot in _subdirs(root):
        for user in _subdirs(slot):
            if not user.name.startswith("claude-"):
                continue
            for project in _subdirs(user):
                found.extend(path for path in _subdirs(project) if _is_session_id(path.name))
    return found


def _subdirs(path: Path) -> list[Path]:
    cachedir.in_time()  # a budgeted look (the Doctor's, #60) ends here once out of time
    try:
        with os.scandir(path) as listing:
            return sorted(
                Path(entry.path) for entry in listing if paths.lists_a_folder_of_its_own(entry)
            )
    except OSError:
        return []


@dataclass(frozen=True)
class _Liveness:
    """What says whether a session is over, read once for the plan and again before each act."""

    held: bool
    """A live or paused row names it (its own id, or one it held before a ``/clear``:
    ``fleet-held:``), carries on the agent that did (:func:`_carried_on`), or works in its
    directory (review of #58, M-c)."""
    ended_at: datetime | None
    """CURRENT positive evidence it ended (review of #58, M1 and M-a): its board row's
    ``ended_at``, set and not cleared by a resume, every row naming it ended, and none made
    after it ended (a resume names it again). ``None``: not ended, whatever its idleness. When
    its agent ended, where that was later (review of #1080): a ``/clear`` ends a session days
    before its agent, and so does ``team prune``, and a restart takes the agent up again."""
    running: bool | None
    """A running process names it; ``None`` when the processes could not be read."""
    wrote: datetime | None
    """When the session itself last wrote: its board row's last hook, its transcript."""
    board: str | None = None
    """The board its own row is on, which what tidy frees of it counts to (#59)."""


class _Rows(list[FleetAgent]):
    """Every project's fleet rows (:func:`_every_row`), by what ties them to each other. Read
    once, never changed."""

    @functools.cached_property
    def by_session(self) -> dict[str, list[FleetAgent]]:
        found: dict[str, list[FleetAgent]] = {}
        for row in self:
            if row.session_id is not None:
                found.setdefault(row.session_id, []).append(row)
        return found

    @functools.cached_property
    def by_label(self) -> dict[tuple[str, str], list[FleetAgent]]:
        found: dict[tuple[str, str], list[FleetAgent]] = {}
        for row in self:
            found.setdefault((row.project_id, row.label), []).append(row)
        return found

    @functools.cached_property
    def by_key(self) -> dict[str, list[FleetAgent]]:
        found: dict[str, list[FleetAgent]] = {}
        for row in self:
            if (key := _first_spawn_key(row)) is not None:
                found.setdefault(key, []).append(row)
        return found


def _first_spawn_key(row: FleetAgent) -> str | None:
    """The key minted at an agent's first spawn, which every replacement of it replays
    (``LaunchSpec.tmp_key``); ``None`` on a row recorded before there was one."""
    return row.launch_spec.tmp_key if row.launch_spec is not None else None


def _may_be_one_agent(row: FleetAgent, later: FleetAgent) -> bool:
    """Whether ``later``, under ``row``'s label, may be the same agent (review of #1080). Two
    keys tell two agents apart, except across a change of role or of agent program, where a
    replacement gets a new one; and a row that does not say leaves it open."""
    ours, theirs = _first_spawn_key(row), _first_spawn_key(later)
    if ours is None or theirs is None or ours == theirs:
        return True
    return row.role != later.role or row.agent is None or row.agent != later.agent


def _naming(store: ContextStore, session_id: str, every: _Rows) -> list[FleetAgent]:
    """The rows naming ``session_id``: its own, and the row it was before a ``/clear`` or a
    hand-over moved that row to another session (``store.FLEET_HELD``)."""
    rows = list(every.by_session.get(session_id, ()))
    known = {row.id for row in rows}
    # Read by its id too, whatever project lists it: a purged project's rows are listed by none.
    found = store.fleet_agent_for_session(session_id)
    if found is not None and found.id not in known:
        rows.append(found)
        known.add(found.id)
    holder = store.get_meta(f"{FLEET_HELD}{session_id}")
    if holder:
        row = store.get_fleet_agent(holder)
        if row is None:
            raise _HeldUnread(holder)
        if row.id not in known:
            rows.append(row)
    return rows


def _carried_on(store: ContextStore, named: list[FleetAgent], every: _Rows) -> list[FleetAgent]:
    """The rows that carry on the agent of ``named``, the rows naming a session (review of
    #1080): what it left its folder to may still be used by. A restart or an account's move that
    resumes makes a new row on the session the last one was on, wherever a ``/clear`` had taken
    that since. One that starts afresh has the agent's key, whatever its label. The label alone
    counts too, where the keys do not tell that it went to another agent
    (:func:`_may_be_one_agent`): labels are used again, and some ``coder-1``, or a manager, is
    nearly always there. The first that is live or paused is all there is to know."""
    found = {row.id: row for row in named}
    pending, asked = list(named), set[str]()
    while pending:
        row = pending.pop()
        named_so = every.by_label.get((row.project_id, row.label), ())
        same_key = every.by_key.get(_first_spawn_key(row) or "", ())
        more = [
            later
            for later in (*same_key, *(each for each in named_so if _may_be_one_agent(row, each)))
            if later.created_at >= row.created_at
        ]
        if not _held_by(more) and row.session_id is not None and row.session_id not in asked:
            asked.add(row.session_id)
            more += _naming(store, row.session_id, every)
        for each in more:
            if each.id not in found:
                if _held_by([each]):
                    return [each]
                found[each.id] = each
                pending.append(each)
    return [row for row in found.values() if row not in named]


class _HeldUnread(Exception):
    """A ``fleet-held:`` row that cannot be read: it HOLDS its session (review of #58)."""


def _liveness(
    store: ContextStore,
    session_id: str,
    directory: Path,
    every: _Rows,
    commands: list[str] | None,
) -> _Liveness:
    try:
        rows = _naming(store, session_id, every)
        carried = _carried_on(store, rows, every)
    except _HeldUnread:
        return _Liveness(held=True, ended_at=None, running=None, wrote=None)
    inside = _real(directory)
    working_there = inside is not None and any(
        (cwd := _real(row.cwd)) is not None and cwd.is_relative_to(inside)
        for row in every
        if row.ended_at is None or row.paused_at is not None
    )
    session = store.get_session(session_id)
    wrote: list[datetime | None] = []
    ended_at = None
    if session is not None:
        transcript = _mtime(Path(session.transcript_path)) if session.transcript_path else None
        wrote = [session.last_seen_at, transcript]
        end = session.ended_at
        # An explicit end alone (review of #58, M2): every row naming it ended by rlx's word
        # (ended_by: a stop, the agent's exit, reap), none made after the board's end. A board
        # end with no such row (``team prune``'s idleness end, which records no cause) is none.
        if (
            end is not None
            and rows
            and all(
                row.ended_at is not None and row.ended_by in EXPLICIT_ENDS and row.created_at <= end
                for row in rows
            )
            and all(row.ended_by in EXPLICIT_ENDS for row in carried)
        ):
            ended_at = max(end, *(row.ended_at for row in (*rows, *carried) if row.ended_at))
    known = [moment for moment in wrote if moment is not None]
    running = _named_running(session_id, commands)
    if running is False and _is_numbered(directory):
        # The old name had the id in it, so a program run out of the folder named the session.
        running = _named_running(f"{directory.parent.name}/{directory.name}", commands)
    return _Liveness(
        held=_held_by([*rows, *carried]) or working_there,
        ended_at=ended_at,
        running=running,
        wrote=max(known) if known else None,
        board=session.project_id if session is not None else None,
    )


def _session_trees(
    store: ContextStore,
    every: _Rows,
    commands: list[str] | None,
    at: datetime,
    result: Plan,
) -> None:
    how = _NUMBERED.get()
    if how is not None and how.stage == "wait":
        return
    root = claude_accounts.tmp_root()
    sessions = _session_dirs(root)
    if sessions and commands is None:
        result.kept.append(Kept(SESSION_DIR, root, PROCESSES_UNREAD))
        return
    for directory in sessions:
        cachedir.in_time()
        session_id = directory.name
        alive = _liveness(store, session_id, directory, every, commands)
        if alive.held or alive.running is not False or alive.ended_at is None:
            continue  # without current evidence it ended, nothing of it is touched (M1)
        moved = _last_moved(directory, alive.wrote)
        if moved is None or at - moved < ENDED_IDLE:
            continue
        if how is None or how.stage == "free":
            _one_session(directory, session_id, alive.ended_at, at, result, board=alive.board)
            continue
        found = Plan(roots=result.roots, size_kept=result.size_kept)
        found.whose[directory] = _whose(store, session_id, every, alive.ended_at)
        _one_session(directory, session_id, alive.ended_at, at, found, board=alive.board)
        _take(found, result, listed=True)


def _take(found: Plan, result: Plan, *, listed: bool) -> None:
    """One session's plan into the whole: to be freed, or only ``listed``."""
    result.kept.extend(found.kept)
    result.ignored.extend(found.ignored)
    result.whose.update(found.whose)
    result.copies.update(found.copies)
    if listed:
        result.listed.extend(found.items)
    else:
        result.items.extend(found.items)
        result.actions.extend(found.actions)


def _going(result: Plan) -> None:
    """What an earlier delete of a session's whole folder left when it was cut off: a folder
    named by :data:`GOING`, where a session's own is. It was judged then, so it goes now."""
    for slot in _subdirs(claude_accounts.tmp_root()):
        for user in _subdirs(slot):
            if not user.name.startswith("claude-"):
                continue
            for path in (path for folder in _subdirs(user) for path in _subdirs(folder)):
                if not path.name.startswith(GOING) or not _is_mine(path):
                    continue
                result.whose[path] = "what is left of a session's folder that tidy began to free"

                def finish(path: Path = path) -> str | None:
                    _remove(path, result.roots)
                    return None

                item = Item(SESSION_DIR, path, cachedir.allocated_bytes(path))
                result.add([item], finish)


# --- the same, in folders named by a number (DK1) ---------------------------------------------


def _is_numbered(directory: Path) -> bool:
    return directory.parent.name == claude_accounts.SCRATCH and not _is_session_id(directory.name)


def _numbers(store: ContextStore) -> dict[str, str]:
    """The number each session's scratch folder is named by (``claude_accounts.scratch_number``),
    and that session, of every session this home knows. One that two sessions share is left
    out: whose folder it is cannot be said, so it is kept."""
    found: dict[str, str] = {}
    twice: set[str] = set()
    for session_id in store.every_session_id():
        number = claude_accounts.scratch_number(session_id)
        if found.setdefault(number, session_id) != session_id:
            twice.add(number)
    return {number: session_id for number, session_id in found.items() if number not in twice}


def _numbered_dirs(root: Path, numbers: Mapping[str, str]) -> list[Path]:
    """``<slot>/claude-<uid>/s/<number>/`` under the accounts' temp root, links never followed,
    and only one whose number follows from a session this home knows."""
    return [
        path
        for slot in _subdirs(root)
        for user in _subdirs(slot)
        if user.name.startswith("claude-")
        for scratch in _subdirs(user)
        if scratch.name == claude_accounts.SCRATCH
        for path in _subdirs(scratch)
        if path.name in numbers
    ]


@dataclass(frozen=True)
class _Looked:
    """What a periodic pass found in a numbered folder it frees nothing of now."""

    at: datetime
    kept: tuple[Kept, ...]


_Stage = Literal["list", "wait", "free"]
"""``list``: no pass has listed any yet, so what this one would free it lists alone
(:attr:`Plan.listed`). ``wait``: until a day after that, none is looked at. ``free``."""


@dataclass
class _Numbered:
    """How a periodic pass takes sessions' scratch folders; a person's ``rlx tidy`` has none of
    it, and looks at each one now."""

    stage: _Stage
    looked: dict[Path, _Looked] = field(default_factory=dict)
    """Numbered folders alone."""


_NUMBERED: ContextVar[_Numbered | None] = ContextVar("numbered", default=None)


def _numbered_trees(commands: list[str] | None, at: datetime, result: Plan) -> None:
    """Ended sessions' numbered scratch folders, each judged as :func:`_session_trees` judges
    one named by its session, once that session has been over for :data:`RESUMABLE`."""
    how = _NUMBERED.get()
    if how is not None and how.stage == "wait":
        return
    root = claude_accounts.tmp_root()
    with store_session() as store:
        numbers = _numbers(store)
        folders = _numbered_dirs(root, numbers)
        if folders and commands is None:
            if not any(found.why == PROCESSES_UNREAD for found in result.kept):
                result.kept.append(Kept(SESSION_DIR, root, PROCESSES_UNREAD))
            return
        every = _every_row(store) if folders else _Rows()
        if how is not None:
            here = set(folders)
            how.looked = {path: seen for path, seen in how.looked.items() if path in here}
        for directory in folders:
            cachedir.in_time()
            session_id = numbers[directory.name]
            alive = _liveness(store, session_id, directory, every, commands)
            if alive.held or alive.running is not False or alive.ended_at is None:
                continue
            moved = _last_moved(directory, alive.wrote, alive.ended_at)
            if moved is None or at - moved < RESUMABLE:
                continue
            seen = how.looked.get(directory) if how is not None else None
            if seen is not None and timedelta(0) <= at - seen.at < LOOK_AGAIN:
                result.kept.extend(seen.kept)
                continue
            result.whose[directory] = _whose(store, session_id, every, alive.ended_at)
            found = Plan(roots=result.roots, size_kept=result.size_kept)
            _one_session(directory, session_id, alive.ended_at, at, found, board=alive.board)
            _take(found, result, listed=how is not None and how.stage == "list")
            if how is not None and not found.items:
                how.looked[directory] = _Looked(at, tuple(found.kept))


def _whose(store: ContextStore, session_id: str, every: _Rows, ended_at: datetime) -> str:
    row, _project = _session_of(store, session_id, every)
    name = row.label if row is not None else f"session {session_id[:8]}"
    return f"{name}, over since {ended_at.astimezone():%d %b %H:%M}"


def first_list_path() -> Path:
    """What the first pass would free of sessions' scratch folders, beside its stamp."""
    return paths.watch_dir() / "tidy-first-list.txt"


LISTED_FROM = "scratch_from"
"""The stamp's word on when passes begin to free sessions' scratch folders, which one lists first.
Not ``numbered_from``, as 0.10.8's candidates wrote it: their list had neither the largest folders
nor those with a plain copy of a source tree in them, nor any named by an id."""


def _listing_stage(stamp: dict[str, Any], at: datetime) -> _Stage:
    begins = _last_pass_at(stamp, LISTED_FROM)
    if begins is None or begins - at > ANNOUNCED:  # none listed yet, or by a clock set back since
        return "list"
    return "wait" if at < begins else "free"


def _list_a_day_ahead(at: datetime, made: Plan) -> str | None:
    """Write what the first pass would free of sessions' scratch folders (:attr:`Plan.listed`) to
    :func:`first_list_path`, largest first, each with its size, whose it is and the rule, and
    say it once: one plain note on the board most of it counts to, which wakes no one. Returns
    when freeing begins, for the stamp; ``None`` where there was nothing to list, or where the
    board did not take the line: the next pass lists again, as nobody was told. A list that
    cannot be written raises: nothing is freed that was not listed."""
    from aisquare.core import orchestrator

    if not made.listed:
        return None
    begins = at + ANNOUNCED
    when = f"{begins.astimezone():%d %b %H:%M}"
    total = size_text(sum(item.bytes for item in made.listed))
    lines = [
        f"From {when} on, tidy frees these by itself: {total} in {len(made.listed)} places. They "
        "are scratch folders of Claude Code sessions that are over, which tidy has left lying "
        "until now. To keep something, move it out of its folder before then.",
        "",
    ]
    for item in sorted(made.listed, key=lambda item: (-item.bytes, str(item.path))):
        lines += [
            f"{size_text(item.bytes):>9}  {paths.shown(item.path)}",
            f"           {made.of(item.path)}: {LISTED_WHY.get(item.rule, item.rule)}",
        ]
    file = first_list_path()
    file.parent.mkdir(parents=True, exist_ok=True)
    atomic.write_replacing(file, "\n".join(lines) + "\n", durable=False, keep_mode=False)
    boards: dict[str, int] = {}
    for item in made.listed:
        if item.board is not None:
            boards[item.board] = boards.get(item.board, 0) + item.bytes
    if boards and orchestrator.team_enabled():
        told = _say(
            max(sorted(boards), key=lambda board: boards[board]),
            f"tidy now knows the scratch folders of Claude Code sessions that are over. From {when}"
            f" on it frees {total} of them by itself. The list, with why each may go: "
            f"{paths.shown(file)}",
        )
        if not told:
            return None
    return begins.isoformat(timespec="seconds")


PROCESSES_UNREAD = "the running processes could not be read: no session ended"
LISTED_WHY = {
    SESSION_DIR: "over for 7 days, nothing in it changed since, and no git repository in it",
    SESSION_CACHE: "build output, which can be made again",
    SESSION_CHECKOUT: "a git worktree with nothing in it that is only there",
}


def _empty_git(dot: Path) -> os.stat_result | None:
    """What ``lstat`` says of ``dot``, a ``.git``, when it is an empty regular file of this
    user's, with no other system's repository beside it: it names no repository at all. ``None``
    for any other: one with a single byte in it, a link, a folder, one that cannot be read."""
    try:
        info = os.lstat(dot)
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_size or not _mine(info):
        return None
    return None if any(_there(dot.parent / name) for name in OTHER_REPOSITORIES) else info


def _common_git_dir(root: Path) -> Path | None:
    """The git directory that lists the worktrees of the repository ``root`` is in, read from
    the files alone; ``None`` where there is none to be found."""
    for here in (root, *root.parents):
        dot = here / ".git"
        if _there(dot):
            own = _real(dot) if dot.is_dir() else _gitfile_line(dot, "gitdir: ")
            return own.parent.parent if own and own.parent.name == "worktrees" else own
        if cachedir._is_bare_repository(here):
            return here
    return None


def _listed_worktrees(checkouts: Iterable[Path]) -> frozenset[tuple[int, int]] | None:
    """The ``.git`` of each worktree that a repository of ``checkouts`` lists, by device and
    number, whatever it holds now; ``None`` where a list is there and cannot be read."""
    found: set[tuple[int, int]] = set()
    for git in {git for git in map(_common_git_dir, checkouts) if git is not None}:
        try:
            names = os.listdir(git / "worktrees")
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            return None
        for name in names:
            dot = _gitfile_line(git / "worktrees" / name / "gitdir")
            with contextlib.suppress(OSError):
                if dot is not None:
                    info = os.lstat(dot)
                    found.add((info.st_dev, info.st_ino))
    return frozenset(found)


class _Copies:
    """Which ``.git`` in a session's folder names no repository, so that the folder it lies in is
    a plain copy of a source tree, as the sessions that review a pull request make them, and goes
    with the session's folder like any other. An empty one alone (:func:`_empty_git`), and never
    one that a repository of a known project lists as its worktree's (:data:`EMPTIED`). Only that
    rule asks it: an agent's own temp, a cache and reap's rule take any ``.git`` for a
    repository's. Each is made for one look, and reads the lists anew."""

    def __init__(self, checkouts: Iterable[Path]) -> None:
        self.found: list[Path] = []
        """The copies :func:`_repositories` went through, the outermost only."""
        self.passed: set[tuple[int, int]] = set()
        """Each ``.git`` it said names none, by device and number."""
        self._checkouts = checkouts

    @functools.cached_property
    def _listed(self) -> frozenset[tuple[int, int]] | None:
        return _listed_worktrees(self._checkouts)

    def __call__(self, dot: Path) -> bool:
        info = _empty_git(dot)
        if info is None or self._listed is None or (info.st_dev, info.st_ino) in self._listed:
            return False
        self.passed.add((info.st_dev, info.st_ino))
        return True

    def one_is_listed(self, checkouts: Iterable[Path]) -> bool:
        """Whether a repository of ``checkouts``, the projects there are by now, lists one that
        this look took for a copy's, or its list cannot be read."""
        listed = _listed_worktrees(checkouts) if self.passed else frozenset()
        return listed is None or not self.passed.isdisjoint(listed)

    def emptied(self, tree: Path) -> bool:
        """Whether ``tree`` is a known project's worktree whose ``.git`` was emptied."""
        info = _empty_git(tree / ".git")
        return (
            info is not None
            and self._listed is not None
            and (info.st_dev, info.st_ino) in self._listed
        )

    def add(self, tree: Path) -> None:
        if not any(tree.is_relative_to(copy) for copy in self.found):
            self.found.append(tree)


def _repositories(
    directory: Path, *, bundles: bool = True, copies: _Copies | None = None
) -> list[Path]:
    """Every git repository in ``directory``, ``directory`` itself among them when it is one:
    each folder holding a ``.git`` (a clone's, a worktree's or a submodule's) and each bare
    repository, and each bundle (``cachedir.is_bundle``: a repository in one file, manager
    #3697), the outermost only, links not followed (nor a Windows junction, JF2) and no mount
    walked (M3: one holds what no rule judges, :func:`_one_session`). A tag hides none (review
    of #58, C2). Without ``bundles``, files are opened in tagged caches alone, which can go by
    themselves (DK1). With ``copies``, a plain copy is none, and is gone through for what lies
    deeper in it; and a clone of another system than git (:data:`OTHER_REPOSITORIES`) is one."""
    found: list[Path] = []
    pending = [(directory, bundles)]
    device = cachedir._device(directory)
    while pending:
        here, opens = pending.pop()
        dot = here / ".git"
        there = _there(dot)
        plain = there and copies is not None and copies(dot)
        if (there and not plain) or cachedir._is_bare_repository(here):
            found.append(here)
            continue
        if plain and copies is not None:
            copies.add(here)
        cachedir.in_time()
        try:
            with os.scandir(here) as listing:
                entries = list(listing)
        except OSError:
            continue
        if copies is not None and any(entry.name in OTHER_REPOSITORIES for entry in entries):
            found.append(here)
            continue
        files: list[os.DirEntry[str]] = []
        opens = opens or (
            any(entry.name == cachedir.TAG for entry in entries) and cachedir.is_cache_dir(here)
        )
        for entry in entries:
            inner = Path(entry.path)
            if paths.lists_a_folder_of_its_own(entry):
                if cachedir._device(inner) == device:
                    pending.append((inner, opens))
            elif opens and entry.is_file(follow_symlinks=False):
                files.append(entry)
        found.extend(Path(path) for path in cachedir.bundles_in(files))
    return sorted(found)


def _git(cwd: Path, *args: str) -> fleet_service._GitResult:
    return fleet_service._git(cwd, *args)


def _tracked_inside(checkout: Path, tagged: Path) -> bool:
    """Whether git tracks anything at or under ``tagged`` in ``checkout`` (true where it cannot
    say): tracked content is git's to judge, never a tag's (review of #58)."""
    try:
        listed = _git(checkout, "ls-files", "--", os.path.relpath(tagged, checkout))
    except fleet_service.FleetError:
        return True
    return listed.returncode != 0 or bool(listed.stdout.strip())


def _enclosing_checkout(path: Path, directory: Path) -> Path | None:
    """The nearest folder at or above ``path``, up to ``directory``, that is a checkout."""
    for here in (path, *path.parents):
        if _there(here / ".git"):
            return here
        if here == directory:
            return None
    return None


def _session_cache(tagged: Path, directory: Path) -> bool:
    """Whether ``tagged`` is a cache tidy may free in the session ``directory`` (asked at the plan
    and again just before, review of #58 M-d): tagged, holding no repository and crossing no
    mount (``cachedir.is_cache``); not the session's own folder, nor one of its top folders (a
    scratchpad), nor a checkout's root, whose tags authorise nothing; and tracking nothing in
    the checkout it lies in."""
    if tagged == directory or tagged.parent == directory or _there(tagged / ".git"):
        return False
    if not cachedir.is_cache(tagged) or not cachedir.same_filesystem(tagged, directory):
        return False
    checkout = _enclosing_checkout(tagged.parent, directory)
    return checkout is None or not _tracked_inside(checkout, tagged)


def _session_caches(directory: Path, result: Plan, going: Iterable[Path] = ()) -> list[Path]:
    """The caches in a session ``directory`` (:func:`_session_cache`), outermost, found through
    every folder but a bare repository and a mount, checkouts included: their ignored or
    untracked build output is most of the space (the brief). Ignored roots are said. Not walked
    into: a tree in ``going``, which takes its caches with it (:func:`_session_checkouts`)."""
    skip = frozenset(going)
    found: list[Path] = []
    unread: list[Path] = []
    pending = [directory]
    device = cachedir._device(directory)
    if device is None:
        return []
    while pending:
        here = pending.pop()
        top = here == directory or here.parent == directory or _there(here / ".git")
        if top and cachedir.is_cache_dir(here):
            result.ignored.append(here)
        elif _session_cache(here, directory):
            found.append(here)
            continue
        elif _kept_unread(here, unread):
            unread.append(here)
            size = cachedir.allocated_bytes(here) if result.size_kept else None
            result.kept.append(Kept(SESSION_CACHE, here, UNSEEN_THROUGH, size))
        if here in skip or cachedir._is_bare_repository(here):
            continue  # a tree that goes whole (it has a .git: none of the above but its tag)
        for inner in _subdirs(here):
            if cachedir._device(inner) != device:
                continue  # a mount (or unreadable): not walked, not freed (review of #58, M3)
            pending.append(inner)
    return sorted(found)


def _kept_unread(tagged: Path, named: list[Path]) -> bool:
    """Whether a tagged folder stays only for what tidy cannot read or a mount in it (tester
    #3875 (d)): no repository in it to name, so it is named itself, the outermost only."""
    if not cachedir.is_cache_dir(tagged) or any(tagged.is_relative_to(at) for at in named):
        return False
    return cachedir.holds_repository(tagged) and not _repositories(tagged)


_GITFILE_MAX = 4096
"""The most of a ``.git`` file tidy reads: git's own is one ``gitdir:`` line."""


def _gitfile_line(path: Path, prefix: str = "") -> Path | None:
    """The path a small git file names on its first line after ``prefix`` (a worktree's
    ``.git``: ``gitdir: <path>``; its own git directory's ``gitdir``: ``<path>``), resolved,
    a relative one from the file's folder; ``None`` for a link, a folder, a file too long or
    unreadable, or another first line."""
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _GITFILE_MAX:
            return None
        line = path.read_bytes().decode("utf-8").partition("\n")[0].rstrip("\r")
    except (OSError, UnicodeDecodeError):
        return None
    if not line.startswith(prefix) or line == prefix:
        return None
    named = Path(line.removeprefix(prefix))
    return _real(named if named.is_absolute() else path.parent / named)


def _own_git_dir(tree: Path) -> Path | str:
    """The git directory ``tree``'s ``.git`` FILE names, read from the file alone, when it is a
    linked worktree's: ``<main>/.git/worktrees/<name>``, the only place git keeps one. Else why
    ``tree`` is kept: :data:`NEVER_A_REPOSITORY` for a STANDALONE repository (no ``.git`` of its
    own: a bare repository or a bundle; or a ``.git`` that is a folder, or a link, never
    followed); :data:`NOT_A_WORKTREE` for a ``.git`` file that names no such place (a
    submodule's, under ``modules``; a hand-made one; one that cannot be read)."""
    dot = tree / ".git"
    try:
        info = os.lstat(dot)
    except OSError:
        return NEVER_A_REPOSITORY
    if not stat.S_ISREG(info.st_mode):
        return NEVER_A_REPOSITORY
    own = _gitfile_line(dot, "gitdir: ")
    if own is None or own.parent.name != "worktrees" or own.parent.parent.name != ".git":
        return NOT_A_WORKTREE
    return own


@dataclass(frozen=True)
class _Linked:
    """A session's LINKED worktree (:func:`_linked_worktree`): the main repository that lists
    it, where ``git worktree remove`` runs, and whose branches reap's rule judges it by."""

    main: Path
    own: Path
    """Its own git directory there, ``<main>/.git/worktrees/<name>``."""
    caches: tuple[Path, ...] = ()
    """Its untracked ``CACHEDIR.TAG`` output, as the plan found it: freed just before git
    removes the tree, those alone (``fleet._remove_untracked_caches``)."""


@dataclass(frozen=True)
class _Listed:
    path: Path
    locked: bool


def _worktrees_of(main: Path) -> list[_Listed] | None:
    """The worktrees ``git worktree list --porcelain`` in ``main`` lists, the main one first;
    ``None`` when git would not list them. ``main`` is asked whether it is a repository by
    the same call: git asked in a folder that is not one answers for the one above it, whose
    own path then heads the list."""
    listed = _git(main, "worktree", "list", "--porcelain")
    if listed.returncode != 0:
        return None
    found: list[_Listed] = []
    for line in listed.stdout.splitlines():
        if line.startswith("worktree "):
            found.append(_Listed(Path(line.removeprefix("worktree ")), locked=False))
        elif found and (line == "locked" or line.startswith("locked ")):
            found[-1] = replace(found[-1], locked=True)
    return found


def _linked_worktree(tree: Path, directory: Path) -> _Linked | str:
    """How a repository found in the session ``directory`` is judged (the owner's middle rule,
    hub #4443): a :class:`_Linked` worktree, for reap's rule; else why it is kept.

    LINKED: its ``.git`` is a FILE (:func:`_own_git_dir`) naming ``<main>/.git/worktrees/<name>``,
    whose own ``gitdir`` names that ``.git`` back, as git keeps the two; ``<main>/.git`` is a
    folder, not a link; and git, asked in ``<main>``, lists ``<main>`` first and ``tree`` among
    its worktrees, unlocked. A STANDALONE repository, and the session's own folder (which goes
    whole or not at all, after :data:`EVIDENCE_TTL`), are :data:`NEVER_A_REPOSITORY`."""
    own = NEVER_A_REPOSITORY if tree == directory else _own_git_dir(tree)
    if isinstance(own, str):
        return own
    main = own.parent.parent.parent
    try:
        info = os.lstat(main / ".git")
    except FileNotFoundError:
        return MAIN_GONE
    except OSError:
        return NOT_A_WORKTREE
    if not stat.S_ISDIR(info.st_mode) or _gitfile_line(own / "gitdir") != _real(tree / ".git"):
        return NOT_A_WORKTREE
    listed = _worktrees_of(main)
    if not listed or _real(listed[0].path) != main:
        return NOT_A_WORKTREE
    here = _real(tree)
    mine = [entry for entry in listed[1:] if _real(entry.path) == here]
    if not mine:
        return NOT_A_WORKTREE
    if mine[0].locked:
        return WORKTREE_LOCKED
    return _Linked(main, own)


def _why_linked_kept(main: Path, tree: Path) -> str | None:
    """Reap's own rule, asked of ``tree`` against its main repository: ``fleet._why_kept`` with
    the branch reap judges by there (``fleet._default_branch``), never a copy of either."""
    return fleet_service._why_kept(main, tree, fleet_service._default_branch(main))


def _free_linked(tree: Path, linked: _Linked, roots: Roots) -> Callable[[_Question], str | None]:
    """Remove the linked worktree ``tree`` as reap removes an ended agent's: still a worktree of
    its main (its ``.git`` file read again), still in rlx's roots and no link, and reap's rule
    asked again; then the untracked caches the plan listed in it (reap's own
    ``fleet._remove_untracked_caches``, which ``git worktree remove`` would refuse), reap's rule
    once more, and ``git worktree remove`` in the main, never forced. That removes this tree's
    entry in the main, and no other's:
    no ``git worktree prune``, which would drop every other worktree's entry whose folder is
    away, in a main that may be any repository (review of #76, MINOR 3). A refusal is said in
    git's words, with the caches that went before it (NIT); nothing here deletes the tree.
    Whether its session is still over (:func:`_guarded`) is asked after reap's rule each time."""
    main = linked.main

    def run(still: _Question) -> str | None:
        if _own_git_dir(tree) != linked.own:
            return f"skipped: it is no longer a worktree of {main}"
        if os.path.islink(tree) or not roots.allows(tree):
            raise Refused(f"{tree} is outside rlx's own folders")
        why = _why_linked_kept(main, tree) or still()
        if why is not None:
            return why
        freed = fleet_service._remove_untracked_caches(tree, linked.caches, roots.allows)
        why = _why_linked_kept(main, tree) or still()
        if why is not None:
            return why + _caches_said(tree, freed)
        removal = _git(main, "worktree", "remove", str(tree))
        if removal.returncode == 0:
            return None
        refused = removal.stderr.strip() or "no reason"
        return f"git worktree remove refused: {refused}{_caches_said(tree, freed)}"

    return run


def _caches_said(tree: Path, freed: list[Path]) -> str:
    """The untracked build output that went from a tree that then stayed, said after why it
    stayed: freed, though not the item the plan listed (review of #76, NIT)."""
    if not freed:
        return ""
    names = ", ".join(sorted(os.path.relpath(path, tree) for path in freed))
    return f"; its build output went first: {names}"


def _session_checkouts(
    directory: Path,
    session_id: str,
    repositories: list[Path],
    result: Plan,
    board: str | None,
    copies: _Copies,
) -> list[Path]:
    """Each of a session's ``repositories`` kept, with why and its size, or planned to go whole:
    a linked worktree reap's rule keeps nothing in (:func:`_free_linked`); and its plain
    ``copies``, which stay as long as its folder does. The trees that go, whose caches go with
    them, never listed apart."""
    going: list[Path] = []
    for repository in repositories:
        cachedir.in_time()  # no tree's git steps start past a budgeted look's deadline
        judged = (
            EMPTIED
            if copies.emptied(repository)
            else _session_checkout_kept(repository, directory, result.roots)
        )
        if isinstance(judged, _Linked):
            going.append(repository)
            item = Item(SESSION_CHECKOUT, repository, cachedir.allocated_bytes(repository), board)
            run = _free_linked(repository, judged, result.roots)
            result.add([item], _guarded(session_id, directory, repository, result.roots, run))
            continue
        size = cachedir.allocated_bytes(repository) if result.size_kept else None
        result.kept.append(Kept(SESSION_CHECKOUT, repository, judged, size))
    for copy in sorted(copies.found):
        size = cachedir.allocated_bytes(copy) if result.size_kept else None
        result.kept.append(Kept(SESSION_CHECKOUT, copy, PLAIN_COPY, size))
    return going


def _session_checkout_kept(repository: Path, directory: Path, roots: Roots) -> _Linked | str:
    """Why a session's ``repository`` is kept, or the worktree it is, judged by reap's rule
    and free to go (:func:`_linked_worktree`, :func:`_why_linked_kept`)."""
    try:
        found = _linked_worktree(repository, directory)
        if isinstance(found, str):
            return found
        if not roots.allows(repository):
            return f"{repository} is outside rlx's own folders"
        why = _why_linked_kept(found.main, repository)
        return (
            why if why is not None else replace(found, caches=tuple(_untracked_caches(repository)))
        )
    except fleet_service.FleetError as exc:
        return f"git could not be asked ({exc})"


def _one_session(
    directory: Path,
    session_id: str,
    ended_at: datetime,
    at: datetime,
    result: Plan,
    *,
    board: str | None = None,
) -> None:
    """An ENDED session (current evidence, no process, idle): its linked worktrees that reap's
    rule keeps nothing in go, through git (hub #4443); every other repository is kept and listed
    with its size and why (a standalone one always, manager #3585); its caches holding no
    repository go, but those in a tree that goes, which are the tree's; and once it ended
    :data:`EVIDENCE_TTL` ago, the whole directory, if it holds no repository at all. One that
    ended so long ago and stays is named with why.

    It is searched for bundles outside its caches, which opens every file in it, only where all
    else says it goes whole, and once: it can hold more than a million, and no other rule asks."""
    roots = result.roots
    copies = _Copies(roots.checkouts)
    repositories = _repositories(directory, bundles=False, copies=copies)
    if not repositories and at - ended_at >= EVIDENCE_TTL:
        stays = _unsettled(directory, at)
        if stays is None and _holds_one(directory, copies):
            repositories = _repositories(directory, copies=copies)  # a bundle, to be named
            stays = None if repositories else UNSEEN_THROUGH  # a mount too: no rule crosses one
        if stays is None and not repositories:
            whole = Item(SESSION_DIR, directory, cachedir.allocated_bytes(directory), board)

            def drop(still: _Question) -> str | None:
                copies = _Copies(roots.checkouts)
                if _holds_one(directory, copies):
                    return A_REPOSITORY_NOW
                if _unsettled(directory, _now()) is not None:
                    return "skipped: something in it moved this week"
                with store_session() as store:
                    checkouts = _with_projects_now(roots, store).checkouts
                if copies.one_is_listed(checkouts):
                    return A_REPOSITORY_NOW
                why = still()
                if why is None:
                    _remove(directory, roots, aside=True)
                return why

            if copies.found:
                result.copies[directory] = len(copies.found)
            result.add(
                [whole],
                _guarded(session_id, directory, directory, roots, drop, at_least=EVIDENCE_TTL),
                aside=True,
            )
            return
        if stays is not None:
            size = cachedir.allocated_bytes(directory) if result.size_kept else None
            result.kept.append(Kept(SESSION_DIR, directory, stays, size))
    going = _session_checkouts(directory, session_id, repositories, result, board, copies)
    for tagged in _session_caches(directory, result, going):
        item = Item(SESSION_CACHE, tagged, cachedir.allocated_bytes(tagged), board)

        def free(still: _Question, path: Path = tagged) -> str | None:
            if not _session_cache(path, directory):
                return "skipped: it is no longer a cache tidy may free"
            why = still()
            if why is None:
                _remove(path, roots)
            return why

        result.add([item], _guarded(session_id, directory, tagged, roots, free))


def _holds_one(directory: Path, copies: _Copies) -> bool:
    """Whether a session's ``directory`` holds what keeps it from going whole: a repository of
    git's that none of ``copies`` is, or of another system's."""
    return cachedir.holds_repository(directory, names_none=copies, marks=OTHER_REPOSITORIES)


MOVED_THIS_WEEK = "something in it changed in the last 7 days: it goes once nothing has"
"""Why a session's folder stays though the session has been over for longer."""


def _unsettled(directory: Path, at: datetime) -> str | None:
    """Why ``directory`` may not go whole yet: something anywhere under it moved within
    :data:`EVIDENCE_TTL`, or a part of it cannot be looked at (review of #58, M2); ``None`` when
    nothing did. A link-free walk of all of it, however many files it holds, that ends at the
    first thing that moved; asked at the plan and again just before the directory goes."""
    until = (at - EVIDENCE_TTL).timestamp()
    newest = cachedir.newest_mtime(directory, until=until)
    if newest is None:
        return UNSEEN_THROUGH
    return MOVED_THIS_WEEK if newest > until else None


_Question = Callable[[], str | None]
"""Asked right before a delete: why not, or ``None``."""


def _guarded(
    session_id: str,
    directory: Path,
    path: Path,
    roots: Roots,
    run: Callable[[_Question], str | None],
    *,
    at_least: timedelta = timedelta(0),
) -> _Question:
    """``run``, which deletes ``path``, the session's ``directory`` or a part of it, once the
    session is still as planned, every guard asked again (review of #58, M-d): no row took it up
    or works in it, no process names it, the evidence it ended stands (and is ``at_least`` old),
    and it wrote nothing since; and no project that came since the plan keeps it. Its directory's
    own times are not asked again: this run's deletes move them.

    ``run`` scans again before it acts, which can take minutes, and gets the same question to ask
    once more right before it deletes: an agent that comes back meanwhile writes nothing into its
    folder that a scan would see. The processes are read last, as a start has one before its row."""

    def still() -> str | None:
        now = _now()
        numbered = _is_numbered(directory)
        with store_session() as store:
            if numbered and _numbers(store).get(directory.name) != session_id:
                return "skipped: its number is no longer this session's alone"
            if _a_projects_now(path, roots, store):
                return f"skipped: {A_PROJECTS}"
            alive = _liveness(store, session_id, directory, _every_row(store), _command_lines())
        if alive.held or alive.running is not False or alive.ended_at is None:
            return "skipped: the session is no longer ended"
        if now - alive.ended_at < at_least:
            return "skipped: the session is no longer ended"
        if alive.wrote is not None and now - alive.wrote < (RESUMABLE if numbered else ENDED_IDLE):
            return "skipped: the session is no longer ended"
        if numbered and now - alive.ended_at < RESUMABLE:
            return "skipped: its agent can still be restarted"
        return None

    def checked() -> str | None:
        why = still()
        return why if why is not None else run(still)

    return checked


# --- 3. idle live coders' build output -------------------------------------------------------


def _idle_coder(
    store: ContextStore, project: ProjectInfo, row: FleetAgent, hours: float, at: datetime
) -> bool:
    """A live, unpaused coder whose board session has waited ``hours`` and holds no task in
    doing on its board (``row.board``): nothing it works on now needs its build output."""
    if row.ended_at is not None or row.paused_at is not None or row.role != "coder":
        return False
    if not row.session_id:
        return False
    session = store.get_session(row.session_id)
    if session is None or session.state != "waiting" or session.ended_at is not None:
        return False
    if at - session.last_seen_at < timedelta(hours=hours):
        return False
    doing = store.team_tasks(row.board or project.id, status="doing")
    return not any(task.claimed_by == row.session_id for task in doing)


def _idle_build_output(
    store: ContextStore,
    project: ProjectInfo,
    rows: list[FleetAgent],
    config: TidySettings,
    at: datetime,
    result: Plan,
) -> None:
    roots = result.roots
    for row in rows:
        cachedir.in_time()
        if not _idle_coder(store, project, row, config.idle_build_hours, at):
            continue
        placed = fleet_service.resolve_place(row)
        if not isinstance(placed, fleet_service.Placed):
            continue
        tree = fleet_service._in_its_recorded_tree(placed).cwd
        if not roots.allows(tree):
            continue  # the project's own checkout, or a tree outside the fleet's folder
        if cachedir.is_cache_dir(tree):
            result.ignored.append(tree)
        for tagged in _build_output(tree):
            item = Item(
                IDLE_BUILD_CACHE, tagged, cachedir.allocated_bytes(tagged), row.board or project.id
            )
            result.add(
                [item], _while_idle(project, row, config.idle_build_hours, tree, tagged, roots)
            )


def _build_output(tree: Path) -> list[Path]:
    """The caches STRICTLY inside ``tree`` (never its root, nor one holding a repository or
    crossing a mount), none of them an environment, inside one or holding one at any depth (a
    live agent runs its commands from it), and none that git tracks anything of."""
    return [
        tagged
        for tagged in cachedir.cache_dirs(tree, skip=cachedir.is_environment)
        if _idle_output(tree, tagged)
    ]


def _idle_output(tree: Path, tagged: Path) -> bool:
    """:func:`_build_output`'s test for one cache, asked again just before it goes (M-d)."""
    return (
        tagged != tree
        and cachedir.is_cache(tagged)
        and cachedir.same_filesystem(tagged, tree)
        and not cachedir.holds_environment(tagged)
        and not _tracked_inside(tree, tagged)
    )


def _while_idle(
    project: ProjectInfo, row: FleetAgent, hours: float, tree: Path, tagged: Path, roots: Roots
) -> Callable[[], str | None]:
    def run() -> str | None:
        with store_session() as store:
            now_row = store.get_fleet_agent(row.id)
            idle = now_row is not None and _idle_coder(store, project, now_row, hours, _now())
        if not idle:
            return "skipped: the coder is no longer idle"
        if not _idle_output(tree, tagged):
            return "skipped: it is no longer build output tidy may free"
        _remove(tagged, roots)
        return None

    return run


# --- 4. stale home-migration locks ------------------------------------------------------------


def _system_temp_dirs() -> list[Path]:
    """The system's temp directories, whatever this process's ``TMPDIR`` says (each fleet agent
    has its own): on macOS its per-user one AND ``/tmp``, where the disk-tidy brief found
    these locks too (a mover run with ``TMPDIR`` unset, or set to ``/tmp``, leaves its lock
    there; the validator's F12); else the platform's default. Only the lock names are looked
    for in either (:data:`LOCK_NAME`), and only a stale and free one goes."""
    if sys.platform == "darwin":
        try:
            found = os.confstr(_DARWIN_USER_TEMP_DIR)
        except (AttributeError, OSError, ValueError):
            found = None
        shared = Path("/tmp")
        if not found or os.path.realpath(found) == os.path.realpath(shared):
            return [shared]
        return [Path(found), shared]
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        return [Path(local) / "Temp"] if local else []
    return [Path("/tmp")]


def _stale_locks(at: datetime, result: Plan) -> None:
    for directory in _system_temp_dirs():
        try:
            with os.scandir(directory) as listing:
                names = [entry.name for entry in listing if LOCK_NAME.fullmatch(entry.name)]
        except OSError:
            continue
        for name in sorted(names):
            path = directory / name
            if not _stale_lock(path, at):
                continue
            item = Item(MIGRATION_LOCK, path, cachedir.allocated_bytes(path))
            result.add([item], _free_lock(path, result.roots))


def _stale_lock(path: Path, at: datetime) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if not stat.S_ISREG(info.st_mode):
        return False
    if hasattr(os, "getuid") and info.st_uid != os.getuid():
        return False  # another user's: never ours to judge
    return at - datetime.fromtimestamp(info.st_mtime, UTC) >= LOCK_AGE


def _free_lock(path: Path, roots: Roots) -> Callable[[], str | None]:
    def run() -> str | None:
        if not _stale_lock(path, _now()):
            return "skipped: the lock changed"
        try:
            fd = locking.open_lock_file(path, mode=0o600, create=False)
        except OSError:
            return "skipped: the lock is gone"
        try:
            with locking.held(fd, wait_s=0):
                # The file locked is the one unlinked: a lock made anew at the name meanwhile
                # is another mover's (review of #58, the lock inode race).
                if os.fstat(fd).st_ino != os.lstat(path).st_ino:
                    return "skipped: the lock was made anew"
                _remove(path, roots)
        except TimeoutError:
            return "skipped: a move holds it"
        finally:
            os.close(fd)
        return None

    return run


# --- persona copies left behind (rule 7, SL-1) -----------------------------------------------


def _staging_folders() -> list[Path]:
    """Where a persona copy is staged: the personas folder (an import, the move of a project's
    personas), its ``.drafts`` (an engine's draft) and their ``retry`` (a draft drafted again):
    ``services.personas.DRAFTS_DIR`` and ``_RETRY_DIR``. An export's staging folder is in the
    folder it was pointed at, which is the person's, never tidy's."""
    user = paths.personas_dir()
    return [user, user / ".drafts", user / ".drafts" / "retry"]


def _left_staging(at: datetime, result: Plan) -> None:
    """Rule 7: each staging folder left in :attr:`Roots.personas` (:func:`_left_behind`), freed
    whole through :func:`_remove`, or kept when it holds a repository (:data:`STAGING_KEPT`). It
    counts to no board, as a lock does."""
    for folder in sorted(result.roots.personas):
        try:
            with os.scandir(folder) as listing:
                names = [entry.name for entry in listing if STAGING_NAME.fullmatch(entry.name)]
        except OSError:
            continue
        for name in sorted(names):
            path = folder / name
            if not _left_behind(path, at):
                continue
            if cachedir.holds_repository(path):
                size = cachedir.allocated_bytes(path) if result.size_kept else None
                result.kept.append(Kept(PERSONA_STAGING, path, STAGING_KEPT, size))
                continue
            item = Item(PERSONA_STAGING, path, cachedir.allocated_bytes(path))
            result.add([item], _free_staging(path, result.roots))


def _left_behind(path: Path, at: datetime) -> bool:
    """Whether the staging folder ``path`` was left: a folder, no link, this user's, with nothing
    in it or of it moved for :data:`STAGING_AGE` (its own time and its entries')."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if not stat.S_ISDIR(info.st_mode):
        return False
    if hasattr(os, "getuid") and info.st_uid != os.getuid():
        return False  # another user's: never ours to judge
    moved = _last_moved(path)
    return moved is not None and at - moved >= STAGING_AGE


def _free_staging(path: Path, roots: Roots) -> Callable[[], str | None]:
    """Asked again just before: still left behind (:func:`_left_behind`), and still no
    repository in it."""

    def run() -> str | None:
        if not _left_behind(path, _now()):
            return "skipped: the copy moved"
        if cachedir.holds_repository(path):
            return "skipped: a repository is there now"
        _remove(path, roots)
        return None

    return run


# --- 8. ended sessions' message folders -----------------------------------------------------


def _ended_message_folders(
    every: list[FleetAgent], commands: list[str] | None, at: datetime, result: Plan
) -> None:
    """Rule 8: each folder in :attr:`Roots.doors` whose session is over (:func:`_unused`)."""
    held = _sessions_in_use(every)
    for root in sorted(result.roots.doors):
        for path in _subdirs(root):
            if _unused(path, held, commands, at):
                item = Item(MESSAGE_FOLDER, path, cachedir.allocated_bytes(path))
                result.add([item], _free_message_folder(path, result.roots))


def _sessions_in_use(every: list[FleetAgent]) -> set[str] | None:
    """The agents' own ids of the sessions live and paused rows run, by their launch records;
    ``None`` where the record of one with a message door cannot be read."""
    doored = {each.id for each in registered() if each.message_door is not None}
    found: set[str] = set()
    for row in every:
        if not _held_by([row]):
            continue
        record = launch_seal.read(row.id)
        if isinstance(record, str):
            if row.agent in doored:
                return None
        elif record.session is not None and record.session.native_id:
            found.add(record.session.native_id)
    return found


def _unused(path: Path, held: set[str] | None, commands: list[str] | None, at: datetime) -> bool:
    session = launch_seal.native_id(path.name)
    if session is None or held is None or session in held:
        return False
    if _named_running(session, commands) is not False:
        return False
    moved = _last_moved(path)
    return moved is not None and at - moved >= ENDED_IDLE


def _free_message_folder(path: Path, roots: Roots) -> Callable[[], str | None]:
    """Asked again just before (:func:`_unused`)."""

    def run() -> str | None:
        with store_session() as store:
            held = _sessions_in_use(_every_row(store))
        if not _unused(path, held, _command_lines(), _now()):
            return "skipped: its session is in use again"
        _remove(path, roots)
        return None

    return run


# --- 5. ended agents' own temp directories (#57) -----------------------------------------


def _agent_tmpdirs(at: datetime, result: Plan) -> None:
    """Each directory ``agent_tmp.ended_dirs`` lists (its agent ended, by that module's rules):
    freed whole, with its owner record, through :func:`_remove`; kept, each repository in it
    named with its size, when it holds one (manager #3585), or when part of it cannot be looked
    through (``cachedir.holds_repository``: an unreadable folder, a mount). Each item counts to
    its agent's board (:func:`_tmpdir_boards`), for the periodic job's receipt (#59)."""
    boards = _tmpdir_boards()
    for directory in agent_tmp.ended_dirs(now=at):
        cachedir.in_time()  # a budgeted look (the Doctor's, #60) ends here once out of time
        repositories = _repositories(directory)
        for repository in repositories:
            result.kept.append(
                Kept(
                    AGENT_TMPDIR,
                    repository,
                    NEVER_A_REPOSITORY,
                    cachedir.allocated_bytes(repository) if result.size_kept else None,
                )
            )
        if repositories:
            continue
        if cachedir.holds_repository(directory):
            result.kept.append(Kept(AGENT_TMPDIR, directory, UNSEEN_THROUGH))
            continue
        owner = agent_tmp.owner_path(directory.name)
        board = boards.get(directory.name)
        items = [Item(AGENT_TMPDIR, directory, cachedir.allocated_bytes(directory), board)]
        if _there(owner):
            items.append(Item(AGENT_TMPDIR, owner, cachedir.allocated_bytes(owner), board))
        result.add(items, _free_agent_tmpdir(directory, owner, result.roots))


def _tmpdir_boards() -> dict[str, str]:
    """Each agent temp key's board: that of the newest fleet row carrying it (its board, or its
    project), as ``agent_tmp.ended_dirs`` reads the rows. A launch by hand's has none."""
    newest: dict[str, FleetAgent] = {}
    with store_session() as store:
        for row in store.fleet_label_heads():
            key = row.launch_spec.tmp_key if row.launch_spec is not None else None
            if key is not None and (key not in newest or row.created_at >= newest[key].created_at):
                newest[key] = row
    return {key: row.board or row.project_id for key, row in newest.items()}


def _free_agent_tmpdir(directory: Path, owner: Path, roots: Roots) -> Callable[[], str | None]:
    """Asked again just before (review of #58, M-d): its agent still ended, and still no
    repository in it; and, as that look opens every file, once more whether its agent came back,
    which takes its directory up again, or a project came to lie there. Then the directory, then
    its owner record, each through :func:`_remove`."""

    def run() -> str | None:
        if not agent_tmp.ended_dirs(only=directory):
            return AGENT_BACK
        if cachedir.holds_repository(directory):
            return A_REPOSITORY_NOW
        with store_session() as store:
            if _a_projects_now(directory, roots, store):
                return f"skipped: {A_PROJECTS}"
        if not agent_tmp.ended_dirs(only=directory):
            return AGENT_BACK
        _remove(directory, roots)
        if _there(owner):
            _remove(owner, roots)
        return None

    return run


# --- 6. ended pytest runs (A7, OA6 PR 3) -----------------------------------------------------


def _pytest_roots() -> list[Path]:
    """``pytest-of-<this user>`` in each system temp directory (:func:`_system_temp_dirs`, as
    rule 4 finds them, whatever this process's ``TMPDIR`` says), named as pytest names it
    (``getpass.getuser()``): each that is a folder, no link, and this user's, as pytest checks
    before it uses one. Another user's, or a folder by any other name, is never looked in.

    A system temp that is memory (``tmpfs``, a common Linux ``/tmp``) holds its runs in RAM, and
    they count against the disk limit all the same: telling it needs the mount table, which
    the standard library does not read, and a run freed there frees memory instead."""
    try:
        user = getpass.getuser()
    except (ImportError, KeyError, OSError):
        return []
    found: list[Path] = []
    for directory in _system_temp_dirs():
        root = directory / f"{PYTEST_ROOT_PREFIX}{user}"
        try:
            info = os.lstat(root)
        except OSError:
            continue
        if stat.S_ISDIR(info.st_mode) and _mine(info):
            found.append(root)
    return found


def _is_mine(path: Path) -> bool:
    try:
        return _mine(os.lstat(path))
    except OSError:
        return False


def _mine(info: os.stat_result) -> bool:
    """Whether this user owns what ``info`` describes. Native Windows has no uid: a folder in
    this user's own temp directory is this user's there."""
    return not hasattr(os, "getuid") or info.st_uid == os.getuid()


def _pytest_runs(at: datetime, result: Plan, sizes: dict[Path, int]) -> None:
    """Rule 6 (A7): each ended run in :attr:`Roots.runs` (:func:`_ended_runs`), freed whole
    through :func:`_remove`, re-checked just before (:func:`_free_run`). Only a periodic pass
    that began over its limit adds them, after its plan and its count, whose walk sized each
    run (``sizes``): no second walk. A run counts to no board, as a lock does."""
    for root in sorted(result.roots.runs):
        for run in _ended_runs(root, at):
            size = sizes[run] if run in sizes else cachedir.allocated_bytes(run)
            result.add([Item(PYTEST_RUN, run, size)], _free_run(run, result.roots))


def _ended_runs(root: Path, at: datetime) -> list[Path]:
    """The runs in ``root`` that rule 6 frees, oldest first: each ``pytest-<N>`` folder below
    pytest's own keep line (all but the newest :data:`PYTEST_KEEPS` by number, as pytest's
    ``cleanup_candidates`` reads them), that has ended (:func:`_run_ended`)."""
    try:
        with os.scandir(root) as listing:
            numbered = {
                int(found.group(1)): Path(entry.path)
                for entry in listing
                if (found := PYTEST_RUN_NAME.fullmatch(entry.name)) is not None
            }
    except OSError:
        return []
    line = max(numbered, default=0) - PYTEST_KEEPS
    below = [run for number, run in sorted(numbered.items()) if number <= line]
    return [run for run in below if _run_ended(run, at)]


def _run_ended(run: Path, at: datetime) -> bool:
    """Whether pytest's run in ``run`` has ended, on what this machine shows now, the same rule
    on macOS, Linux and Windows:

    - it is a folder, no link, and this user's (:func:`_mine`);
    - nothing at its top two levels moved for :data:`RUN_QUIET`: its own modification time and
      each of its entries' (a test's folder made, an xdist worker's, its lock made or removed),
      so a run is never taken in the instant between pytest making its folder and its lock;
    - and it holds no lock (:data:`PYTEST_LOCK`: pytest removes it as the run's session ends),
      or its lock names a process that runs no more (``procs.alive``: ``kill(pid, 0)`` on macOS
      and Linux; on Windows ``OpenProcess`` and its exit code, never a signal).

    A lock that cannot be read, names no pid, or is no file keeps the run; so does a pid that
    another process has taken since (pytest itself frees such a run, its lock three days old).
    pytest's ``tmp_path_retention_policy = "none"`` makes no lock: such a run, while it runs,
    is kept by the quiet time alone, as pytest's own cleanup keeps it by nothing. So is a run
    of a container that shares this ``/tmp`` and this uid in its own pid namespace: its lock's
    pid means nothing here, so it reads as ended (or, by chance, alive), and such a run quiet
    for ten minutes at its top two levels while a test still runs could go over the limit."""
    try:
        info = os.lstat(run)
    except OSError:
        return False
    if not stat.S_ISDIR(info.st_mode) or not _mine(info):
        return False
    moved = _last_moved(run)
    if moved is None or at - moved < RUN_QUIET:
        return False  # moved lately, or after ``at`` (a clock set back): kept
    lock = run / PYTEST_LOCK
    try:
        held = os.lstat(lock)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    if not stat.S_ISREG(held.st_mode):
        return False
    pid = _lock_pid(lock)
    return pid is not None and not procs.alive(pid)


_LOCK_READ = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
"""How a run's lock is read: never blocking, never through a link."""


def _lock_pid(lock: Path) -> int | None:
    """The pid a run's lock names (pytest writes it, digits alone); ``None`` where it names none,
    or cannot be read."""
    try:
        fd = os.open(lock, _LOCK_READ)
    except OSError:
        return None
    try:
        text = os.read(fd, 32).strip()
    except OSError:
        return None
    finally:
        os.close(fd)
    return int(text) if text.isdigit() and int(text) > 0 else None


def _free_run(run: Path, roots: Roots) -> Callable[[], str | None]:
    """Asked again just before: the run still ended (:func:`_run_ended`). No new run starts in
    it: pytest numbers each one past the newest there."""

    def free() -> str | None:
        if not _run_ended(run, _now()):
            return "skipped: the run is no longer ended"
        _remove(run, roots)
        return None

    return free


# --- the periodic job (#59) ---------------------------------------------------------------
#
# ``aisquare watch`` runs it from its tick; 0.10.3's rlxd scheduler is to carry the same job
# with the same setting (``[tidy] every_minutes``). Everything that makes it periodic is here,
# not in the watcher: when it is due, the one-at-a-time lock, the stamp, the receipt.

RECEIPT_BYTES = 10**9
"""What a pass must free before it says so on a board: 1 GB (the owner's brief). A pass that
could not free a path the pass before it freed or did not try says so whatever it freed
(:attr:`PassReport.failed_anew`): a failed delete is said once, on a board too."""
PASS_LOCK_PREFIX = "rlx-tidy-"
"""The pass lock's name before the user id: ``rlx-tidy-<uid>.lock`` in the system temp dir."""


def size_text(count: int) -> str:
    """``count`` bytes as a person reads a disk: decimal units, one decimal place past KB."""
    value = float(count)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1000:
            return f"{value:.0f} {unit}" if unit in ("B", "KB") else f"{value:.1f} {unit}"
        value /= 1000
    return f"{value:.1f} TB"


@dataclass(frozen=True)
class PassReport:
    """What one periodic pass did, as its stamp and ``watch --json`` say it."""

    at: datetime
    freed_bytes: int
    freed: dict[str, int]
    """How many paths each rule freed (:data:`RULES`), the rules that freed none left out."""
    not_freed: int
    kept: int
    receipt: str | None = None
    """The line said on a board: only for a pass that freed :data:`RECEIPT_BYTES` or more, or
    could not free a path anew (:attr:`failed_anew`)."""
    board: str | None = None
    """The board it was said on: the one most of the freed bytes count to."""
    stamp_error: str | None = None
    """Why its stamp could not be written, when it could not (reviewer #3894, MINOR 1): the
    pass ran, and whoever runs the job keeps its time in memory instead (:func:`is_due`)."""
    early: bool = False
    """Started by the size, before its time (OA6, :func:`_early`)."""
    left: int = 0
    """Paths its stop line left for a later pass (:attr:`Report.left`)."""
    failed_anew: int = 0
    """Paths it could not free that the pass before it freed or did not try: what is said of
    a failed delete, once (:func:`receipt_text`)."""
    limit: int | None = None
    """The limit read when it began, where it began or ended over it (OA6); else ``None``."""
    began: int | None = None
    """rlx's folders when it began, by its walk, where :attr:`limit` is set."""
    ended: int | None = None
    """rlx's folders when it ended: :attr:`began`, less what it freed (no second walk)."""
    held: int | None = None
    """Where it ended over its limit: what rlx frees none of by itself (OA6's class B)."""
    asked: str | None = None
    """The manager it asked about :attr:`held`, by its label: only in the pass that asked."""

    def as_json(self) -> dict[str, Any]:
        return {
            "at": self.at.isoformat(timespec="seconds"),
            "freed_bytes": self.freed_bytes,
            "freed": dict(self.freed),
            "not_freed": self.not_freed,
            "kept": self.kept,
            "receipt": self.receipt,
            "board": self.board,
            "stamp_error": self.stamp_error,
            "early": self.early,
            "left": self.left,
            "limit_bytes": self.limit,
            "began_bytes": self.began,
            "ended_bytes": self.ended,
            "held_bytes": self.held,
            "asked": self.asked,
        }


def stamp_path() -> Path:
    """This home's record of its last pass: when (the cadence's clock) and what it did."""
    return paths.watch_dir() / "tidy.json"


_STAMP_READ = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
"""How the stamp is opened: never blocking, so a FIFO at its path is never waited on (tester
#3875 (a): the tick hung opening one); it is no file, so it is unreadable, and due."""


def read_stamp() -> dict[str, Any]:
    """The stamp's record, or ``{}`` where there is none, or none that can be read: anything
    but a regular file (a FIFO, a folder), a torn or unreadable one. ``{}`` is due."""
    try:
        fd = os.open(stamp_path(), _STAMP_READ)
    except OSError:
        return {}
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return {}
        with open(fd, "rb", closefd=False) as opened:
            body = opened.read()
    except OSError:
        return {}
    finally:
        os.close(fd)
    try:
        data = json.loads(body.decode("utf-8"))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _last_pass_at(stamp: dict[str, Any], key: str = "last_pass_at") -> datetime | None:
    """When the last pass began, or with ``key`` ``"ended_at"`` when it ended."""
    try:
        found = datetime.fromisoformat(str(stamp[key]))
    except (KeyError, ValueError):
        return None
    return found if found.tzinfo is not None else None


def is_due(at: datetime, every_minutes: float, *, last_attempt: datetime | None = None) -> bool:
    """Whether a pass is due at ``at``: none yet in this home, or the last one began
    ``every_minutes`` ago or more (or, by a clock set back, after ``at``). ``last_attempt``:
    when the job's runner last ran one, kept in its memory, so a stamp that could not be
    written still spaces the passes (reviewer #3894, MINOR 1): due only when both say so."""
    for last in (_last_pass_at(read_stamp()), last_attempt):
        if last is not None and last <= at and at - last < timedelta(minutes=every_minutes):
            return False
    return True


def pass_due(at: datetime, *, last_attempt: datetime | None = None) -> bool:
    """Whether the periodic job has a pass to run at ``at`` (:func:`periodic_pass` asks it all
    again, under its lock): ``[tidy] every_minutes`` is on, and the last pass began that long
    ago, or rlx's folders crossed their limit since by the tick's estimate (OA6, :func:`_early`).
    On native Windows too, where the pass reads the size and frees nothing (OA6,
    :data:`DELETES`). Reads the config and the stamp, and for the estimate the store's roots
    and the free space: never a walk. A caller asks it each tick to decide whether to start a
    pass off its own thread."""
    settings = _settings()
    return settings.every_minutes > 0 and _due(at, settings, last_attempt)


def _due(at: datetime, settings: TidySettings, last_attempt: datetime | None) -> bool:
    every = settings.every_minutes
    return is_due(at, every, last_attempt=last_attempt) or _early(at, settings, last_attempt)


def pass_lock() -> Path | None:
    """``rlx-tidy-<uid>.lock`` in the system temp dir, found the way rule 4 finds it, whatever
    this process's ``TMPDIR`` says: one pass at a time on the machine, every home's watcher
    alike. ``None`` where there is no such dir."""
    found = _system_temp_dirs()
    if not found:
        return None
    uid = os.getuid() if hasattr(os, "getuid") else 0
    return found[0] / f"{PASS_LOCK_PREFIX}{uid}.lock"


_numbered = _Numbered("list")
"""What this process's passes found in numbered folders (:class:`_Numbered`)."""
_read_before = cachedir.ReadBefore()
"""The files this process's passes have found to be no bundles (``cachedir.ReadBefore``)."""


def periodic_pass(
    now: datetime | None = None, *, last_attempt: datetime | None = None
) -> PassReport | None:
    """Tidy's periodic job: once due (:func:`is_due`, ``[tidy] every_minutes``; ``0`` is off),
    and while no other pass on the machine holds :func:`pass_lock` (one that does is waited
    for not at all: the pass stays due), the same rules as ``rlx tidy``, :func:`plan` then
    :func:`apply`. Its stamp is written under the lock, whether the pass finished or raised,
    so a pass that keeps failing is tried once per interval, never every tick. Quiet: it wakes
    and nudges no one; a pass that freed :data:`RECEIPT_BYTES` or more, or could not free a path
    anew, says so in one line on one board (:func:`_say_it`). ``None``: not due, off, another
    pass is running, or a move of the home is (:func:`a_home_move_runs`).

    OA6, under the same lock: after the plan, rlx's folders are counted in full (or the last
    count kept where it holds, :func:`_begin`). A pass that begins over its limit frees what
    its rules allow, and the ended pytest runs rule 6 adds then alone (:func:`_pytest_runs`),
    largest first, down to its stop line (:func:`apply`'s ``down_to``); one that ends over it
    asks the project's manager about the rest (:func:`_after`). The count, less
    what was freed, goes in the stamp. A pass begins early when the tick's estimate crosses the
    limit (:func:`_early`). On native Windows, where tidy deletes nothing (:data:`DELETES`), the
    pass is the same up to its count, and then frees nothing (:func:`apply` reports each item
    its plan holds) and asks no one: the stamp has the size, the free space and the limit.

    ``last_attempt``: when the caller last ran a pass (:func:`is_due`). A pass whose stamp could
    not be written is still returned, with :attr:`PassReport.stamp_error`: it ran. One ended
    mid-delete (its process killed) wrote no stamp, so the next is due, and frees what is left
    (``cachedir.remove_dir`` deletes a cache's tag last). It is long, the backlog's first pass
    most of all: a caller that must not wait (the watcher's tick) runs it on a thread of its
    own."""
    settings = _settings()
    every = settings.every_minutes
    if every <= 0:
        return None
    at, started = now or _now(), time.monotonic()
    if not _due(at, settings, last_attempt):
        return None
    lock = pass_lock()
    if lock is None:
        return None
    stamp = read_stamp()
    # A failed pass keeps the last full count (OA6), so the next one may still skip its walk,
    # and the last ask, so the day between two asks is still kept.
    keys = ("count", "ask", LISTED_FROM)
    kept: dict[str, Any] = {key: stamp[key] for key in keys if key in stamp}
    if last_count(stamp) is None:
        kept.pop("count", None)
    failed = {"last_pass_at": at.isoformat(timespec="seconds"), "failed": True, **kept}
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(locking.holding(lock, wait_s=0, mode=0o600))
        except TimeoutError:
            return None  # another pass runs now; this one stays due
        except OSError:
            # No lock to be had (the temp dir unwritable): said once per interval, not per tick.
            _write_failed_stamp(failed)
            raise
        # Whatever raises once the lock is held writes the stamp, the looks before the plan too
        # (tester #3875 (c)): a pass that cannot be asked is tried once per interval.
        try:
            if not _due(at, settings, last_attempt):
                return None  # one ran between the first look and the lock
            early = not is_due(at, every, last_attempt=last_attempt)
            if a_home_move_runs():
                return None  # never during a move of the home: it stays due (manager #3815)
            _read_before.begin()
            _numbered.stage = _listing_stage(stamp, at) if DELETES else "free"
            token = _NUMBERED.set(_numbered)
            try:
                with cachedir.remembering(_read_before):  # the plan alone: a delete reads afresh
                    made = plan(now=at, size_kept=False)
            finally:
                _NUMBERED.reset(token)
            unlisted = None
            try:
                begins = _list_a_day_ahead(at, made)
            except OSError as exc:  # a full disk: none of them goes, and the rest does (#1080)
                begins, unlisted = None, f"{type(exc).__name__}: {exc}"
            if begins is not None:
                failed[LISTED_FROM] = stamp[LISTED_FROM] = begins
            began = _begin(at, made.roots, stamp)  # OA6: under the lock, one walk at a time
            if began.over:
                _pytest_runs(at, made, dict(began.sizes))  # A7: only while over the limit
            done = apply(made, down_to=(began.total, began.stop) if began.over else None)
        except BaseException:
            _write_failed_stamp(failed)
            raise
        failing = [{"path": str(item.path), "why": why} for item, why in done.failed]
        report = replace(
            _pass_report(at, done),
            early=early,
            failed_anew=len(_anew(failing, stamp.get("not_freed_paths"))),
        )
        said, ended = _after(at, made, done, began, stamp)
        report = replace(report, **ended)
        try:
            _write_stamp(
                {
                    "last_pass_at": at.isoformat(timespec="seconds"),
                    "ended_at": (at + timedelta(seconds=time.monotonic() - started)).isoformat(
                        timespec="seconds"
                    ),
                    **_totals(report),
                    **said,
                    **({LISTED_FROM: stamp[LISTED_FROM]} if LISTED_FROM in stamp else {}),
                    **({"unlisted": unlisted} if unlisted is not None else {}),
                    "not_freed_paths": failing,
                    **({"early": True} if early else {}),
                }
            )
        except OSError as exc:  # the pass ran: said so, never as a failed pass (MINOR 1)
            report = replace(report, stamp_error=f"{type(exc).__name__}: {exc}")
    if report.freed_bytes < RECEIPT_BYTES and not report.failed_anew:
        return report
    return _say_it(report, done)


def _anew(failing: list[dict[str, str]], before: Any) -> list[dict[str, str]]:
    """Of the paths a pass could not free, those the pass before it did not fail on too (its
    stamp's): a delete that keeps failing is said once (OA6), and named where a person looks
    (the Doctor's row, ``rlx tidy``), never again on a board."""
    known = (
        {str(entry.get("path")) for entry in before if isinstance(entry, dict)}
        if isinstance(before, list)
        else set()
    )
    return [entry for entry in failing if entry["path"] not in known]


def _totals(report: PassReport) -> dict[str, Any]:
    found = report.as_json()
    keys = ("freed_bytes", "freed", "not_freed", "kept", "left")
    return {key: found[key] for key in keys}


def _write_failed_stamp(data: dict[str, Any]) -> None:
    """A failed pass's stamp, if it can be written: what failed is what is said, never that
    the stamp could not be written too (the runner's memory spaces the passes then)."""
    with contextlib.suppress(OSError):
        _write_stamp(data)


def _write_stamp(data: dict[str, Any]) -> None:
    """The stamp written whole (a temp file replaced into place, in its own folder): a reader
    never sees half of one. Whatever is at its path that is not a file (a folder, a link) is
    renamed aside first, never deleted, or no replace could go over it and every tick would be
    due (manager #3815: a torn or unreadable stamp is due, and is written again)."""
    path = stamp_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        mode = None
    if mode is not None and not stat.S_ISREG(mode):
        aside = _now().strftime("%Y%m%dT%H%M%S%fZ")
        os.rename(path, path.with_name(f"{path.name}.unreadable-{aside}"))
    # Never the old file's mode: one that could not be read (mode 000) would be written as
    # unreadable again, and every tick would find a pass due.
    atomic.write_replacing(path, json.dumps(data), durable=False, keep_mode=False)


def a_home_move_runs() -> bool:
    """Whether H2's move of this home is under way (manager #3815): its journal is there and
    unfinished (``paths.unfinished_home_move``), or a move holds its lock, ``.rlx-home-move-
    <digest>.lock`` in the folder the move keeps it in. That file is removed as a move lets go
    (#62), so one that is there is taken at once to ask: held, a move runs; free, a crash left
    it, and nothing runs. Never a wait.

    What cannot be told fails closed, as an unreadable journal does (reviewer #3894, MINOR 2):
    a folder that cannot be listed, a lock that cannot be opened or asked, is taken for a move,
    and the pass waits. A folder that is not there holds no lock, and a lock gone between the
    listing and the open was let go."""
    from aisquare.services import home_migration

    if paths.unfinished_home_move() is not None:
        return True
    folder = _move_lock_folder()
    try:
        with os.scandir(folder) as listing:
            names = [
                entry.name
                for entry in listing
                if entry.name.startswith(home_migration.MOVE_LOCK_PREFIX)
                and entry.name.endswith(".lock")
            ]
    except FileNotFoundError:
        return False
    except OSError:
        return True
    for name in names:
        try:
            fd = locking.open_lock_file(folder / name, create=False)
        except FileNotFoundError:
            continue
        except OSError:
            return True
        try:
            locking.acquire(fd, wait_s=0)
        except (TimeoutError, OSError):
            return True
        else:
            with contextlib.suppress(OSError):
                locking.unlock(fd)
        finally:
            os.close(fd)
    return False


def _move_lock_folder() -> Path:
    """Where a move of this home keeps its lock (``home_migration.move_lock_path``): beside a
    home a variable names, by its real path; beside ``~/.aisquare`` for the default home."""
    from aisquare.services import home_migration

    named = paths.named_home()
    if named is not None and not home_migration._names_the_default_home():
        return Path(os.path.realpath(named)).parent
    return Path.home()


def _pass_report(at: datetime, done: Report) -> PassReport:
    freed = {rule: 0 for rule in RULES}
    for item in done.freed:
        freed[item.rule] += 1
    return PassReport(
        at=at,
        freed_bytes=done.bytes,
        freed={rule: n for rule, n in freed.items() if n},
        not_freed=len(done.not_freed),
        kept=len(done.kept),
        left=len(done.left),
    )


_RECEIPT_PARTS = (
    ((ENDED_WORKTREE, SESSION_CHECKOUT), "worktree", "worktrees"),
    ((SESSION_DIR, SESSION_CACHE), "session temp path", "session temp paths"),
    ((ENDED_WORKTREE_CACHE, IDLE_BUILD_CACHE), "build cache", "build caches"),
    ((MIGRATION_LOCK,), "lock", "locks"),
    ((PERSONA_STAGING,), "persona copy left behind", "persona copies left behind"),
    ((MESSAGE_FOLDER,), "message folder", "message folders"),
    ((AGENT_TMPDIR,), "agent temp path", "agent temp paths"),
    ((PYTEST_RUN,), "pytest run", "pytest runs"),
)


def receipt_text(report: PassReport) -> str:
    """``tidy freed 14.2 GB: 3 worktrees, 30 session temp paths, 8 build caches, 1 lock``: the
    pass's totals, never a path (a manager pays for every character in its context), and no
    command: a board line asq shows too names none (R13b, ``tests/test_shell_advice.py``).

    OA6 adds why, for a pass that began over its limit: ``. rlx's folders were over their
    25.0 GB limit; now 20.3 GB``, and what only such a pass frees (rule 6): ``4 pytest runs``;
    and the paths it could not free that the pass before it did not fail on too: ``. 2 paths
    could not be freed``, once (the Doctor's row names them). A pass that freed nothing says
    that alone: ``tidy could not free 1 path``."""
    parts = []
    for rules, one, many in _RECEIPT_PARTS:
        count = sum(report.freed.get(rule, 0) for rule in rules)
        if count:
            parts.append(f"{count} {one if count == 1 else many}")
    failed = report.failed_anew
    paths_ = f"{failed} {'path' if failed == 1 else 'paths'}"
    if report.freed_bytes or not failed:
        said = f"tidy freed {size_text(report.freed_bytes)}"
        said = f"{said}: {', '.join(parts)}" if parts else said
        tail = f". {paths_} could not be freed" if failed else ""
    else:
        said, tail = f"tidy could not free {paths_}", ""
    if report.limit is not None and report.began is not None and report.began > report.limit:
        now = size_text(report.ended if report.ended is not None else report.began)
        said += f". rlx's folders were over their {size_text(report.limit)} limit; now {now}"
    return said + tail


def receipt_board(done: Report) -> str | None:
    """The board most of what the pass freed counts to (each item's :attr:`Item.board`), the
    first by id on a tie; where none of it does (a pass said for a failed delete alone), the
    board most of what it could not free counts to. ``None`` when none of either counts to
    one."""
    for items in (done.freed, [item for item, _why in done.failed]):
        shares: dict[str, int] = {}
        for item in items:
            if item.board is not None:
                shares[item.board] = shares.get(item.board, 0) + item.bytes
        if shares:
            return min(shares, key=lambda board: (-shares[board], board))
    return None


def _say_it(report: PassReport, done: Report) -> PassReport:
    """The receipt, one plain ``note`` on one board (:func:`receipt_board`): never a
    ``result`` nor addressed to the manager, which would wake one (``team.wake_class``), and
    no nudge. Said nowhere when no board is the pass's, and never raised out of it."""
    said = replace(report, receipt=receipt_text(report))
    board = receipt_board(done)
    if board is None or not _say(board, said.receipt or ""):
        return said
    return replace(said, board=board)


def _say(board: str, text: str) -> bool:
    """One plain ``note`` on ``board``, which wakes no one; whether it was written. Never
    raised: a board that would not take its line costs the pass nothing."""
    from aisquare.core import orchestrator
    from aisquare.services import team as team_service

    try:
        if not orchestrator.team_enabled():
            return False
        with store_session() as store:
            team_service._emit(store, board, "note", text)
    except Exception:
        return False
    return True


# --- the Doctor's look at the disk (#60) -----------------------------------------------------

DISK_BUDGET_S = 2.0
"""How long the Doctor's disk row looks, at most (#60): what it had not measured by then, it
says as a lower bound ("at least")."""


@dataclass(frozen=True)
class DiskUse:
    """rlx's disk, as the Doctor's row says it (#60): what rlx's folders take, and what tidy
    would free. A size measured past the budget is a lower bound (``*_whole`` False)."""

    worktrees: int
    """Every project's ``.aisquare-worktrees``: the agents' checkouts."""
    build_caches: int
    """The build output (``CACHEDIR.TAG`` caches) inside those worktrees: part of them."""
    session_temp: int
    """The sessions' temp and the agents' own (#57's per-agent TMPDIR): tidy's temp roots."""
    use_whole: bool
    """Every size measured whole. The worktrees are measured first, then the temp roots in
    what is left of the budget: :attr:`trees_whole` says which of them the time ran out in."""
    would_free: int
    """What tidy would free: now, by a dry run; or nothing, from a fresh stamp, whose pass
    freed all it planned (one that left anything is not fresh, :func:`fresh_pass`)."""
    free_whole: bool
    as_of: datetime | None = None
    """The last pass's time, when ``would_free`` is its stamp's; ``None``: a dry run now."""
    freed_then: int = 0
    """What that pass freed."""
    unreadable: tuple[Path, ...] = ()
    """Roots that could not be listed: nothing in them was measured."""
    trees_whole: bool = True
    """The worktrees (and their build caches) measured whole: past them the time ran out in
    the temp roots, if anywhere."""
    as_of_said: str | None = None
    """When :attr:`as_of` was, as the row says it (:func:`pass_time_said`), against the look's
    own clock."""
    limit: int | None = None
    """The limit rlx's folders are read against (OA6, :func:`limit_bytes`); ``None``: none."""
    counted: int | None = None
    """The last full count (OA6, :func:`last_count`), said where this look ran out of time."""
    counted_said: str | None = None
    """When that count was, as the row says it (:func:`pass_time_said`)."""
    held_said: str | None = None
    """What the last pass did over the limit, and whom it asked about the rest (OA6,
    :func:`held_said`); ``None`` where it was under it."""
    failed_said: str | None = None
    """The paths the last pass could not free, named (OA6, :func:`failed_said`)."""
    pytest_runs: int = 0
    """pytest's runs in this user's ``pytest-of-<user>`` in the system temp (rule 6, A7):
    counted with rlx's folders, measured after the temp roots in what is left of the budget.
    0 where tidy deletes nothing (native Windows, :func:`_roots`): none is counted there."""

    @property
    def total(self) -> int:
        return self.worktrees + self.session_temp + self.pytest_runs


def pass_time_said(when: datetime, now: datetime) -> str:
    """When a pass began, on this machine's clock, against ``now``: ``at 12:19`` on today's
    local date, ``on Fri at 12:19`` within the six days before, ``on 21 Nov at 12:19`` before
    that. Never a bare clock time for another day: that is what read as tonight before #152
    (reviewer #4130), and a stamp stays fresh for twice ``every_minutes``, up to 14 days.

    A time past, said by tidy, whose pass it was. A reset time to come is ``format_reset``'s
    alone, as a distance and a clock; the Doctor's rows spell no clock of their own
    (``test_reset_formatter``)."""
    local = when.astimezone()
    days = (now.astimezone().date() - local.date()).days
    clock = f"at {local:%H:%M}"
    if days <= 0:
        return clock
    if days <= 6:
        return f"on {local:%a} {clock}"
    return f"on {local.day} {local:%b} {clock}"


@dataclass(frozen=True)
class _Fresh:
    at: datetime
    freed_bytes: int


def fresh_pass(at: datetime) -> _Fresh | None:
    """The last periodic pass, from its stamp, when it is fresh: it began within twice
    ``[tidy] every_minutes`` of ``at``, did not fail, and freed all it planned, so tidy would
    free nothing more as of then. ``None`` where the job is off (``0``), on native Windows (its
    pass frees nothing, :data:`DELETES`), or the stamp is stale, failed or torn, or its pass
    left anything (reviewer #4085, MINOR 2): what it left may be what its re-check declined (an
    agent back, a repository there now), which tidy would not free, so a dry run says what it
    would. Nor one from before sessions' scratch folders are freed (:func:`_listing_stage`): it
    planned none of what it listed, or could not list (DK1)."""
    if not DELETES:
        return None
    every = _settings().every_minutes
    if every <= 0:
        return None
    stamp = read_stamp()
    last = _last_pass_at(stamp)
    if last is None or stamp.get("failed") or last > at:
        return None
    if at - last >= timedelta(minutes=2 * every):
        return None
    begins = _last_pass_at(stamp, LISTED_FROM)
    if stamp.get("unlisted") or (begins is not None and last < begins):
        return None
    freed, left = stamp.get("freed_bytes"), stamp.get("not_freed")
    if type(freed) is not int or type(left) is not int or left:
        return None
    if stamp.get("left", 0) != 0:  # its stop line left some for later (OA6): a dry run says
        return None
    return _Fresh(at=last, freed_bytes=freed)


def disk_use(*, budget_s: float | None = None, now: datetime | None = None) -> DiskUse:
    """rlx's disk for the Doctor (#60), in ``budget_s`` at most. What tidy would free comes
    from the last pass's stamp while it is fresh (:func:`fresh_pass`), else from a dry run
    (:func:`plan`, never :func:`apply`); then the worktrees and the sessions' temp are sized
    in what is left of the budget. Past it every walk stops (``cachedir.walking_until``) and
    what was found stands as a lower bound. Nothing is deleted, and nothing is written."""
    deadline = time.monotonic() + (DISK_BUDGET_S if budget_s is None else budget_s)
    at = now or _now()
    fresh = fresh_pass(at)
    made = Plan()
    free_whole = True
    if fresh is None:
        try:
            with cachedir.walking_until(deadline):
                plan(now=at, size_kept=False, into=made)
        except cachedir.OutOfTime:
            free_whole = False
    roots = made.roots if made.roots != Roots() else _disk_roots()
    reading = size_reading(roots)  # a statvfs and the stamp: no walk, so outside the budget
    trees = _measure(roots.trees, deadline, caches=True)
    temp = _measure(roots.temp, deadline)
    runs = _measure(roots.runs, deadline)
    return DiskUse(
        worktrees=trees.bytes,
        build_caches=trees.caches,
        session_temp=temp.bytes,
        use_whole=trees.whole and temp.whole and runs.whole,
        would_free=0 if fresh else sum(item.bytes for item in made.items),
        free_whole=free_whole,
        as_of=fresh.at if fresh else None,
        freed_then=fresh.freed_bytes if fresh else 0,
        unreadable=(*trees.unreadable, *temp.unreadable, *runs.unreadable),
        trees_whole=trees.whole,
        as_of_said=pass_time_said(fresh.at, at) if fresh else None,
        limit=reading.limit,
        counted=reading.counted.bytes if reading.counted is not None else None,
        counted_said=(
            pass_time_said(reading.counted.at, at) if reading.counted is not None else None
        ),
        held_said=held_said(reading, at),
        failed_said=failed_said(reading),
        pytest_runs=runs.bytes,
    )


def _disk_roots() -> Roots:
    with store_session() as store:
        projects = store.list_projects(all=True)
        return _roots(projects, store.list_projects(all=True, include_forgotten=True))


@dataclass(frozen=True)
class _Measured:
    bytes: int
    caches: int
    whole: bool
    unreadable: tuple[Path, ...]
    sizes: tuple[tuple[Path, int], ...] = ()
    """Each entry measured, with what it takes: an agent's tree, a session's temp folder, an
    agent's own temp (OA6's held list, :func:`_held`, sized by the pass's one walk)."""


def _measure(roots: Iterable[Path], deadline: float, *, caches: bool = False) -> _Measured:
    """What everything in ``roots`` takes (``cachedir.allocated_bytes``), entry by entry until
    ``deadline``, and with ``caches`` how much of it is build output. A root that cannot be
    listed is named, every one of them, whatever the time; one that is not there takes
    nothing. Each entry's size is kept (:attr:`_Measured.sizes`): under the accounts' temp
    root, each session's own folder (:func:`_session_folders`)."""
    accounts = _real(claude_accounts.tmp_root())
    unreadable: list[Path] = []
    entries: list[Path] = []
    total = 0
    for root in sorted(roots):
        try:
            with os.scandir(root) as listing:
                listed = sorted(Path(entry.path) for entry in listing)
        except FileNotFoundError:
            continue
        except OSError:
            unreadable.append(root)
            continue
        if root == accounts:
            listed, through = _session_folders(listed)
            total += through
        entries.extend(listed)
    inside = 0
    sizes: list[tuple[Path, int]] = []
    for entry in entries:
        try:
            with cachedir.walking_until(deadline):
                size = cachedir.allocated_bytes(entry)
                found = (
                    sum(
                        cachedir.allocated_bytes(cache)
                        for cache in cachedir.cache_dirs(entry, skip=cachedir.is_environment)
                    )
                    if caches
                    else 0
                )
        except cachedir.OutOfTime:
            return _Measured(total, inside, False, tuple(unreadable), tuple(sizes))
        total += size
        inside += found
        sizes.append((entry, size))
    return _Measured(total, inside, True, tuple(unreadable), tuple(sizes))


SESSION_LEVELS = 3
"""How far a session's own temp folder is below the accounts' temp root's entries (its slots):
``<slot>/claude-<uid>/<project>/<session>`` (:func:`_session_dirs`' layout)."""


def _session_folders(slots: list[Path]) -> tuple[list[Path], int]:
    """The accounts' temp root's entries, its slots, as a walk sizes them one by one: each
    session's own folder, and whatever else lies on the way to one, each by itself; and what the
    folders on the way take themselves, so the walk's total is what the whole slots take.

    A slot is no project's, and a session's folder is its session's: sized whole, a slot was
    one held folder that no manager could be asked about (review of OA6 PR 2, MINOR 1). Links
    are never followed, nor a Windows junction (JF2). As ``cachedir.allocated_bytes`` does, a
    folder on another volume than its slot (a mount) counts for its own entry alone and is not
    gone into."""
    found: list[Path] = []
    through = 0

    def down(path: Path, level: int, volume: int | None) -> None:
        nonlocal through
        try:
            info = os.lstat(path)
        except OSError:
            found.append(path)  # gone, or unreadable: what the walk counts of it, nothing
            return
        if volume is not None and info.st_dev != volume:
            through += _own_bytes(info)
            return
        opens = paths.is_folder_of_its_own(info) and level < SESSION_LEVELS
        if not opens or (level == 1 and not path.name.startswith("claude-")):
            found.append(path)
            return
        try:
            with os.scandir(path) as listing:
                inside = sorted(Path(entry.path) for entry in listing)
        except OSError:
            found.append(path)
            return
        through += _own_bytes(info)
        for each in inside:
            down(each, level + 1, info.st_dev)

    for slot in slots:
        down(slot, 0, None)
    return found, through


def _own_bytes(info: os.stat_result) -> int:
    """What one entry takes itself, as ``cachedir.allocated_bytes`` counts it: its blocks, or
    its size where the system says no blocks."""
    blocks = getattr(info, "st_blocks", None)
    return blocks * 512 if blocks is not None else info.st_size


# --- OA6: rlx's folders against a limit the person sets ---------------------------------------

AUTO_LIMIT_BYTES = 25 * 10**9
"""The automatic limit's ceiling: 25 GB (OA6, the plan's reading of the owner's Mac: room for
its largest Rust build, 17.9 GB, plus a few Python worktrees and the latest pytest runs)."""
AUTO_LIMIT_SHARE = 0.10
"""The automatic limit's share of the free space: a tenth (OA6): 5 GB at 50 GB free."""
COUNT_KEEPS = timedelta(hours=24)
"""How long a full count may stand in for a new one, under :func:`_count_holds`'s rule."""
COUNT_RESTS = 20
"""How many times as long as it took a full count rests before the next one, whatever it says
(:func:`_rests`), up to :data:`COUNT_RESTS_AT_MOST`. One of a second or a minute is taken as often
as before; one of ten minutes, of 217 GB, every three hours."""
COUNT_RESTS_AT_MOST = timedelta(hours=3)
"""The longest a count rests for its cost: what a second ask for room (:func:`_ask`) may come late
by, for work that grows while rlx's folders are over their limit already."""


def limit_bytes(setting: float | str, free: int | None) -> int | None:
    """``[tidy] limit_gb`` in bytes against ``free`` bytes: ``"auto"`` is the lower of
    :data:`AUTO_LIMIT_SHARE` of the free space and :data:`AUTO_LIMIT_BYTES`, a number is that
    many GB (10**9 bytes, as :func:`size_text` says them). ``None``: no limit, for ``0``, or for
    ``"auto"`` where the free space could not be read."""
    if setting == "auto":
        return None if free is None else min(int(free * AUTO_LIMIT_SHARE), AUTO_LIMIT_BYTES)
    gb = float(setting)
    return int(gb * 10**9) if gb > 0 else None


def _volume_free(path: Path) -> tuple[int, int]:
    """The volume ``path`` is on (its device) and the space free there for this user
    (``shutil.disk_usage``: ``statvfs`` on POSIX, ``GetDiskFreeSpaceExW`` on Windows)."""
    return os.stat(path).st_dev, shutil.disk_usage(path).free


def _nearest_there(path: Path) -> Path | None:
    """``path``, or the nearest folder above it that is there: a root not made yet is on the
    volume its parent is on."""
    for here in (path, *path.parents):
        if _there(here):
            return here
    return None


def free_bytes(roots: Roots) -> int | None:
    """The free space the limit is read against (OA6): on the volume that holds the counted
    roots (:attr:`Roots.trees` and :attr:`Roots.temp`), or on the one with the least free if
    they span several. ``None`` when none could be asked."""
    free: dict[int, int] = {}
    for root in sorted((*roots.trees, *roots.temp)):
        here = _nearest_there(root)
        if here is None:
            continue
        try:
            volume, left = _volume_free(here)
        except OSError:
            continue
        free.setdefault(volume, left)
    return min(free.values()) if free else None


@dataclass(frozen=True)
class Count:
    """One full count of rlx's folders (OA6): a periodic pass's walk of the counted roots,
    whole, with no time budget, on the pass's own thread. Kept in the pass's stamp."""

    bytes: int
    at: datetime
    """The pass's time."""
    seconds: float
    """How long the walk took."""
    free: int | None
    """The free space when it was taken: the skip rule's baseline (:func:`_count_holds`)."""
    unreadable: tuple[str, ...] = ()
    """Roots that could not be listed: nothing in them was counted."""
    limit: int | None = None
    """The limit it was read against."""
    out_of_turn: bool = False
    """Taken while the one before it still rested (:func:`_rest_ends`), and it gave the same
    answer, over the limit or under it: it rests in full."""

    @property
    def over(self) -> bool:
        """Whether it left them over the limit it was read against."""
        return self.limit is not None and self.bytes > self.limit

    def as_json(self) -> dict[str, Any]:
        return {
            "bytes": self.bytes,
            "at": self.at.isoformat(timespec="seconds"),
            "seconds": self.seconds,
            "free_bytes": self.free,
            "unreadable": list(self.unreadable),
        }

    def for_stamp(self) -> dict[str, Any]:
        """:meth:`as_json`, and what only the next pass reads."""
        return {**self.as_json(), "limit_bytes": self.limit, "out_of_turn": self.out_of_turn}


def last_count(stamp: dict[str, Any] | None = None) -> Count | None:
    """The last full count, from the periodic pass's stamp; ``None`` where there is none, or
    none that can be read."""
    found = (read_stamp() if stamp is None else stamp).get("count")
    if not isinstance(found, dict):
        return None
    try:
        size, seconds, free = found["bytes"], found["seconds"], found.get("free_bytes")
        at = datetime.fromisoformat(str(found["at"]))
    except (KeyError, ValueError):
        return None
    if type(size) is not int or size < 0 or at.tzinfo is None:
        return None
    if not isinstance(seconds, int | float) or isinstance(seconds, bool):
        return None
    if free is not None and type(free) is not int:
        return None
    unreadable, limit = found.get("unreadable") or [], found.get("limit_bytes")
    return Count(
        bytes=size,
        at=at,
        seconds=float(seconds),
        free=free,
        unreadable=tuple(str(root) for root in unreadable) if isinstance(unreadable, list) else (),
        limit=limit if type(limit) is int else None,
        out_of_turn=found.get("out_of_turn") is True,
    )


def _count_holds(last: Count, at: datetime, free: int | None, limit: int) -> bool:
    """Whether ``last`` stands in for a new walk (the manager's cost rule, #8100): its total is
    under half the limit, it is under :data:`COUNT_KEEPS` old, and the free space has not
    dropped by more than a tenth of the limit since. Each fails toward walking: a clock set
    back, or a free space either side does not know."""
    if last.bytes * 2 >= limit:
        return False
    if not timedelta(0) <= at - last.at < COUNT_KEEPS:
        return False
    if free is None or last.free is None:
        return False
    return (last.free - free) * 10 <= limit


def _rests(last: Count, at: datetime) -> bool:
    """Whether ``last`` cost too much to be taken again yet (:data:`COUNT_RESTS`, WT1). Where
    rlx's folders stay over their limit, because live agents' work is in them, each pass walked
    all of them again to find that out: 608 s of every 13 minutes."""
    rest = min(timedelta(seconds=last.seconds * COUNT_RESTS), COUNT_RESTS_AT_MOST)
    return timedelta(0) <= at - last.at < rest


def _rest_ends(last: Count, free: int | None, limit: int) -> bool:
    """Whether a new count could say something else than ``last``, so that its rest is over
    (review of #1079): by the free space it found them under the limit and they are over it now,
    a first crossing or a limit set lower; or it found them over it, and enough room was made
    since to bring them under. A count that says the same after all ends no second rest: the
    free space is the whole disk's, and one another program fills and empties would else have
    them counted at every pass again."""
    if last.out_of_turn:
        return False
    if not last.over:
        return estimate(last, free) > limit
    made = free - last.free if free is not None and last.free is not None else 0
    return last.bytes - made <= limit


@dataclass(frozen=True)
class _Began:
    """What a periodic pass knows of rlx's folders as it begins (OA6, :func:`_begin`)."""

    last: Count | None = None
    """The last full count, from the stamp."""
    read: bool = False
    """Whether the free space and the limit were read: a count that raised reads neither."""
    free: int | None = None
    limit: int | None = None
    """The limit read when the pass began: its stop line's (:attr:`stop`)."""
    walked: Count | None = None
    """The count this pass took, before it freed anything; ``None``: no walk (no limit, or the
    last count holds, :func:`_count_holds`)."""
    sizes: tuple[tuple[Path, int], ...] = ()
    """What each entry of the counted roots took, by that walk (:attr:`_Measured.sizes`)."""
    rests: bool = False
    """The last count stands for a new one because of what it cost (:func:`_rests`): over the
    limit by the :func:`estimate` from it, a pass frees all that it would by a new one."""

    @property
    def total(self) -> int:
        if self.walked is not None:
            return self.walked.bytes
        return estimate(self.last, self.free) if self.rests and self.last is not None else 0

    @property
    def over(self) -> bool:
        return self.limit is not None and self.total > self.limit

    @property
    def stop(self) -> int:
        """The stop line: :data:`STOP_SHARE` of the limit read when the pass began."""
        return int((self.limit or 0) * STOP_SHARE)


def _begin(at: datetime, roots: Roots, stamp: dict[str, Any]) -> _Began:
    """The full count a periodic pass begins with (OA6), after its plan and before it frees:
    the free space and the limit now, and rlx's folders walked whole, unless the last count
    holds (:func:`_count_holds`). Its folders are the worktrees, the temp roots, and pytest's
    runs in this user's ``pytest-of-<user>`` (A7: the design note counts them, and a pass over
    its limit frees the ended ones, so what it frees comes off a total that holds them). No
    limit, no walk: there is nothing to read the size against. Never raised out of: a count
    that fails keeps the last one, and the pass frees as before."""
    last = last_count(stamp)
    try:
        free = free_bytes(roots)
        limit = limit_bytes(_settings().limit_gb, free)
        if limit is None or (last is not None and _count_holds(last, at, free, limit)):
            return _Began(last, True, free, limit)
        resting = last is not None and _rests(last, at)
        if last is not None and resting and not _rest_ends(last, free, limit):
            return _Began(last, True, free, limit, rests=True)
        started = time.monotonic()
        trees = _measure(roots.trees, float("inf"))
        temp = _measure((*roots.temp, *roots.runs), float("inf"))  # one total: runs with temp
        size = trees.bytes + temp.bytes
        walked = Count(
            bytes=size,
            at=at,
            seconds=round(time.monotonic() - started, 1),
            free=free,
            unreadable=tuple(str(root) for root in (*trees.unreadable, *temp.unreadable)),
            limit=limit,
            out_of_turn=last is not None and resting and last.over == (size > limit),
        )
    except Exception:
        return _Began(last)
    return _Began(last, True, free, limit, walked, (*trees.sizes, *temp.sizes))


def _after(
    at: datetime, made: Plan, done: Report, began: _Began, stamp: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """What a periodic pass adds to its stamp once it has freed (OA6), and to its report:

    - the free space and the limit now;
    - the count it began with, less what it freed, each item by its own size (no second walk),
      with the free space now as the tick's baseline (:func:`estimate`); or the last count,
      kept, where it took none;
    - where it began or ended over the limit it began with, by how much (``over``);
    - where it ended over it, the ask about what is held (:func:`_ask`), kept while still over
      and dropped once under, so the next time over is a new crossing; and none where nothing
      is held (what is left over is pytest's runs it keeps, or what it could not free);
    - and none where rlx's own folders alone are under it (review of #872, MINOR 3): pytest's
      runs count toward a pass that frees them, but what they still take (``runs_bytes``,
      :func:`_runs_left`) is no agent's work for a manager to make room against.

    On native Windows (:data:`DELETES`), where the pass frees nothing, the count, the free space
    and the limit alone: no ``over``, nothing held and no ask (the manager's ruling on the
    Windows fix). The size is said against the limit there, with that rlx frees none of it by
    itself (:data:`FREES_NOTHING_HERE`).

    Never raised out of: what fails keeps the last count and the last ask (a count that broke
    is no new crossing), and the pass is not the worse for it.
    """
    kept: dict[str, Any] = {"count": began.last.for_stamp()} if began.last is not None else {}
    asked = stamp.get("ask")
    carried = {**kept, "ask": asked} if isinstance(asked, dict) else kept
    if not began.read:
        return carried, {}
    try:
        free = free_bytes(made.roots) if done.freed else began.free
        said: dict[str, Any] = {
            **kept,
            "free_bytes": free,
            "limit_bytes": limit_bytes(_settings().limit_gb, free),
        }
        if began.rests and began.last is not None:
            return {**said, **_while_it_rests(began.last, done, began, stamp)}, {}
        if began.walked is None or began.limit is None:
            return said, {}
        ended = max(0, began.total - done.bytes)
        said["count"] = replace(began.walked, bytes=ended, free=free).for_stamp()
        limit = began.limit
        if not DELETES or not (began.over or ended > limit):
            return said, {}
        over: dict[str, Any] = {"limit": limit, "began": began.total, "ended": ended}
        report: dict[str, Any] = {"limit": limit, "began": began.total, "ended": ended}
        if ended > limit:
            held = _held(made, done, began)
            over["held_bytes"] = report["held"] = sum(found.bytes for found in held)
            runs = _runs_left(made, done, began)
            if runs:
                over["runs_bytes"] = runs
            # Asked only where agents' work is held and rlx's own folders alone are over: else
            # what is left is pytest's runs, or what failed, and no manager can act on it.
            if held and ended - runs > limit:
                ask = _ask(at, stamp, held, limit, ended)
                said["ask"] = ask
                if ask.get("at") == at.isoformat(timespec="seconds"):
                    report["asked"] = ask.get("manager")
        said["over"] = over
    except Exception:
        return carried, {}
    return said, report


def _while_it_rests(
    last: Count, done: Report, began: _Began, stamp: dict[str, Any]
) -> dict[str, Any]:
    """What a pass under a count that rests (:func:`_rests`) puts in its stamp: that count, less
    what it freed beyond what came since, which that count never held (review of #1079), and its
    free space that much higher, so that the tick's :func:`estimate` goes on from both; and,
    still over the limit by that estimate, the last pass's ``over`` and its ask, which nothing
    new was learned about. Under it, neither: the next time over is a new crossing. The estimate
    decides, and only the count's own figure is said (:func:`held_said`): what another program
    wrote is in the one and not in the other."""
    came = estimate(last, began.free) - last.bytes
    counted = max(0, done.bytes - came)
    free = None if last.free is None else last.free + counted
    count = replace(last, bytes=max(0, last.bytes - counted), free=free)
    said: dict[str, Any] = {"count": count.for_stamp()}
    if began.limit is not None and began.total - done.bytes > began.limit:
        over, asked = stamp.get("over"), stamp.get("ask")
        if isinstance(over, dict) and count.bytes > began.limit:
            said["over"] = {**over, "ended": count.bytes}
        if isinstance(asked, dict):
            said["ask"] = asked
    return said


@dataclass(frozen=True)
class SizeReading:
    """rlx's folders against their limit, as the Doctor, ``rlx tidy`` and App settings say it
    (OA6): the limit now, from the setting and the free space now, and the last full count; and
    what the last periodic pass did over the limit, and could not free."""

    setting: float | str
    """``[tidy] limit_gb``: ``"auto"``, or a number of GB (``0``: no limit)."""
    free: int | None
    limit: int | None
    """In bytes; ``None``: no limit (:func:`limit_bytes`)."""
    counted: Count | None
    over: dict[str, Any] | None = None
    """The last pass's ``over``, where it began or ended over its limit (:func:`_after`)."""
    ask: dict[str, Any] | None = None
    """Its ask (:func:`_ask`), kept while rlx's folders are still over the limit."""
    failing: tuple[tuple[str, str], ...] = ()
    """The paths the last pass could not free, each with why."""


def size_reading(roots: Roots | None = None) -> SizeReading:
    """The reading now: a look at the free space (one ``statvfs`` per volume) and the stamp,
    never a walk. ``roots``: the ones a plan computed; else they are read from the store."""
    found = roots if roots is not None and roots != Roots() else _disk_roots()
    free = free_bytes(found)
    setting = _settings().limit_gb
    stamp = read_stamp()
    over, ask, failing = stamp.get("over"), stamp.get("ask"), stamp.get("not_freed_paths")
    return SizeReading(
        setting,
        free,
        limit_bytes(setting, free),
        last_count(stamp),
        over if isinstance(over, dict) else None,
        ask if isinstance(ask, dict) else None,
        tuple(
            (str(entry.get("path")), str(entry.get("why")))
            for entry in (failing if isinstance(failing, list) else [])
            if isinstance(entry, dict)
        ),
    )


def size_said(reading: SizeReading, now: datetime | None = None) -> str:
    """``rlx tidy``'s line on the size (OA6): ``rlx's folders took 63.0 GB when last counted in
    full, at 12:19; their limit is 25.0 GB (automatic: a tenth of the free space, at most
    25.0 GB)``. Over the limit is said by the numbers alone: nothing failed. With a limit, on
    native Windows it ends with :data:`FREES_NOTHING_HERE`."""
    at = now or _now()
    counted = reading.counted
    said = (
        f"rlx's folders took {size_text(counted.bytes)} when last counted in full, "
        f"{pass_time_said(counted.at, at)}"
        if counted is not None
        else "rlx's folders have not been counted in full yet"
    )
    if reading.limit is not None:
        limit = f"their limit is {size_text(reading.limit)}"
        if reading.setting == "auto":
            ceiling = size_text(AUTO_LIMIT_BYTES)
            limit += f" (automatic: a tenth of the free space, at most {ceiling})"
    elif reading.setting == "auto":
        limit = "their limit is automatic, but the free space could not be read"
    else:
        limit = "no limit is set"
    here = f"; {FREES_NOTHING_HERE}" if reading.limit is not None and not DELETES else ""
    return f"{said}; {limit}{here}"


def size_json(reading: SizeReading) -> dict[str, Any]:
    """The reading under ``--json``: the setting, the free space and the limit in bytes (``null``
    for none), the last full count, or ``null``; and what the last pass did over the limit
    (``over``), its ask while still over (``ask``), and what it could not free."""
    return {
        "limit_gb": reading.setting,
        "limit_bytes": reading.limit,
        "free_bytes": reading.free,
        "counted": reading.counted.as_json() if reading.counted is not None else None,
        "over": reading.over,
        "ask": reading.ask,
        "not_freed": [{"path": path, "why": why} for path, why in reading.failing],
    }


# --- OA6, over the limit: rlx frees what is safe by itself, and asks the manager about the rest

STOP_SHARE = 0.8
"""The stop line: a pass that began over its limit frees down to 80% of it (20 GB at 25 GB),
and stops there. The next early pass needs the estimate over the limit again, so nothing loops
around the line."""
EARLY_FLOOR = timedelta(minutes=10)
"""The least time between a pass's end and an early pass's start: the file-events line's cadence
(``services.file_events.LOOK_EVERY_S``). Counted from the start before 0.10.8, it was over before
a pass of 13 minutes was, and the next one followed at once, all day (WT1)."""
RISE_BYTES = 10**9
"""After a pass that ended over its limit, how far the estimate must rise above where it left
rlx's folders before the next early pass: 1 GB, what a receipt needs. No loop, no second line."""
ASK_AGAIN = timedelta(days=1)
"""The least time between two asks while still over the limit: the file-events line's day."""
ASK_GROWTH = 0.10
"""What the held bytes must grow by, as a share of the limit, to ask again within the day."""
FAILED_NAMED = 3
"""How many paths a pass could not free the Doctor's row names; the rest are counted."""


def estimate(count: Count, free: int | None) -> int:
    """The tick's estimate of rlx's folders (OA6): the last full count, plus how far the free
    space has dropped since it was taken. Anything else that wrote to the disk counts as rlx's:
    the safe side for a trigger. One ``statvfs`` per volume, never a walk."""
    if free is None or count.free is None:
        return count.bytes
    return count.bytes + max(0, count.free - free)


def _early(at: datetime, settings: TidySettings, last_attempt: datetime | None) -> bool:
    """Whether a pass starts early, before its time (OA6): rlx's folders, by the tick's
    :func:`estimate`, are over their limit. At most once per :data:`EARLY_FLOOR` after a pass
    ended (the stamp's), or began (the runner's memory of one, and a stamp of 0.10.6's, which
    does not say when it ended). After a pass that ended over the limit,
    not until the estimate rises :data:`RISE_BYTES` above where it left them, nor while its count
    rests (:func:`_rests`), except on a first crossing (:func:`_rest_ends`). With no full count
    yet (the first pass takes one), after a pass that raised, with no limit, or with a free
    space that cannot be read, never."""
    stamp = read_stamp()
    last = last_count(stamp)
    if last is None or stamp.get("failed"):
        return False  # a pass that raised is tried again on its interval, never early
    for then in (_last_pass_at(stamp), _last_pass_at(stamp, "ended_at"), last_attempt):
        if then is not None and then <= at and at - then < EARLY_FLOOR:
            return False
    if settings.limit_gb != "auto" and float(settings.limit_gb) <= 0:
        return False
    try:
        free = free_bytes(_disk_roots())
    except Exception:
        return False
    limit = limit_bytes(settings.limit_gb, free)
    if limit is None:
        return False
    if _rests(last, at) and not _rest_ends(last, free, limit):
        return False  # an early pass is there to count, and this one costs too much for that
    guess = estimate(last, free)
    return guess > limit and (last.bytes <= limit or guess - last.bytes >= RISE_BYTES)


@dataclass(frozen=True)
class Held:
    """One folder of rlx's that a pass ended over its limit with, and that rlx frees none of by
    itself (OA6's class B): an agent's tree that is live, paused, or kept by reap's rule, or temp
    that holds a repository or a live session's work. Its size is the pass's walk of it, less
    what the pass freed or tried to free in it."""

    path: Path
    bytes: int
    name: str
    """How the ask names it: ``coder-2's worktree``, ``coder-2's session temp``, or its path."""
    why: str
    project: str | None = None
    """The project whose manager is asked about it: its agent's, its worktrees folder's, or the
    board its session is on; ``None``: no project can be named for it."""


def _resolved(path: Path) -> Path:
    """``path``'s real place, the part of it that is gone included (a freed item's)."""
    return Path(os.path.realpath(path))


def _runs_left(made: Plan, done: Report, began: _Began) -> int:
    """What pytest's runs (rule 6) still take once the pass is done: each run's size by the
    pass's one walk, less the runs it freed."""
    counted = sum(size for entry, size in began.sizes if entry.parent in made.roots.runs)
    freed = sum(item.bytes for item in done.freed if item.rule == PYTEST_RUN)
    return max(0, counted - freed)


def _held(made: Plan, done: Report, began: _Began) -> list[Held]:
    """What rlx's folders still hold that rlx frees none of by itself (OA6's class B), largest
    first: each entry the pass's walk sized (an agent's tree, a session's temp folder, an
    agent's own temp), less what the pass freed in it or failed to. What a re-check declined
    stays held: its agent came back, or reap keeps it. Named by its agent where a fleet row has
    it, with why it is held: its agent live or paused, or the plan's reason for keeping it.

    What a pass's stop line left (:attr:`Report.left`) is never taken off here: a pass that left
    anything stopped at its stop line, under its limit, and only one that ended over it asks
    what is held (review of OA6 PR 2, NIT 3).

    pytest's runs (rule 6, A7) are counted, but never held: they are no agent's work, and no
    manager can act on a live run or the newest pytest keeps."""
    tried = [
        (_resolved(item.path), item.bytes)
        for item in (*done.freed, *(item for item, _why in done.failed))
    ]
    kept = [(_resolved(found.path), found.why) for found in made.kept]
    accounts = _real(claude_accounts.tmp_root())
    found: list[Held] = []
    with store_session() as store:
        projects = store.list_projects(all=True)
        rows = _every_row(store)
        working = [(cwd, row) for row in rows if (cwd := _real(row.cwd)) is not None]
        trees: dict[Path, str] = {}
        for listed in projects:
            real = _real(listed.root / WORKTREES_DIR)
            if real is not None:
                trees[real] = listed.id
        numbers: dict[str, str] | None = None
        temp_rows: dict[str, FleetAgent] = {}
        for each in rows:
            key = each.launch_spec.tmp_key if each.launch_spec is not None else None
            if key is not None and (
                key not in temp_rows or each.created_at >= temp_rows[key].created_at
            ):
                temp_rows[key] = each
        for entry, size in began.sizes:
            if entry.parent in made.roots.runs:
                continue
            left = size - sum(bytes_ for path, bytes_ in tried if path.is_relative_to(entry))
            if left <= 0:
                continue
            why = next((why for path, why in kept if path.is_relative_to(entry)), None)
            project = trees.get(entry.parent)
            if project is not None:
                row = _row_in(entry, working)
                name = f"{row.label}'s worktree" if row is not None else paths.shown(entry)
                ended = "its tree is kept"
            elif _a_session_folder(entry, accounts):
                numbers = _numbers(store) if numbers is None and _is_numbered(entry) else numbers
                session_id = (numbers or {}).get(entry.name, entry.name)
                row, project = _session_of(store, session_id, rows)
                name = f"{row.label}'s session temp" if row is not None else paths.shown(entry)
                ended = "tidy keeps its session's temp for now"
            else:
                row = temp_rows.get(entry.name)
                name = f"{row.label}'s own temp" if row is not None else paths.shown(entry)
                project = row.project_id if row is not None else None
                ended = "tidy keeps its temp for now"
            found.append(Held(entry, left, name, _why_held(row, why, ended), project))
    return sorted(found, key=lambda held: (-held.bytes, str(held.path)))


def _a_session_folder(entry: Path, accounts: Path | None) -> bool:
    """Whether ``entry`` is a session's own folder in the accounts' temp root
    (:func:`_session_folders`)."""
    if accounts is None or not entry.is_relative_to(accounts):
        return False
    return len(entry.relative_to(accounts).parts) == SESSION_LEVELS + 1


def _session_of(
    store: ContextStore, session_id: str, every: _Rows
) -> tuple[FleetAgent | None, str | None]:
    """The fleet row whose session's temp folder is named ``session_id``: of the rows naming it
    (its own, and the one it was before a ``/clear``, :func:`_naming`) and those that carry its
    agent on, which is why it stays (:func:`_carried_on`), a live one first, then the newest;
    and the project whose manager is asked about it: that row's, else the board
    the session itself is on. ``(None, None)``: a session rlx knows nothing of, or a folder
    named by no session id, which is never looked up (the store reads an id's prefix too)."""
    if not _is_session_id(session_id):
        return None, None
    rows: list[FleetAgent] = []
    with contextlib.suppress(_HeldUnread):
        rows = _naming(store, session_id, every)
        rows += _carried_on(store, rows, every)
    row = max(rows, key=lambda each: (each.ended_at is None, each.created_at), default=None)
    if row is not None:
        return row, row.project_id
    session = store.get_session(session_id)
    return None, session.project_id if session is not None else None


def _row_in(tree: Path, working: list[tuple[Path, FleetAgent]]) -> FleetAgent | None:
    """The fleet row whose agent works in ``tree`` (``working``: each row by its real place):
    a live one first, then the newest."""
    there = [row for cwd, row in working if cwd.is_relative_to(tree)]
    return max(there, key=lambda row: (row.ended_at is None, row.created_at), default=None)


def _why_held(row: FleetAgent | None, kept: str | None, ended: str) -> str:
    """Why a held folder is held: its agent live or paused; else the plan's reason for keeping
    it, or ``ended`` (``its tree is kept``) where the plan gave none."""
    if row is not None and row.paused_at is not None:
        return f"{row.label} is paused"
    if row is not None and row.ended_at is None:
        return f"{row.label} is live"
    if row is not None:
        return f"{row.label} ended; {kept or ended}"
    return kept or "live sessions' work, or what tidy keeps there"


def _ask(
    at: datetime, stamp: dict[str, Any], held: list[Held], limit: int, ended: int
) -> dict[str, Any]:
    """The ask about what is held (OA6), for a pass that ended over its limit: ONE line that
    wakes the manager of the project most of the held bytes count to, and names only that
    project's folders (:func:`ask_text`, T2), once per crossing; again
    only a day on while still over (:data:`ASK_AGAIN`), or once the held bytes have grown by a
    tenth of the limit (:data:`ASK_GROWTH`). rlx frees none of it, even after a yes: the manager
    acts with its own tools. Never the person, never the needs-you lane, never the bell (the
    relax principle). With no manager seated, nothing is written and no one is woken; the
    Doctor's row and ``rlx tidy`` say so (:func:`held_said`), and the next pass asks again. So
    too where no project can be named for any of it (``project`` ``None``), said as that.

    The full list goes in a file beside the watcher's, written whenever a pass ends over the
    limit (:func:`_write_held`). What goes in the stamp: when it was asked, of whom, what was
    held then, and that file."""
    total = sum(found.bytes for found in held)
    before = stamp.get("ask")
    file = _write_held(at, held, limit, ended)
    if isinstance(before, dict) and not _ask_again(before, at, total, limit):
        return {**before, "file": str(file) if file is not None else before.get("file")}
    shares: dict[str, int] = {}
    for found in held:
        if found.project is not None:
            shares[found.project] = shares.get(found.project, 0) + found.bytes
    project = min(shares, key=lambda pid: (-shares[pid], pid)) if shares else None
    manager = None
    if project is not None:
        manager = _ask_manager(project, ask_text(held, limit, ended, file, project))
    return {
        "at": at.isoformat(timespec="seconds"),
        "held_bytes": total,
        "project": project,
        "manager": manager,
        "file": str(file) if file is not None else None,
    }


def _ask_again(before: dict[str, Any], at: datetime, held: int, limit: int) -> bool:
    """Whether a pass still over the limit asks again: no manager was asked last time (none was
    seated), a day has passed (or the clock was set back), or the held bytes grew by a tenth of
    the limit. What cannot be read asks."""
    if not before.get("manager"):
        return True
    try:
        then = datetime.fromisoformat(str(before["at"]))
        grew = held - int(before["held_bytes"])
    except (KeyError, TypeError, ValueError):
        return True
    if then.tzinfo is None or not timedelta(0) <= at - then < ASK_AGAIN:
        return True
    return grew >= limit * ASK_GROWTH


HELD_NAMED = 3
"""How many of the asked project's held folders the ask names, largest first; the rest are
counted, and the file lists them all."""


def ask_text(held: list[Held], limit: int, ended: int, file: Path | None, project: str) -> str:
    """The ask to ``project``'s manager, in words (R13: no key, no command; it shows on the
    board in asq too), as information: the size against the limit, then what this project's
    work holds, its largest held folders (:data:`HELD_NAMED`) each with its size and why, and a
    count of the rest; then what work that is not this project's holds, as one size; then the
    file with every held folder and its path.

    Only this project's folders are named (the release risk review's MAJOR 2, T2): an agent's
    label is unique only within its project, so another project's ``coder-2`` said here would
    read as this one's. No size to bring them to either: what to do about them is the
    manager's to judge."""
    mine = [found for found in held if found.project == project]
    parts = [f"{found.name}, {size_text(found.bytes)} ({found.why})" for found in mine]
    if len(parts) > HELD_NAMED:
        parts[HELD_NAMED:] = [f"and {len(parts) - HELD_NAMED} more"]
    named, holds = _project_named(project), size_text(sum(found.bytes for found in mine))
    said = (
        f"rlx's folders are over their {size_text(limit)} limit: {size_text(ended)} after tidy "
        f"freed what it may by itself. Of that, the work of this project ({named}) holds "
        f"{holds}, which rlx frees none of by itself: {'; '.join(parts)}."
    )
    rest = sum(found.bytes for found in held if found.project != project)
    if rest:
        said += f" Work that is not this project's holds {size_text(rest)} more."
    if file is not None:
        said += f" Every held folder, with its path, size and why: {paths.shown(file)}"
    return said


def _project_named(project_id: str) -> str:
    """How the ask names its project: as the person does (``services.project.display_name``),
    else its id."""
    from aisquare.services.project import display_name

    with store_session() as store:
        found = store.get_project(project_id)
    return display_name(found) if found is not None else project_id


def held_path() -> Path:
    """The full list of what is held (OA6), beside the watcher's stamp."""
    return paths.watch_dir() / "tidy-held.txt"


def _write_held(at: datetime, held: list[Held], limit: int, ended: int) -> Path | None:
    """The full list, largest first, each folder with its size, its path and why it is held;
    written whole. ``None`` where it cannot be written: the ask goes without it."""
    lines = [
        f"rlx's folders: {size_text(ended)}, over their {size_text(limit)} limit, after the pass "
        f"of {at.isoformat(timespec='seconds')}. rlx frees none of these by itself. Largest first:",
        "",
    ]
    for found in held:
        where = paths.shown(found.path)
        named = found.name if found.name == where else f"{found.name}  {where}"
        lines.append(f"{size_text(found.bytes):>9}  {named}")
        lines.append(f"{'':>9}  {found.why}")
    path = held_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic.write_replacing(path, "\n".join(lines) + "\n", durable=False, keep_mode=False)
    except OSError:
        return None
    return path


def _ask_manager(project_id: str, text: str) -> str | None:
    """The label of ``project_id``'s manager, asked: ONE line addressed to it on the board it
    reads, the watcher's own way to it (``team.watch_event``, kind ``watch``, not urgent), then
    the watcher's nudge (``fleet.nudge_manager``), as the watcher delivers its own news.

    Never a question, never to the person, never in the needs-you lane, never the bell. Not a
    ``note`` either: a note with no session addressed to the manager is the person's reply to
    it, to the phone's needs scan (``remote_needs.needs_from_board``), and would close the
    manager's own open card. ``None``: no manager is seated (no live ``manager`` row), the team
    is off, or the board would not take the line: nothing woken."""
    from aisquare.core import orchestrator
    from aisquare.services import team as team_service

    if not orchestrator.team_enabled():
        return None
    with store_session() as store:
        seated = store.fleet_managers(project_id)
        to = managers.no_ones(store, project_id)  # of several, those that have work (MM1)
    if not seated:
        return None
    manager = seated[-1]
    board = fleet_service.board_of_row(manager)
    try:
        team_service.watch_event(board, text, urgent=False, project_id=project_id, to=to)
    except Exception:
        return None
    with contextlib.suppress(Exception):  # the line is there: the manager reads it at its turn
        fleet_service.nudge_manager(project_id, reason="tidy", board=board)
    asked = to.meta.get(managers.FOR_META)
    return ", ".join(map(str, asked)) if isinstance(asked, list) else manager.label


def _ask_at(ask: dict[str, Any] | None) -> datetime | None:
    if ask is None:
        return None
    try:
        found = datetime.fromisoformat(str(ask["at"]))
    except (KeyError, ValueError):
        return None
    return found if found.tzinfo is not None else None


def held_said(reading: SizeReading, now: datetime | None = None) -> str | None:
    """What the last periodic pass did over the limit, in words (OA6; R13: no key, no command),
    for the Doctor's row and ``rlx tidy``'s last lines. ``None`` where it was under it.

    - ``the last pass found them over their 25.0 GB limit, at 30.2 GB, and freed them down to
      19.8 GB``;
    - ``the last pass left them over their 25.0 GB limit, at 41.0 GB: 38.5 GB of it is held
      (live or paused agents' work, or work not pushed yet), which rlx never frees by itself;
      the project's manager was asked at 12:19``;
    - with no manager seated, ``…; no manager is seated to ask, so no one was asked``;
    - where no project can be named for any of what is held (a session's temp rlx has no row
      or board for), ``…; rlx could not tell which project it belongs to, so no one was asked``;
    - where nothing is held (what is left over is pytest's runs, rule 6, or what the pass could
      not free), ``…, with no agents' work held, so no one was asked``;
    - where pytest's runs keep them over and rlx's own folders alone are under it (review of
      #872, MINOR 3), ``…; pytest's runs take 6.0 GB of it, and rlx's own folders are under
      the limit without them, so no one was asked``.

    Over the limit is no warning: nothing failed."""
    over = reading.over
    if over is None:
        return None
    try:
        limit, began, ended = int(over["limit"]), int(over["began"]), int(over["ended"])
    except (KeyError, TypeError, ValueError):
        return None
    if ended <= limit:
        return (
            f"the last pass found them over their {size_text(limit)} limit, at "
            f"{size_text(began)}, and freed them down to {size_text(ended)}"
        )
    said = f"the last pass left them over their {size_text(limit)} limit, at {size_text(ended)}"
    held = over.get("held_bytes")
    if type(held) is int and not held:
        return f"{said}, with no agents' work held, so no one was asked"
    if type(held) is int:
        said += (
            f": {size_text(held)} of it is held (live or paused agents' work, or work not pushed "
            "yet), which rlx never frees by itself"
        )
    runs = over.get("runs_bytes")
    if type(runs) is int and runs and ended - runs <= limit:
        return (
            f"{said}; pytest's runs take {size_text(runs)} of it, and rlx's own folders are "
            "under the limit without them, so no one was asked"
        )
    ask = reading.ask
    asked = _ask_at(ask)
    if ask is not None and ask.get("manager") and asked is not None:
        return f"{said}; the project's manager was asked {pass_time_said(asked, now or _now())}"
    if ask is not None and "project" in ask and ask["project"] is None:
        return f"{said}; rlx could not tell which project it belongs to, so no one was asked"
    return f"{said}; no manager is seated to ask, so no one was asked"


def failed_said(reading: SizeReading) -> str | None:
    """The paths the last pass could not free, named (the first :data:`FAILED_NAMED`) and
    counted; ``None`` where it freed all it tried. Why each failed is ``rlx tidy``'s to say: a
    reason is git's or reap's words, which may name a command (R13)."""
    failing = reading.failing
    if not failing:
        return None
    count = len(failing)
    named = ", ".join(paths.shown(Path(path)) for path, _why in failing[:FAILED_NAMED])
    more = f", and {count - FAILED_NAMED} more" if count > FAILED_NAMED else ""
    return (
        f"the last pass could not free {count} {'path' if count == 1 else 'paths'}: {named}{more}"
    )
