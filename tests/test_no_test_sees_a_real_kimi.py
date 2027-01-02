"""Decision 107: the suite is hermetic about Kimi Code; a developer with ``kimi`` installed
gets what CI gets.

rlx names the ``kimi`` it finds, its version and its home's hooks wherever it lists the agents, so
a developer's own ``kimi`` changed 23 results CI never sees: the Claude-only differential, the
Codex sign-in's install stand-in, the SSH refusal. ``conftest.no_real_kimi``
takes it off PATH, for every test and its children, but where a test asks for ``real_kimi``:
the native Kimi suite alone.

As ``tests/test_conftest_is_hermetic.py`` does for the shell's variables, this module dirties
the machine FIRST. A module-scoped fixture puts a "real" ``kimi`` on PATH, beside another
program, before the function-scoped autouse runs, so "``kimi`` is gone and its neighbour is not"
is evidence of the cleaning, not of a runner that never had one.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aisquare.cli import accounts as accounts_cli
from aisquare.cli.app import app
from aisquare.core import claude_accounts as core
from aisquare.services import claude_accounts as service
from aisquare.services import handoff
from tests import fakebin
from tests.conftest import kimi_free_path, may_ask_for_real_kimi

#: A program beside the developer's ``kimi``, as ``node`` is beside an npm-installed one.
NEIGHBOUR = "zq-neighbour-of-kimi"


@pytest.fixture(scope="module", autouse=True)
def developers_bin(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """A ``kimi`` and its neighbour first on PATH for this module, put there before conftest's
    function-scoped autouse runs (module scope is instantiated first)."""
    folder = tmp_path_factory.mktemp("developers-bin")
    fakebin.executable_fake(folder, "kimi", posix="echo real kimi", windows="echo real kimi")
    fakebin.executable_fake(folder, NEIGHBOUR, posix="echo here", windows="echo here")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("PATH", os.pathsep.join([str(folder), os.environ.get("PATH", "")]))
        yield folder


def test_no_test_finds_the_machines_kimi_and_its_neighbour_still_resolves(
    developers_bin: Path,
) -> None:
    assert shutil.which("kimi", path=str(developers_bin)) is not None  # it is there
    assert shutil.which("kimi") is None
    neighbour = shutil.which(NEIGHBOUR)
    assert neighbour is not None
    if sys.platform != "win32":  # a link to the developer's own program, in its place
        assert Path(neighbour).resolve() == (developers_bin / NEIGHBOUR).resolve()
        child = subprocess.run(
            ["sh", "-c", "command -v kimi"], capture_output=True, text=True, timeout=30
        )
        assert child.returncode != 0 and child.stdout == ""  # nor do its children


def test_what_rlx_offers_is_what_a_machine_without_kimi_shows(fake_home: Path) -> None:
    """Every surface reads as on CI: Kimi Code is offered, as Codex is (0.10.8), and is not
    installed, has no account and takes no hand-over."""
    overview = service.overview()
    listed = json.loads(CliRunner().invoke(app, ["--json", "accounts", "list"]).output)

    assert "kimi" in core.offered_agents()
    assert "kimi" in accounts_cli._other_agents_choice(overview)
    install = overview.installs["kimi"]
    assert (install.installed, install.binary, install.version) == (False, None, None)
    assert listed["installs"]["kimi"]["installed"] is False
    assert "kimi" not in {row.account.agent for row in overview.accounts}
    assert "kimi" not in handoff.other_agents("codex")


def test_a_stand_in_a_test_puts_on_path_is_still_found(
    fake_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hiding is of the machine's ``kimi``: one a test puts there itself is found, and
    listed as installed."""
    stand_in = fakebin.executable_fake(
        tmp_path / "bin", "kimi", posix="exit 0", windows="exit /b 0"
    )
    fakebin.prepend_to_path(stand_in.parent, monkeypatch)

    found = shutil.which("kimi")
    assert found is not None and Path(found).parent == stand_in.parent
    assert service.overview().installs["kimi"].installed


def test_a_path_without_kimi_is_kept_as_it_is(tmp_path: Path) -> None:
    """Directories with no ``kimi`` stay, in their places; one with it is its shadow."""
    plain, other, with_kimi = tmp_path / "plain", tmp_path / "other", tmp_path / "with-kimi"
    for folder in (plain, other):
        folder.mkdir()
    fakebin.executable_fake(with_kimi, "kimi", posix="exit 0", windows="exit /b 0")
    shadows = tmp_path / "shadows"

    assert kimi_free_path(os.pathsep.join([str(plain), str(other)]), shadows) == os.pathsep.join(
        [str(plain), str(other)]
    )
    cleaned = kimi_free_path(os.pathsep.join([str(plain), str(with_kimi), str(other)]), shadows)
    first, middle, last = cleaned.split(os.pathsep)
    assert (first, last) == (str(plain), str(other)) and middle != str(with_kimi)
    assert shutil.which("kimi", path=cleaned) is None


def test_only_the_native_kimi_suite_may_ask_for_the_real_kimi() -> None:
    """``real_kimi`` is the native Kimi suite's opt-in, which its module asks for; a test in
    any other file that asks fails at setup."""
    assert may_ask_for_real_kimi("test_kimi_native.py")
    assert not may_ask_for_real_kimi(Path(__file__).name)
    assert not may_ask_for_real_kimi("test_claude_native.py")
    native = Path(__file__).with_name("test_kimi_native.py").read_text(encoding="utf-8")
    assert 'pytest.mark.usefixtures("real_kimi")' in native
