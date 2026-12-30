"""The real program a test links into a PATH of its own: never one kept in the real home.

Tests that run a shell script on a narrowed PATH (stand-ins first, then a folder of the real
tools the script is written in terms of) link each tool into that folder. ``shutil.which``'s
answer is the first on the developer's PATH, and an agent of rlx's fleet runs with a wrapper of
``rm`` first there, kept in the developer's real rlx home. Linking it is a reach into the real
home, which the suite's guard refuses (``tests/keychain_guard``): every test of
``test_codex_plugin.py`` and ``test_install_script_handoff.py`` failed in its setup, run from a
fleet agent's shell, and passed in CI, whose PATH holds no such wrapper.

:func:`real_tool` looks past every program the guard refuses, to the next on PATH: the
system's own, as CI finds it.
"""

from __future__ import annotations

import os
import shutil

from tests.keychain_guard import rlx_keychain_guard


def real_tool(name: str) -> str | None:
    """Where ``name`` is found on PATH, the first not under the real home the suite's guard
    refuses (``rlx_keychain_guard.home_refused``); ``None`` when there is none."""
    for folder in os.environ.get("PATH", os.defpath).split(os.pathsep):
        if not folder:
            continue
        found = shutil.which(name, path=folder)
        if found is not None and not rlx_keychain_guard.home_refused(found):
            return found
    return None
