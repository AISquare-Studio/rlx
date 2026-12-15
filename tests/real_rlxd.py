"""The real rlxd binary, run in a fresh home: tests/test_daemon_registry.py's (4.1) and
tests/test_app_contract.py's rlxd rows (7.1, 1.3).

``RLXD_BIN`` names the binary; ``.github/workflows/rlxd.yml`` sets it to the one its job
built. The tests skip when ``RLXD_BIN`` is unset, so the Python suite, which builds no
Rust, passes without it, unless ``RLXD_INTEROP_REQUIRED`` is set (rlxd.yml sets it): then
a missing binary fails instead. ``RLXD_BIN`` set to a file that is not there always fails.

Its own module, not test_daemon_registry.py's, because that file imports the contract
suite's rlxd tests (so rlxd.yml's interop step runs them), and the contract suite needs
this fixture: one importing the other both ways would be a cycle.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

INTEROP = "rlxd_interop"
"""The marker of every test that runs the real rlxd: ``pytest -m rlxd_interop`` is all of
them, and no other. ``tests/conftest.py`` sets it from the fixtures that give one
(:func:`gives_the_real_rlxd`); a test that asks :func:`_rlxd` itself marks itself, and fails
there when it is not marked."""

_marked = False
"""Whether the test that runs now has the marker (``pytest_runtest_setup``)."""


def gives_the_real_rlxd(fixture: Any) -> Any:
    """Says a fixture gives its test the real rlxd: put under ``@pytest.fixture``."""
    fixture.gives_the_real_rlxd = True
    return fixture


def note_the_marker(item: pytest.Item) -> None:
    global _marked
    _marked = item.get_closest_marker(INTEROP) is not None


def mark_if_it_runs_rlxd(item: pytest.Item) -> None:
    found = getattr(getattr(item, "_fixtureinfo", None), "name2fixturedefs", {})
    if any(
        getattr(one.func, "gives_the_real_rlxd", False) for all_ in found.values() for one in all_
    ):
        item.add_marker(INTEROP)


# Read at import: the suite's autouse fixtures clear what they call ambient, not these.
_RLXD_BIN = os.environ.get("RLXD_BIN") or None
_REQUIRED = bool(os.environ.get("RLXD_INTEROP_REQUIRED"))

#: rlx's config in the fixture's home: no rlx run there, such as the brain rlxd starts,
#: sends the daily active ping or reaches the API (#83). rlxd starts what it runs from a
#: cleared environment, so nothing this suite sets for its own processes (``DO_NOT_TRACK``,
#: a network guard) reaches them; every rlx in the home reads this file. Its ``api_url`` is
#: a closed port on this machine. An rlx without the ping ignores the key.
RLX_CONFIG = (
    "# rlxd's tests (#83): no rlx in a test home sends the active ping, or reaches the API.\n"
    'api_url = "http://127.0.0.1:9"\n'
    "\n"
    "[sharing]\n"
    "active_ping = false\n"
)


def _rlxd() -> Path:
    if not _marked:
        pytest.fail(f"this test runs the real rlxd: mark it @pytest.mark.{INTEROP}")
    if _RLXD_BIN is None:
        if _REQUIRED:
            pytest.fail("RLXD_INTEROP_REQUIRED is set, but RLXD_BIN names no rlxd binary")
        pytest.skip("RLXD_BIN is unset: rlxd.yml runs this with the rlxd it built")
    path = Path(_RLXD_BIN)
    if not path.is_file():
        pytest.fail(f"RLXD_BIN={_RLXD_BIN} is not a file")
    return path


class Rlxd:
    """The rlxd binary, run in one fresh home."""

    def __init__(self, binary: Path, home: Path) -> None:
        self.binary = binary
        self.home = home

    def run(self, *args: str) -> subprocess.CompletedProcess[str]:
        """``rlxd <args>`` in this home, its output read as UTF-8: what rlxd writes on every
        platform, not the locale's code page (cp1252 on Windows)."""
        env = {**os.environ, "AISQUARE_HOME": str(self.home)}
        env["RLXD_CLAUDE_BIN"] = str(self.home / "no-claude")
        env["RLXD_RLX_BIN"] = rlx_program()
        env.pop("RLX_HOME", None)
        return subprocess.run(
            [str(self.binary), *args],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
            check=False,
        )

    def start(self) -> tuple[int, int]:
        """Starts rlxd, which returns once its brain runs: rlxd's pid and the brain's."""
        started = self.run("serve", "--detach")
        assert started.returncode == 0, started
        data = json.loads(started.stdout)["data"]
        pid, brain = data["pid"], data["brain"].get("pid")
        assert isinstance(pid, int)
        assert isinstance(brain, int), data["brain"]
        return pid, brain


def rlx_program() -> str:
    """This checkout's ``rlx`` console script: the program rlxd runs as its brain, and the
    one the app runs. In sysconfig's scripts folder, ``<prefix>\\Scripts`` on Windows (CI's
    ``uv pip install --system``), or beside the interpreter, where a venv has both."""
    folders = (sysconfig.get_path("scripts"), str(Path(sys.executable).parent))
    found = shutil.which("rlx", path=os.pathsep.join(folders))
    assert found, f"no rlx in {' or '.join(folders)}"
    return found


@pytest.fixture
@gives_the_real_rlxd
def rlxd(monkeypatch: pytest.MonkeyPatch) -> Iterator[Rlxd]:
    """rlxd in a fresh home with a short path, as a Unix socket's path must fit about 100
    bytes (pytest's tmp_path on macOS does not). Python's registry reads that home."""
    binary = _rlxd()
    home = Path(tempfile.mkdtemp(prefix="rlxd-"))
    (home / "config.toml").write_text(RLX_CONFIG, encoding="utf-8")
    monkeypatch.setenv("AISQUARE_HOME", str(home))
    monkeypatch.delenv("RLX_HOME", raising=False)
    try:
        yield Rlxd(binary, home)
    finally:
        Rlxd(binary, home).run("stop")
        shutil.rmtree(home, ignore_errors=True)
