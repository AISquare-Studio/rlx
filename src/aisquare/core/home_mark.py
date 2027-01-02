"""Which home is which: two small files, written once rlx's home has been in a folder of the
person's choice (0.10.8, ``services.home_place``).

- ``place.json`` in the home (``core.paths.MARK``, :class:`Mark`): its id, how many times it has
  moved, the name it is known by and the computer it belongs to;
- ``~/.rlx-place.json`` beside ``~/.rlx`` (:class:`Place`): the folder it leads to, and the id and
  the count that were there. It is there only while the home is elsewhere, and can be read while
  its disk is away.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from aisquare.core import paths
from aisquare.core.atomic import write_replacing

_VERSION = 1


@dataclass(frozen=True)
class Mark:
    """Which home a folder holds."""

    id: str
    count: int = 1
    """How many places it has had: raised at each move, so the folder it left is told from the
    one it lives in."""
    known_as: str = ""
    """The name everything in it is spelled from: ``/Users/name/.rlx``."""
    computer: str | None = None
    """The computer it belongs to (``core.disks.computer_id``)."""
    left: str | None = None
    """When the home moved away from this folder, if it did: what is here is the old one."""
    numbers_from: int = 0
    """The lowest number a new account may take: a home started anew goes on above the accounts
    of the one it follows, whose logins the system still keeps by their numbers."""
    older: tuple[str, ...] = ()
    """The folders it has left on its way, as far as they may be there still."""
    put_back: str | None = None
    """The moment the person went on from these files, which the home had left: agents that were
    in them may still run, started from the files that were in use until then."""


@dataclass(frozen=True)
class Place:
    """Where the home is, as ``~/.rlx-place.json`` keeps it."""

    folder: Path
    id: str
    count: int = 1
    volume: str | None = None
    """The disk it is on (``core.disks.volume_id``)."""
    highest: int = 0
    """The highest number an account of this home has had (:attr:`Mark.numbers_from`)."""


def _whole(value: object) -> int:
    return value if isinstance(value, int) else 0


def read_mark(home: Path) -> Mark | None:
    """Which home is in the folder ``home``; ``None`` where none says so."""
    found = paths.read_small_object(home / paths.MARK) or {}
    which, count = found.get("id"), found.get("count")
    computer, left = found.get("computer"), found.get("left")
    older, put_back = found.get("older"), found.get("put_back")
    if not isinstance(which, str):
        return None
    return Mark(
        id=which,
        count=_whole(count),
        known_as=str(found.get("known_as") or ""),
        computer=computer if isinstance(computer, str) else None,
        left=left if isinstance(left, str) else None,
        numbers_from=_whole(found.get("numbers_from")),
        older=tuple(one for one in older if isinstance(one, str))
        if isinstance(older, list)
        else (),
        put_back=put_back if isinstance(put_back, str) else None,
    )


def put_back_at(home: Path) -> datetime | None:
    """:attr:`Mark.put_back` of the home; ``None`` for one whose files were never put back."""
    mark = read_mark(home)
    try:
        return datetime.fromisoformat(mark.put_back) if mark and mark.put_back else None
    except ValueError:
        return None


def write_mark(home: Path, mark: Mark) -> None:
    _write_small(home / paths.MARK, {"version": _VERSION, **asdict(mark)})


def read_place(record: Path | None = None) -> Place | None:
    """Where ``~/.rlx`` leads, by the file beside it; ``None`` for a home that is not elsewhere.
    ``record``: another file of that kind, kept of a home the person started without."""
    found = paths.read_small_object(record or paths.place_record_path()) or {}
    folder, which = found.get("folder"), found.get("id")
    count, volume = found.get("count"), found.get("volume")
    if not isinstance(folder, str) or not isinstance(which, str):
        return None
    return Place(
        folder=Path(folder),
        id=which,
        count=_whole(count),
        volume=volume if isinstance(volume, str) else None,
        highest=_whole(found.get("highest")),
    )


def write_place(place: Place, record: Path | None = None) -> None:
    """``record``: as in :func:`read_place`."""
    _write_small(
        record or paths.place_record_path(),
        {"version": _VERSION, **asdict(place), "folder": str(place.folder)},
    )


def records_kept_aside() -> list[Path]:
    """The small files of the homes the person went on without, which are where they were."""
    return sorted(Path.home().glob(f"{paths.HOME_NAME}-place-*.json"))


def record_kept_aside(place: Place) -> Path:
    return Path.home() / f"{paths.HOME_NAME}-place-{place.id}.json"


def _write_small(path: Path, body: dict[str, Any]) -> None:
    write_replacing(path, json.dumps(body, indent=1) + "\n", keep_mode=False, owner_only=True)


def note_account_number(slot: int) -> None:
    """Keep the highest account number beside the link, where a home started anew without this
    one's disk can read it. Nothing to do for a home that is not elsewhere."""
    place = read_place()
    if place is not None and slot > place.highest:
        write_place(replace(place, highest=slot))


def first_account_number(lowest: int) -> int:
    """The lowest number a new account of this home may take, at least ``lowest``."""
    mark = read_mark(paths.aisquare_home())
    return lowest if mark is None else max(lowest, mark.numbers_from)
