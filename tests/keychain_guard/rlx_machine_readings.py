"""A child of the run reads the suite's machine, never this one (TP2).

conftest's autouse fixtures give the run's own process a machine of the suite's: plenty of
memory (``roomy_memory``: ``memory.headroom``), an idle CPU and a cool die (``calm_machine``:
``load.cpu_load``, ``load.thermal``), and no listing of this Mac's processes
(``unread_file_events``: ``file_events._sample``). A child the run starts imports its own copies:
the installer's doctor, an ``aisquare --json doctor``, a ``fleet gate``. Those read this
machine. On a Mac up for days, with fseventsd at 6.6 GB (the doctor warns from 1 GB) and
memory pressure at warn, the installer's doctor listed "file events", then "fleet capacity", as
unexpected, and two tests that expect no warning failed there alone (#8060). ``file_events``
runs ``ps`` and ``top`` by their absolute paths, so a stand-in first on ``PATH`` never reaches it.

The guard's ``sitecustomize`` installs this in every child that inherits the run's
``PYTHONPATH``. A finder first on ``sys.meta_path`` waits for each module in
:data:`STAND_INS`, lets it load as it would, and then replaces those functions with the
fixtures' answers. A child that never imports one imports nothing more for it.

``RLX_TESTS_FILE_EVENTS`` names a stand-in sample, ``top -stats pid,command,mem``'s output, for
a test to give its children. Unset, a child's ``_sample`` answers ``None``: unread, as
in-process. A child never asks macOS to restart the service, and never lists processes to
say what an agent left running (``services.leftovers``, FS1).
Not a test module.
"""

from __future__ import annotations

import importlib.abc
import importlib.machinery
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

LISTING_VAR = "RLX_TESTS_FILE_EVENTS"
"""A file whose text a child's ``file_events._sample`` answers with, as ``top`` prints it."""


def file_events_listing() -> str | None:
    """What a child's ``file_events._sample`` answers: the one :data:`LISTING_VAR` names, or
    ``None`` (unread) when it names none or the file cannot be read."""
    listing = os.environ.get(LISTING_VAR)
    if not listing:
        return None
    try:
        return Path(listing).read_text(encoding="utf-8")
    except OSError:
        return None


STAND_INS: dict[str, Callable[[ModuleType], dict[str, Callable[[], Any]]]] = {
    "aisquare.core.file_events": lambda module: {"_sample": file_events_listing},
    "aisquare.services.file_events": lambda module: {
        "_ask_macos": lambda: (1, "a test's child never asks macOS"),
    },
    "aisquare.services.leftovers": lambda module: {"_listing": lambda: None},
    "aisquare.core.memory": lambda module: {
        "headroom": lambda: module.Headroom(65_536, 131_072, "normal", None, "test"),
    },
    "aisquare.core.load": lambda module: {
        "cpu_load": lambda: module.CpuLoad(0.5, 8, None),
        "thermal": lambda: module.Thermal(0, "test"),
    },
}
"""For each module, given it once it has loaded, the functions that replace its own: conftest's
``unread_file_events``, ``roomy_memory`` and ``calm_machine``, the same answers."""


def stand_in(module: ModuleType) -> None:
    """Replace ``module``'s functions with :data:`STAND_INS`' answers."""
    for name, answer in STAND_INS[module.__name__](module).items():
        setattr(module, name, answer)


class _ThenStandIn(importlib.abc.Loader):
    """The module's own loader, then :func:`stand_in`. Anything else asked of it (its source,
    its file name) is the module's own loader's answer."""

    def __init__(self, loader: importlib.abc.Loader) -> None:
        self._loader = loader

    def create_module(self, spec: importlib.machinery.ModuleSpec) -> ModuleType | None:
        return self._loader.create_module(spec)

    def exec_module(self, module: ModuleType) -> None:
        self._loader.exec_module(module)
        stand_in(module)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._loader, name)


class _Finder(importlib.abc.MetaPathFinder):
    """Finds nothing itself: for a module in :data:`STAND_INS` it asks the finders after it
    and wraps the spec they find in :class:`_ThenStandIn`."""

    def find_spec(
        self,
        fullname: str,
        path: Sequence[str] | None,
        target: ModuleType | None = None,
    ) -> importlib.machinery.ModuleSpec | None:
        if fullname not in STAND_INS:
            return None
        for finder in sys.meta_path:
            if finder is self or not hasattr(finder, "find_spec"):
                continue
            spec = finder.find_spec(fullname, path, target)
            if spec is None:
                continue
            if spec.loader is not None:
                spec.loader = _ThenStandIn(spec.loader)
            return spec
        return None


def install() -> None:
    """Put the finder first on ``sys.meta_path``, once; a module already imported gets its
    stand-ins now."""
    if not any(isinstance(finder, _Finder) for finder in sys.meta_path):
        sys.meta_path.insert(0, _Finder())
    for name in STAND_INS:
        loaded = sys.modules.get(name)
        if loaded is not None:
            stand_in(loaded)
