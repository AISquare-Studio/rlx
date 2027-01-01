"""rlx's home moved to a folder the person chose, on another disk or back (0.10.8).

``~/.rlx`` stays the home's one name. What changes is where it leads:

- *out*: ``~/.rlx`` is a folder. It is copied to ``<chosen>/rlx-home``, and the two names are
  exchanged: ``~/.rlx`` is a link there, and the folder is ``~/.rlx-before-<date>``;
- *between*: ``~/.rlx`` is a link already, and leads to the new copy from one step to the next;
- *back*: the copy is made beside ``~/.rlx`` and takes its name.

The old folder is never deleted here: it gets a name that says what it is, and a mark that it was
left (``core.home_mark``).

THE STEPS. :class:`Steps`, a file beside ``~/.rlx``, is written before each:

1. ``copying``: the first round of the copy (``services.home_copy``), with everything running and
   nobody disturbed. Stopped or broken off, the part of a copy is removed and nothing changed;
2. ``pausing``: what runs on the home is paused as today's move pauses it
   (``services.home_migration``), and its record is in the home, so it is copied along;
3. ``switching``: nothing may be written to the home now, and ``core.home_away`` says so to every
   command and keeps hooks silent. The store's write lock is held, the copy brought up to date and
   flushed to its disk, its mark written last, and ``~/.rlx`` switched in one step;
4. ``switched``: what was written to the old folder after the last look is brought over, logins
   first; then everything that was paused is resumed.

A CRASH. The steps file never says which home is in use: ``~/.rlx`` does (:func:`_switched`). Not
switched, the part of a copy goes; switched, the move is finished. Either way what was paused is
resumed. The next run does it (:func:`finish_what_broke_off`), and a person is offered it.

WHAT MAY BE DELETED. Only a folder that says itself that it is part of a copy (:data:`PART_MARK`),
by a file that is the first thing in it and goes only after the switch; and never the one
``~/.rlx`` is or leads to. Where a folder lies and what it is called says nothing.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import sqlite3
import threading
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from aisquare.core import disks, home_away, paths, swap
from aisquare.core.atomic import write_replacing
from aisquare.core.home_mark import Mark, Place, read_mark, read_place, write_mark, write_place
from aisquare.core.locking import acquire, is_locked, open_lock_file, unlock
from aisquare.services import home_copy, home_migration, home_place
from aisquare.services.home_place import PlaceRefused

Way = Literal["out", "between", "back"]

PART = ".rlx-home-part-"
"""How the name of a copy begins while it is made."""

PART_MARK = "part-copy.json"
"""The first file in a copy, and the last to go: what has it may be deleted."""

STORE = b"rlx.db"
_VERSION = 1

Say = Callable[[str], None]


@dataclass(frozen=True)
class Change:
    """A move that can be made, looked at and not begun (:func:`look`)."""

    way: Way
    source: Path
    """The folder rlx's files are in now."""
    folder: Path
    """The folder they will be in."""
    free: int
    """The free room there, in bytes."""
    other_disk: bool
    volume: str | None
    before: Path
    """What the folder they are in now is called after it."""
    old_home_first: bool = False
    """The home is from before 0.10.2, in ``~/.aisquare``: today's move brings it to ``~/.rlx``
    first."""


@dataclass
class Steps:
    """How far a move is, in the file beside ``~/.rlx`` (``paths.place_steps_path``)."""

    stage: str
    way: Way
    source: str
    folder: str
    part: str
    before: str
    id: str
    count: int
    lock: str
    volume: str | None = None
    listing: str = ""
    made: str = ""
    """The folder the person named, when it was not there before."""
    version: int = _VERSION


@dataclass
class Changed:
    """A move that was made."""

    folder: Path
    before: Path
    """The old folder, by its new name."""
    other_disk: bool
    left_out: home_copy.Left = field(default_factory=home_copy.Left)
    brought_over: list[str] = field(default_factory=list)
    """What was written to the old folder after the last look, and came along after."""
    notes: list[str] = field(default_factory=list)
    resumed: list[str] = field(default_factory=list)


class ChangeStopped(Exception):
    """The person stopped the copy: nothing changed."""


class ChangeFailed(Exception):
    """The move was not made, and the home is as it was: why, and what was resumed."""

    def __init__(self, reason: str, resumed: list[str] | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.resumed = resumed or []


def plain_home() -> Path:
    return Path.home() / paths.HOME_NAME


# --- looking ------------------------------------------------------------------------------------


def look_before_moving(text: str, *, needs: int = 0) -> Change:
    """What moving the home to the folder the person named would be; :class:`PlaceRefused` where
    it cannot. ``needs``: how much is copied, in bytes, as far as it is known. Changes nothing."""
    variable = paths.home_variable()
    if variable is not None:
        raise PlaceRefused(f"{variable} says where rlx's files are: change it there")
    away = home_away.why_no_home()
    if away is not None:
        raise PlaceRefused(away.said)
    here, _layout = paths.home_of()
    if not here.is_dir():
        raise PlaceRefused("there are no files of rlx's yet")
    source = Path(os.path.realpath(here))
    old_first = here != plain_home()
    if not swap.can_exchange(Path.home()):
        raise PlaceRefused("the disk your own folder is on cannot switch two folders in one step")
    if os.path.normpath(home_place.chosen_folder(text)) == str(plain_home()):
        return _look_back(source, needs)
    if home_place.own_folder_in(home_place.chosen_folder(text)) == source:
        raise PlaceRefused(f"rlx's files are in {source} already")
    target = home_place.look_at(text, needs=needs)
    return Change(
        "between" if os.path.islink(here) else "out",
        source,
        target.folder,
        target.free,
        target.other_disk,
        disks.volume_id(target.disk) if target.disk is not None else None,
        _name_after(source),
        old_home_first=old_first,
    )


def _look_back(source: Path, needs: int) -> Change:
    if not os.path.islink(plain_home()):
        raise PlaceRefused(f"rlx's files are in {paths.shown(plain_home())} already")
    free = shutil.disk_usage(Path.home()).free
    wanted = max(home_place.LEAST_ROOM, needs + needs // 20)
    if free < wanted:
        raise PlaceRefused(
            f"there is not enough room: {home_place.shown_bytes(free)} free, and rlx needs "
            f"{home_place.shown_bytes(wanted)}"
        )
    return Change("back", source, plain_home(), free, False, None, _name_after(source))


# --- the move -----------------------------------------------------------------------------------


def change_home(
    text: str,
    *,
    needs: int = 0,
    say: Say = lambda line: None,
    progress: Callable[[home_copy.Progress], None] = lambda progress: None,
    stop: Callable[[], bool] = lambda: False,
) -> Changed:
    """Move the home to the folder the person named, pause what runs on it only for the last part,
    and resume it. Raises :class:`PlaceRefused` and :class:`ChangeFailed` with the home as it was,
    :class:`ChangeStopped` when the person stopped the copy."""
    finish_what_broke_off(say)
    found = look_before_moving(text, needs=needs)
    if found.old_home_first:
        say(f"bringing {paths.shown(found.source)} to {paths.shown(plain_home())} first")
        try:
            home_migration.move_home(say=say, pause=True)
        except (home_migration.MigrationRefused, home_migration.MigrationFailed) as exc:
            raise ChangeFailed(exc.reason, list(exc.resumed)) from exc
    try:
        with home_migration._one_at_a_time(str(plain_home()), named=False):
            _tidy_up_after_a_crash(say)
            found = look_before_moving(text, needs=needs)
            _delete_parts(found.folder)
            with _NoTidy() as tidy:
                return _Move(
                    found, say=say, progress=progress, stop=stop, tidy=tidy
                ).move_the_home()
    except home_migration.MigrationRefused as exc:
        raise ChangeFailed(exc.reason, list(exc.resumed)) from exc


class _NoTidy:
    """Tidy's own lock, held while the home moves, as a pass asks only at its start whether one
    does. It is one for the whole machine, and a pass may hold it for an hour, so it is never
    waited for: a pass over this home ends with the home's watcher, which the move stops, and the
    lock is asked for again then (:meth:`take_tidys_lock`)."""

    def __init__(self) -> None:
        self._fd: int | None = None

    def __enter__(self) -> _NoTidy:
        self.take_tidys_lock()
        return self

    def __exit__(self, *_: object) -> None:
        if self._fd is not None:
            with contextlib.suppress(OSError):
                unlock(self._fd)
            os.close(self._fd)
            self._fd = None

    def take_tidys_lock(self) -> None:
        from aisquare.services import tidy

        lock = tidy.pass_lock()
        if lock is None or self._fd is not None:
            return
        try:
            fd = open_lock_file(lock, mode=0o600)
        except OSError:
            return  # a pass could not take it either
        try:
            acquire(fd, wait_s=0)
        except (TimeoutError, OSError):
            os.close(fd)
        else:
            self._fd = fd


class _Move:
    """One move, its lock held by the caller."""

    def __init__(
        self,
        found: Change,
        *,
        say: Say,
        progress: Callable[[home_copy.Progress], None],
        stop: Callable[[], bool],
        tidy: _NoTidy,
    ) -> None:
        self._tidy = tidy
        self._found, self._say = found, _never_in_the_way(say)
        mark = read_mark(plain_home())
        here = plain_home()
        new_id = uuid4().hex
        beside = found.folder.parent
        self._mark = replace(
            mark or Mark(id=new_id, known_as=_known_as()),
            count=(mark.count if mark is not None else 0) + 1,
            computer=disks.computer_id(),
            left=None,
        )
        self.steps = Steps(
            stage="copying",
            way=found.way,
            source=str(found.source),
            folder=str(found.folder),
            part=str(beside / f"{PART}{new_id[:8]}"),
            before=str(found.before),
            id=self._mark.id,
            count=self._mark.count,
            lock=str(home_migration.move_lock_path(str(here), named=False)),
            volume=found.volume,
            listing=str(here.with_name(f"{paths.HOME_NAME}-place-listing")),
        )
        self._progress, self._stop = progress, stop
        self._part = Path(self.steps.part)

    def move_the_home(self) -> Changed:
        found, steps = self._found, self.steps
        _save_steps(steps)
        copy: home_copy.Copy | None = None
        began = False
        try:
            if not found.folder.parent.is_dir():
                steps.made = str(found.folder.parent)
                _save_steps(steps)
                found.folder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._part.mkdir(mode=0o700)
            began = True
            _write_part_mark(self._part, steps)
            _drop_listing(steps)
            copy = home_copy.Copy(
                found.source,
                self._part,
                Path(steps.listing),
                progress=self._progress,
                stop=self._stop,
                rewrite=_by_its_one_name(found.source),
            )
            self._say("copying; everything goes on running")
            copy.first_round()
            return self._switch_over(copy)
        except BaseException as exc:
            if copy is not None:
                copy.close()
            if _switched(steps):
                raise
            left = _undo_the_move(steps)
            if began and not self._part.parent.is_dir():
                left = self._part  # its disk was pulled out
            if isinstance(exc, (home_copy.CopyStopped, KeyboardInterrupt)):
                raise ChangeStopped from exc
            if not isinstance(exc, (ChangeFailed, home_copy.CopyFailed, OSError, sqlite3.Error)):
                raise
            failed = exc if isinstance(exc, ChangeFailed) else ChangeFailed(_why_it_failed(exc))
            if left is not None:
                failed.reason += f". Part of a copy is left in {left}: the next try deletes it"
                failed.args = (failed.reason,)
            raise failed from exc

    # --- the last part -----------------------------------------------------------------------

    def _switch_over(self, copy: home_copy.Copy) -> Changed:
        """Pause, switch, resume. From the first pause on, whatever happens, what was paused is
        resumed on the home as it stands."""
        here = plain_home()
        with _held_off():
            self._stage("pausing")
            paused = home_migration.pause_the_home(here, say=self._say)
            failed: ChangeFailed | None = None
            try:
                self._switch_homes(copy)
            except ChangeFailed as exc:
                failed = exc
            except Exception as exc:  # whatever it is, what was paused comes back
                failed = ChangeFailed(_why_it_failed(exc))
            switched = _switched(self.steps)
            changed = self._after_the_switch(copy) if switched else None
            self._stage("switched" if switched else "copying")
            notes, resumed = home_migration.resume_the_home(paused, here, say=self._say)
            if changed is None:
                assert failed is not None
                failed.resumed = [*notes, *resumed]
                raise failed
            if failed is not None:
                changed.notes.append(f"its last step did not end as it should ({failed.reason})")
            changed.notes += notes
            changed.resumed = resumed
            copy.close()
            _forget_steps(self.steps)
            return changed

    def _stage(self, stage: str) -> None:
        self.steps.stage = stage
        _save_steps(self.steps)

    def _switch_homes(self, copy: home_copy.Copy) -> None:
        self._tidy.take_tidys_lock()
        still = home_migration.what_still_runs()
        if still is not None:
            raise ChangeFailed(still)
        self._stage(home_away.SWITCHING)
        self._say("switching: this is the part in which nothing runs")
        here = plain_home()
        with _store_held(here / os.fsdecode(STORE)) as store:
            copy.second_round(held=frozenset({STORE}) if store is not None else frozenset())
            if store is not None:
                there = self._part / os.fsdecode(STORE)
                there.unlink(missing_ok=True)
                home_copy.copy_database(here / os.fsdecode(STORE), there)
                os.chmod(there, 0o600)
            copy.finish()
            write_mark(self._part, self._mark)  # last: a folder without it is no home
            home_copy.flush(self._part)
            if store is not None:
                _close_for_good(store)
            self._exchange()
            home_copy.flush(here.parent)  # the switch is on the disk before the old store closes
            if store is not None:
                with contextlib.suppress(sqlite3.Error):
                    store.execute("COMMIT")

    def _exchange(self) -> None:
        """``~/.rlx`` from the old folder to the new one, in one step."""
        here, steps, part = plain_home(), self.steps, self._part
        if steps.way == "back":
            swap.exchange(here, part)  # the part's name is the link now
            return
        folder = Path(steps.folder)
        with contextlib.suppress(FileNotFoundError):
            _only_what_a_start_left(folder)
        os.rename(part, folder)
        home_copy.flush(folder)
        if steps.way == "out":
            before = Path(steps.before)
            before.symlink_to(folder, target_is_directory=True)
            swap.exchange(here, before)
            return
        link = _new_link(steps)
        with contextlib.suppress(FileNotFoundError):
            link.unlink()
        link.symlink_to(folder, target_is_directory=True)
        os.replace(link, here)

    def _after_the_switch(self, copy: home_copy.Copy) -> Changed:
        """What the switched home needs before anything runs on it."""
        found, steps = self._found, self.steps
        before = _settle_the_homes(steps, _highest_account())
        changed = Changed(Path(os.path.realpath(plain_home())), before, found.other_disk, copy.left)
        copy.now_at(before, changed.folder)
        try:
            own = frozenset({STORE, os.fsencode(paths.MARK)})
            changed.brought_over = copy.bring_over(copy.changed_since(but=own))
            changed.notes += _both_were_written(copy, before)
        except (home_copy.CopyFailed, OSError, sqlite3.Error) as exc:
            changed.notes.append(
                f"whether anything was written to {paths.shown(changed.before)} at the last moment "
                f"could not be looked at ({_why_it_failed(exc)})"
            )
        changed.notes += follow_the_folder(found.source, changed.folder)
        return changed


def _never_in_the_way(say: Say) -> Say:
    """``say``, where a terminal that was closed never stops a move between two of its steps."""

    def said(line: str) -> None:
        with contextlib.suppress(Exception):
            say(line)

    return said


def _known_as() -> str:
    """The home as project ids have spelled it until now: ``~/.rlx``, or the folder that a link
    the person made themselves led to."""
    here = plain_home()
    if os.path.islink(here):
        return os.path.realpath(here)
    return str(Path(os.path.realpath(here.parent)) / here.name)


def _name_after(source: Path) -> Path:
    """The name the folder the files are in now gets: beside where it is."""
    if os.path.islink(plain_home()):
        return _free_place_beside(source.with_name(f"{home_place.FOLDER}-before"))
    return _free_place_beside(plain_home().with_name(f"{paths.HOME_NAME}-before"))


def _free_place_beside(path: Path) -> Path:
    """``path`` with today's date, and a number from the second one of a day on."""
    name = path.with_name(f"{path.name}-{date.today().isoformat()}")
    for number in range(2, 1000):
        if not os.path.lexists(name):
            return name
        name = path.with_name(f"{path.name}-{date.today().isoformat()}-{number}")
    raise PlaceRefused(f"there are too many old folders beside {path}")


def _by_its_one_name(source: Path) -> Callable[[str], str]:
    """A link's text in the copy: one that names the old folder itself names ``~/.rlx``."""
    old, here = str(source), str(plain_home())

    def to_the_one_name(text: str) -> str:
        return here + text[len(old) :] if text == old or text.startswith(f"{old}/") else text

    return to_the_one_name if old != here else lambda text: text


def _only_what_a_start_left(folder: Path) -> None:
    """Take away ``folder``, which :func:`home_place.look_at` let pass: empty, or with nothing but
    what a start that did not finish and the system leave there."""
    for name in os.listdir(folder):
        if name == paths.MARK or name.startswith("._") or name in (".DS_Store", ".localized"):
            (folder / name).unlink()
    folder.rmdir()


def _why_it_failed(exc: BaseException) -> str:
    if isinstance(exc, OSError):
        return f"{exc.filename or ''}: {exc.strerror or exc}".strip(": ")
    return str(exc) or type(exc).__name__


def _highest_account() -> int:
    from aisquare.core import claude_accounts

    with contextlib.suppress(Exception):
        return max((account.slot for account in claude_accounts.all_managed_accounts()), default=0)
    return 0


@contextlib.contextmanager
def _held_off() -> Iterator[None]:
    """Ctrl-C and a closed terminal wait until the home is switched and what was paused runs."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    names = [name for name in ("SIGINT", "SIGTERM", "SIGHUP") if hasattr(signal, name)]
    before = {
        number: signal.signal(number, signal.SIG_IGN)
        for number in (signal.Signals[name] for name in names)
    }
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


# --- the store ----------------------------------------------------------------------------------


@contextlib.contextmanager
def _store_held(store: Path) -> Iterator[sqlite3.Connection | None]:
    """The old store with its write lock held: whoever writes waits, and finds it closed after
    (:func:`_close_for_good`) or, when the switch failed, as it was."""
    if not store.is_file():
        yield None
        return
    held = sqlite3.connect(store, timeout=30.0, isolation_level=None)
    try:
        held.execute("BEGIN IMMEDIATE")
        try:
            yield held
        finally:
            if held.in_transaction:
                held.execute("ROLLBACK")
    finally:
        held.close()


def _close_for_good(store: sqlite3.Connection) -> None:
    """Triggers that refuse every write, in the transaction that holds the lock: they are there
    once it ends, and not at all when it is rolled back. A program that still has the old store
    open is told so, and loses nothing unsaid."""
    tables = store.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
        "AND sql NOT LIKE 'CREATE VIRTUAL%'"
    ).fetchall()
    for number, (table,) in enumerate(tables):
        quoted = '"' + table.replace('"', '""') + '"'
        for verb in ("INSERT", "UPDATE", "DELETE"):
            store.execute(
                f"CREATE TRIGGER rlx_left_{number}_{verb.lower()} BEFORE {verb} ON {quoted} "
                "BEGIN SELECT RAISE(ABORT, 'rlx keeps its files in another folder now'); END"
            )


def is_closed(store: Path) -> bool:
    """Whether a move closed it (:func:`_close_for_good`)."""
    if not store.is_file():
        return False
    looking = sqlite3.connect(f"{store.absolute().as_uri()}?mode=ro", uri=True, timeout=10.0)
    try:
        return bool(
            looking.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'trigger' AND name LIKE 'rlx_left_%'"
            ).fetchone()
        )
    finally:
        looking.close()


def close_if_open(store: Path) -> None:
    """Close the store of a folder that was left, where the move ended before it could."""
    if not store.is_file() or is_closed(store):
        return
    with _store_held(store) as held:
        if held is not None:
            _close_for_good(held)
            held.execute("COMMIT")


def open_the_store_again(store: Path) -> None:
    """Take those triggers away, where there are any: the folder is the home, or is again."""
    if not is_closed(store):
        return
    held = sqlite3.connect(store, timeout=30.0, isolation_level=None)
    try:
        held.execute("BEGIN IMMEDIATE")
        for (name,) in held.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger' AND name LIKE 'rlx_left_%'"
        ).fetchall():
            held.execute(f'DROP TRIGGER "{name}"')
        held.execute("COMMIT")
    finally:
        held.close()


# --- the steps, and a run that broke off --------------------------------------------------------


def _write_part_mark(part: Path, steps: Steps) -> None:
    body = {"version": _VERSION, "home": str(plain_home()), "computer": disks.computer_id()}
    body |= {"id": steps.id, "count": steps.count}
    write_replacing(part / PART_MARK, json.dumps(body) + "\n", keep_mode=False, owner_only=True)


def _is_part_of_a_copy(folder: Path) -> bool:
    """Whether ``folder`` is a copy of this home that was never switched to: by what is in it, and
    by where ``~/.rlx`` leads."""
    if folder.is_symlink() or not folder.is_dir():
        return False
    found = paths.read_small_object(folder / PART_MARK)
    if found is None or os.path.realpath(folder) == os.path.realpath(plain_home()):
        return False
    return (found.get("home"), found.get("computer")) == (str(plain_home()), disks.computer_id())


def _delete_part(folder: Path) -> None:
    """Delete it, the file that says what it is last of all: one that is broken off goes on."""
    if not _is_part_of_a_copy(folder):
        _delete_what_was_begun(folder)
        return
    for entry in os.scandir(folder):
        if entry.name == PART_MARK:
            continue
        if entry.is_dir(follow_symlinks=False):
            remove_tree(Path(entry.path))
        else:
            os.unlink(entry.path)
    (folder / PART_MARK).unlink(missing_ok=True)
    folder.rmdir()


def _delete_what_was_begun(folder: Path) -> None:
    """A part that ended before it said what it is: one with nothing in it but tries at that."""
    if not folder.name.startswith(PART) or folder.is_symlink() or not folder.is_dir():
        return
    held = list(folder.iterdir())
    if all(PART_MARK in one.name and one.is_file() and not one.is_symlink() for one in held):
        for one in held:
            one.unlink()
        folder.rmdir()


def _delete_parts(folder: Path) -> None:
    """Every part of a copy of this home where the next one is made: one whose disk was pulled
    out while it was written could not be deleted then."""
    with contextlib.suppress(OSError):
        for one in (folder, *folder.parent.glob(f"{PART}*")):
            _delete_part(one)


def _save_steps(steps: Steps) -> None:
    body = json.dumps(asdict(steps), indent=1) + "\n"
    write_replacing(paths.place_steps_path(), body, keep_mode=False, owner_only=True)


def read_steps() -> Steps | None:
    """How far a move is that runs or broke off; ``None`` for none, or one of a later release."""
    found = paths.read_small_object(paths.place_steps_path())
    if found is None or found.get("version") != _VERSION:
        return None
    try:
        known: dict[str, Any] = {name: found[name] for name in Steps.__dataclass_fields__}
    except KeyError:
        return None
    return Steps(**known)


def _drop_listing(steps: Steps) -> None:
    if steps.listing:
        Path(steps.listing).unlink(missing_ok=True)


def _forget_steps(steps: Steps) -> None:
    _drop_listing(steps)
    paths.place_steps_path().unlink(missing_ok=True)


def _switched(steps: Steps) -> bool:
    """Whether ``~/.rlx`` is the new home: asked of itself, never of the steps file."""
    here = plain_home()
    if steps.way == "back":
        if os.path.islink(here):
            return False
    elif not os.path.islink(here) or os.readlink(here) != steps.folder:
        return False
    mark = read_mark(here)
    return mark is not None and (mark.id, mark.count) == (steps.id, steps.count)


def _settle_the_homes(steps: Steps, highest: int = 0) -> Path:
    """The notes of a home that was switched: the small file says where it is, the old folder has
    its name and its mark. Each is done once, however often this runs. Where the old folder
    is."""
    (plain_home() / PART_MARK).unlink(missing_ok=True)
    place = read_place()
    if steps.way == "back":
        paths.place_record_path().unlink(missing_ok=True)
        part = Path(steps.part)
        if part.is_symlink():
            part.unlink()  # the link that ~/.rlx was, never what it leads to
    else:
        highest = max(highest, place.highest if place is not None else 0)
        write_place(Place(Path(steps.folder), steps.id, steps.count, steps.volume, highest))
    before, source = Path(steps.before), Path(steps.source)
    if steps.way != "out" and not os.path.lexists(before) and source.is_dir():
        with contextlib.suppress(OSError):
            os.rename(source, before)
    left = before if before.is_dir() and not before.is_symlink() else source
    mark = read_mark(left)
    if left.is_dir() and (mark is None or mark.left is None):
        mark = mark or Mark(steps.id, steps.count - 1)
        with contextlib.suppress(OSError):
            write_mark(left, replace(mark, left=datetime.now(UTC).date().isoformat()))
    now = read_mark(plain_home())
    if now is not None and str(left) not in now.older:
        write_mark(plain_home(), replace(now, older=(*now.older, str(left))))
    with contextlib.suppress(sqlite3.Error):
        close_if_open(left / os.fsdecode(STORE))
    return left


def _undo_the_move(steps: Steps) -> Path | None:
    """Nothing of a move that was not made: the copy goes, under either of its names, and what was
    prepared for the switch. What could not be deleted, if anything: its disk is gone."""
    here, before = plain_home(), Path(steps.before)
    links = [before] if steps.way == "out" else [_new_link(steps)]
    for link in links:
        if link.is_symlink():
            link.unlink()
    if steps.stage != "copying":
        with contextlib.suppress(sqlite3.Error):
            open_the_store_again(here / os.fsdecode(STORE))
    left = None
    for copy in (Path(steps.part), Path(steps.folder)):
        try:
            _delete_part(copy)
        except OSError:
            left = copy
    if steps.made:
        with contextlib.suppress(OSError):
            os.rmdir(steps.made)
    _forget_steps(steps)
    return left


def _new_link(steps: Steps) -> Path:
    here = plain_home()
    return here.with_name(f"{here.name}-new-{steps.id[:8]}")


def remove_tree(folder: Path) -> None:
    """Delete a copy, folders nobody may write in included."""

    def open_and_again(act: Callable[..., Any], path: str, exc: object) -> None:
        with contextlib.suppress(OSError):
            os.chmod(os.path.dirname(path), 0o700)
            os.chmod(path, 0o700)
            act(path)

    if folder.is_dir():
        shutil.rmtree(folder, onerror=open_and_again)


def left_by_a_crash() -> Steps | None:
    """The steps of a move that broke off; ``None`` while one runs."""
    steps = read_steps()
    if steps is None or paths.home_of()[0] != plain_home() or is_locked(Path(steps.lock)):
        return None
    return steps


def switched_by_a_crash() -> bool:
    """Whether one broke off behind the switch: what it paused, and what was written at the last
    moment, still wait for it to be finished."""
    steps = left_by_a_crash()
    return steps is not None and _switched(steps)


def _tidy_up_after_a_crash(say: Say) -> bool:
    """Finish or undo what a move that broke off left, its lock held by the caller: whether there
    was one."""
    steps = read_steps()
    if steps is None or home_away.not_there() is not None:
        return False  # with the disk away nobody can say which home is whole
    if not _switched(steps):
        say("taking away the part of a copy an earlier run left")
        _undo_the_move(steps)
        return True
    say("finishing the move an earlier run made")
    before = _settle_the_homes(steps, _highest_account())
    if steps.listing and Path(steps.listing).is_file() and before.is_dir():
        with contextlib.suppress(home_copy.CopyFailed, OSError, sqlite3.Error):
            copy = home_copy.Copy(
                before,
                Path(os.path.realpath(plain_home())),
                Path(steps.listing),
                rewrite=_by_its_one_name(Path(steps.source)),
            )
            try:
                own = frozenset({STORE, os.fsencode(paths.MARK)})
                for name in copy.bring_over(copy.changed_since(but=own)):
                    say(f"{name} was written at the last moment, and came along")
                for line in _both_were_written(copy, before):
                    say(line)
            finally:
                copy.close()
    follow_the_folder(Path(steps.source), Path(os.path.realpath(plain_home())))
    _forget_steps(steps)
    return True


def _both_were_written(copy: home_copy.Copy, before: Path) -> list[str]:
    """What was written in both folders, by name: the home's own stays, the other is where it is."""
    return [
        f"{name} was written in both folders: the home keeps its own, and the other is in "
        f"{paths.shown(before)}"
        for name in copy.kept
    ]


def mend() -> None:
    """A home in use whose store is closed is opened: after a move that broke off, or for a folder
    that a move left behind and the person took back by hand, which is the home from here on. Asked
    at the start of a command where ``home_away.needs_mending`` says so."""
    here, steps = plain_home(), read_steps()
    if steps is not None:
        if left_by_a_crash() is not None and not _switched(steps):
            open_the_store_again(here / os.fsdecode(STORE))
        return
    mark = read_mark(here)
    if mark is None or mark.left is None:
        return
    open_the_store_again(here / os.fsdecode(STORE))
    home_migration._forget_pause(here)  # what ran on the day it was left has gone on since
    place = read_place() if not here.is_symlink() else None
    count = max(mark.count, 0 if place is None else place.count) + 1
    numbers = max(mark.numbers_from, 0 if place is None else place.highest + 1)
    write_mark(here, replace(mark, left=None, count=count, numbers_from=numbers))
    home_place.set_the_record_aside(place)


def finish_what_broke_off(say: Say = lambda line: None) -> bool:
    """Finish or undo a move that broke off; what it paused is for ``home_migration.move_home`` to
    resume, whose record is in the home, whichever folder that is. ``False``: there was none."""
    if left_by_a_crash() is None:
        return False
    with home_migration._one_at_a_time(str(plain_home()), named=False):
        return _tidy_up_after_a_crash(say)


def use_older(folder: Path) -> Path:
    """The folder the home left on a known day is the home again, in place of one whose disk is
    gone: the person asked for it by that day. What is on the disk is left alone."""
    here, place, away = plain_home(), read_place(), home_away.why_no_home()
    if away is None or away.kind == "moving":
        raise PlaceRefused("rlx's files are there again" if away is None else away.said)
    mark = read_mark(folder)
    if mark is None or folder.is_symlink() or folder.parent != here.parent:
        raise PlaceRefused(f"{folder} does not hold an older copy of rlx's files")
    open_the_store_again(folder / os.fsdecode(STORE))
    home_migration._forget_pause(folder)
    above = 0 if place is None else place.highest + 1
    count = max(mark.count, 0 if place is None else place.count) + 1
    numbers = max(mark.numbers_from, above)
    if here.is_symlink():
        swap.exchange(here, folder)
        folder.unlink()  # the link, never what it leads to
    else:
        os.rename(folder, here)
    write_mark(here, replace(mark, left=None, count=count, numbers_from=numbers))
    home_place.set_the_record_aside(place)
    return here


# --- what goes by the folder's real name --------------------------------------------------------


def follow_the_folder(old: Path, new: Path) -> list[str]:
    """What an agent files under the home's real folder, led to the new one: Codex's trust in
    rlx's hooks, and Claude Code's conversations of the sessions that work in the home. Notes of
    what could not be done; nothing here stops a move."""
    from aisquare.services import lifecycle

    notes = []
    try:
        done, _left = lifecycle.refresh_recorded()
        notes += [
            f"the hooks in {paths.shown(one.config_dir)} were not written again: {one.error}"
            for one in done
            if not one.ok
        ]
    except Exception as exc:
        notes.append(f"the hooks were not written again ({_why_it_failed(exc)})")
    with contextlib.suppress(Exception):
        _follow_conversations(old, new)
    return notes


def _claude_homes() -> list[Path]:
    from aisquare.core import claude_accounts

    return [account.config_dir for account in claude_accounts.list_accounts()]


def _follow_conversations(old: Path, new: Path) -> None:
    """Claude Code finds a conversation by the real folder its session ran in. Those of the
    captain and of *Your week* run in the home: their folders get a second name."""
    from aisquare.core.claude_sharing import memory_key

    here = plain_home()
    inside = [
        folder.relative_to(here)
        for folder in (here, paths.your_week_dir(), paths.captain_dir())
        if folder == here or here in folder.parents
    ]
    for account in _claude_homes():
        projects = account / "projects"
        for part in inside:
            was, now = memory_key(old / part), memory_key(new / part)
            if was == now or not (projects / was).is_dir() or os.path.lexists(projects / now):
                continue
            with contextlib.suppress(OSError):
                (projects / now).symlink_to(was, target_is_directory=True)
