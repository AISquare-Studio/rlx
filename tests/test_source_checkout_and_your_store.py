"""A source checkout never upgrades the account's own store unasked.

One read with a branch's ``.venv/bin/rlx`` gave a store in use the branch's schema, for every
rlx on the machine. The refusal is before the first write, and never says to move the file aside.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import paths, store
from aisquare.core.store import SCHEMA_VERSION, SourceWouldUpgrade, open_store
from aisquare.services import diagnostics

runner = CliRunner()


@pytest.fixture
def own(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The account's own home, stood in by a scratch one, with a store one step behind."""
    monkeypatch.setattr(paths, "account_home", lambda: tmp_path)
    home = tmp_path / paths.HOME_NAME
    for name in (paths.RLX_HOME_ENV, paths.HOME_ENV_VAR):
        monkeypatch.setenv(name, str(home))
    monkeypatch.delenv(store.UPGRADE_FROM_SOURCE_ENV, raising=False)
    assert paths.aisquare_home() == home
    home.mkdir()
    raw = sqlite3.connect(paths.db_path())
    for step in range(SCHEMA_VERSION - 1):
        store._run_step(raw, step)
    raw.execute(f"PRAGMA user_version = {SCHEMA_VERSION - 1}")
    raw.commit()
    raw.close()
    return home


def _inside() -> tuple[int, list[tuple[object, ...]]]:
    raw = sqlite3.connect(paths.db_path())
    try:
        [(version,)] = raw.execute("PRAGMA user_version").fetchall()
        return version, raw.execute("SELECT * FROM sqlite_master").fetchall()
    finally:
        raw.close()


def test_it_is_left_as_it_was_and_the_words_say_what_to_run(own: Path) -> None:
    before = _inside()
    assert before[0] == SCHEMA_VERSION - 1
    with pytest.raises(SourceWouldUpgrade):
        open_store()

    for command in (["status"], ["team", "log"], ["board"]):
        said = runner.invoke(app, command)
        words = " ".join(said.output.split())
        assert said.exit_code == 1, (command, words)
        assert "source checkout" in words and "Nothing was changed" in words, (command, words)
        assert paths.RLX_HOME_ENV in words and store.UPGRADE_FROM_SOURCE_ENV in words
        assert "aside" not in words and ".broken" not in words, "nothing is damaged"
    machine = runner.invoke(app, ["--json", "team", "log"])
    assert "aside" not in machine.output and store.UPGRADE_FROM_SOURCE_ENV in machine.output
    assert json.loads(machine.output)["error"] == "store_unopenable"

    row = diagnostics._check_database()
    assert (row.name, row.status) == ("database", "fail") and "source checkout" in row.detail
    assert row.fix and store.UPGRADE_FROM_SOURCE_ENV in row.fix and "aside" not in row.fix
    assert _inside() == before


def test_a_store_at_this_version_that_lacks_a_step_is_left_too(own: Path) -> None:
    """Another branch's step of the same number: opening it would add this one's beside it."""
    raw = sqlite3.connect(paths.db_path())
    raw.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    raw.close()
    before = _inside()
    with pytest.raises(SourceWouldUpgrade):
        open_store()
    assert _inside() == before


def test_told_to_it_upgrades(own: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(store.UPGRADE_FROM_SOURCE_ENV, "1")
    open_store().close()
    assert _inside()[0] == SCHEMA_VERSION
    monkeypatch.delenv(store.UPGRADE_FROM_SOURCE_ENV)
    open_store().close()  # nothing left to upgrade, so nothing to ask


def test_an_installed_rlx_upgrades_it(own: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store, "_source_checkout", lambda: None)
    open_store().close()
    assert _inside()[0] == SCHEMA_VERSION


def test_any_other_home_is_upgraded(
    own: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(paths, "account_home", lambda: tmp_path / "somebody")
    open_store().close()
    assert _inside()[0] == SCHEMA_VERSION


def test_a_first_store_is_made(own: Path) -> None:
    paths.db_path().unlink()
    open_store().close()
    assert _inside()[0] == SCHEMA_VERSION


@pytest.mark.parametrize("link", [False, True])
def test_the_accounts_own_home_by_either_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, link: bool
) -> None:
    monkeypatch.setattr(paths, "account_home", lambda: tmp_path)
    new, old = tmp_path / paths.HOME_NAME, tmp_path / paths.OLD_HOME_NAME
    new.mkdir()
    if link:
        try:
            old.symlink_to(new)
        except OSError:
            pytest.skip("no links here")
    assert paths.is_the_accounts_own(new)
    assert paths.is_the_accounts_own(old)
    assert not paths.is_the_accounts_own(tmp_path)
    assert not paths.is_the_accounts_own(tmp_path / "work" / paths.HOME_NAME)


def test_what_a_source_checkout_is(tmp_path: Path) -> None:
    assert store._source_checkout() == Path(__file__).resolve().parents[1]
    installed = tmp_path / "lib" / "python3.13" / "site-packages" / "aisquare" / "core" / "store.py"
    assert store._source_checkout(str(installed)) is None
    unpacked = tmp_path / "src" / "aisquare" / "core" / "store.py"
    assert store._source_checkout(str(unpacked)) is None, "no project beside it"
    (tmp_path / "pyproject.toml").touch()
    assert store._source_checkout(str(unpacked)) == tmp_path
