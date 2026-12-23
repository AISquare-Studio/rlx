"""``tests.real_tools``: the real program a test links into a PATH of its own.

An agent of rlx's fleet runs with a wrapper of ``rm`` first on its PATH, kept in the
developer's real rlx home. The tests that link ``shutil.which``'s answer into a folder of real
tools linked that wrapper, and the suite's guard refused it: every test of
``test_codex_plugin.py`` and ``test_install_script_handoff.py`` failed in its setup, run from a
fleet agent's shell. Each probe here aims the guard at a scratch "real home" of its own, as
``test_no_test_reaches_the_real_home.py`` does, so a broken guard or helper would reach a file
the test wrote, never the developer's.
"""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.fakebin import executable_fake
from tests.keychain_guard import rlx_keychain_guard as guard
from tests.real_tools import real_tool


@pytest.fixture
def wrapped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Path, Path]]:
    """A scratch "real home" whose rlx home keeps a wrapper of ``rm``, as a fleet agent's does,
    first on PATH, and a system folder with the real one after it: the wrapper and the real
    ``rm``. The guard is aimed at that home for the test, and the run's put back after."""
    home = tmp_path / "real-home"
    wrapper = executable_fake(
        home / ".rlx" / "accounts" / "claude" / "3" / "rm-guard" / "0a1b",
        "rm",
        posix='exec /bin/rm "$@"',
        windows="del %*",
    )
    system = executable_fake(tmp_path / "system", "rm", posix="exit 0", windows="exit /b 0")
    monkeypatch.setenv("PATH", os.pathsep.join([str(wrapper.parent), str(system.parent)]))
    before = guard.snapshot()
    guard.configure(guard.guarded_paths(home, {}), [], real_home=home)
    try:
        yield wrapper, system
    finally:
        guard.restore(before)


def _is(found: str | None, path: Path) -> bool:
    """``found`` names ``path``, compared as the system compares paths: on Windows in any case,
    where ``shutil.which`` spells the extension as ``PATHEXT`` does (``rm.CMD`` for the file
    ``rm.cmd``: windows-py3.12, run 50305156592), and the guard reads it the same way."""
    return found is not None and os.path.normcase(found) == os.path.normcase(str(path))


def test_a_tool_wrapped_in_the_real_home_is_the_next_one_on_path(
    wrapped: tuple[Path, Path], tmp_path: Path
) -> None:
    wrapper, system = wrapped
    assert _is(shutil.which("rm"), wrapper), "the premise: shutil.which finds the wrapper"
    assert guard.home_refused(shutil.which("rm") or ""), "which the guard refuses to link"

    found = real_tool("rm")

    assert found is not None and _is(found, system)
    if sys.platform != "win32":  # a link needs a privilege on Windows: its tests make none
        tools = tmp_path / "tools"
        tools.mkdir()
        (tools / "rm").symlink_to(found)  # the guard, aimed at the scratch home, lets it be
        assert _is(str((tools / "rm").resolve()), system.resolve())


def test_a_tool_kept_only_in_the_real_home_is_not_found(
    wrapped: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    wrapper, _ = wrapped
    monkeypatch.setenv("PATH", str(wrapper.parent))

    assert _is(shutil.which("rm"), wrapper)
    assert real_tool("rm") is None


def test_with_no_wrapper_it_is_what_shutil_which_finds(
    wrapped: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, system = wrapped
    monkeypatch.setenv("PATH", str(system.parent))

    assert real_tool("rm") == shutil.which("rm")
    assert _is(real_tool("rm"), system)
    assert real_tool("no-such-tool-anywhere") is None
