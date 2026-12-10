"""Where the home is, held to the one table rlxd is held to too (#74).

``rlxd/tests/fixtures/home-rule.json`` lists the cases: a fresh machine, only ``~/.aisquare``,
only ``~/.rlx``, both, each variable, and each spelling of ``~/.aisquare`` a variable may use.
Here rlx's rule (``paths.home_of``) must resolve each to the table's home;
``rlxd/crates/rlxd/tests/home_rule.rs`` holds ``rlxd_client::Home`` and the real
``rlxd here`` to the same homes, and Windows' pipe name to the expected home's. So rlx, rlxd
and the app name one home. And rlx names its home to every rlxd it runs, so the two cannot
part even if a rule drifts."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from aisquare.cli import connectors as connectors_cli
from aisquare.core import paths, spawn
from aisquare.services import upgrade_daemons

TABLE = Path(__file__).resolve().parents[1] / "rlxd" / "tests" / "fixtures" / "home-rule.json"


def _table() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(TABLE.read_text(encoding="utf-8"))
    return loaded


#: The cases rlx resolves otherwise on Windows since 0.10.3, whose ``core/paths.py`` (SH5b)
#: tells a link only by ``os.lstat``'s ``S_ISLNK`` and ``DirEntry.is_symlink``: a junction,
#: which :func:`_link` makes there, is neither. Each names a junction to ``~/.aisquare``
#: (there or not), which only following it tells apart from a home of its own, so rlx answers
#: the alias. rlxd's rule (``std::fs::metadata``) still follows it. The table's other links
#: answer the same blind to them: a variable spelt as ``~/.aisquare`` is it by its spelling,
#: ``~/.rlx`` named is the default either way, and a link elsewhere is its own home either way;
#: its loop of links is POSIX-only. Strict: main's fix, once synced, fails these marks.
WINDOWS_JUNCTION_CASES = (
    "a link to ~/.aisquare is ~/.aisquare",
    "a link to ~/.aisquare while it is not there is the default",
)
WINDOWS_JUNCTION_XFAIL = pytest.mark.xfail(
    sys.platform == "win32",
    reason=(
        "0.10.3 regression: core/paths.py does not count a Windows junction as a link "
        "(is_symlink/S_ISLNK are False for one); reported to the 0.10.3 manager 2026-12-09; "
        "remove when main's fix syncs"
    ),
    strict=True,
)


def _cases() -> list[Any]:
    return [
        pytest.param(
            case,
            id=case["name"],
            marks=WINDOWS_JUNCTION_XFAIL if case["name"] in WINDOWS_JUNCTION_CASES else (),
        )
        for case in _table()["cases"]
    ]


def _user_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """``tmp_path/user``, this test's user's home directory, as both rlx and ``~`` read it,
    with no home variable set."""
    user = tmp_path / "user"
    user.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(user))
    for name in (paths.RLX_HOME_ENV, paths.HOME_ENV_VAR):
        monkeypatch.delenv(name, raising=False)
    return user


def _link(link: Path, target: Path) -> None:
    """A link at ``link`` to the folder ``target``, there or not: a symbolic link, or on
    Windows a junction (``mklink /J``), which any user may make."""
    if sys.platform == "win32":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True)
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.mark.parametrize("case", _cases())
def test_rlx_resolves_every_case_to_the_tables_home(
    case: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if case.get("unix_only") and sys.platform == "win32":
        pytest.skip("a loop of links, which only symbolic links make")
    if sys.version_info < tuple(int(part) for part in case.get("min_python", "3").split(".")):
        pytest.skip(f"holds from Python {case['min_python']} on")
    user = _user_home(tmp_path, monkeypatch)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    for folder in case["made"]:
        (tmp_path / folder).mkdir(parents=True)
    for link, target in case.get("links", {}).items():
        _link(tmp_path / link, tmp_path / target)
    monkeypatch.chdir(tmp_path / case.get("cwd", "user"))

    def spelled(text: str) -> str:
        return text.replace("{user}", str(user)).replace("{elsewhere}", str(elsewhere))

    env = {name: spelled(value) for name, value in case["env"].items()}
    home = case["home"]
    expected = user / home[2:] if home.startswith("~/") else Path(spelled(home))

    found = paths.home_of(env, user_home=user)[0]
    assert (found if found.is_absolute() else Path.cwd() / found) == expected


def test_the_table_has_every_kind_of_case() -> None:
    """A fresh machine, each folder alone, both, each variable, and a variable naming
    ``~/.aisquare``: the cases #74 names, so a shortened table fails here."""
    cases = _table()["cases"]
    made = [sorted(case["made"]) for case in cases if not case["env"]]
    assert [] in made
    assert ["user/.aisquare"] in made
    assert ["user/.rlx"] in made
    assert ["user/.aisquare", "user/.rlx"] in made
    for name in (paths.RLX_HOME_ENV, paths.HOME_ENV_VAR):
        named = [case["env"][name] for case in cases if case["env"].get(name)]
        assert any("{elsewhere}" in value for value in named), name
        assert any(".aisquare" in value for value in named), name
    # Both set: the first that is not empty is read, even when it names ~/.aisquare.
    both = [case["env"] for case in cases if all(case["env"].values()) and len(case["env"]) == 2]
    for name in (paths.RLX_HOME_ENV, paths.HOME_ENV_VAR):
        assert any(env[name].endswith("/.aisquare") for env in both), name
    # And each spelling the rule must read as ~/.aisquare.
    spellings = [value for case in cases for value in case["env"].values()]
    for spelling in ("~/.aisquare", "{user}/.aisquare/", "{user}/./.aisquare", "/../.aisquare"):
        assert any(spelling in value for value in spellings), spelling
    assert any("user/.aisquare" in case.get("links", {}).values() for case in cases), "a link"
    # A relative variable, read from ~ and from another folder (a hook's, say).
    assert {case.get("cwd") for case in cases} >= {"user", "elsewhere"}


def test_the_windows_junction_marks_hold_exactly_the_cases_named() -> None:
    """:data:`WINDOWS_JUNCTION_XFAIL` marks exactly :data:`WINDOWS_JUNCTION_CASES`, by name: a
    renamed case would leave its mark, and the strict check, on none. And those are exactly
    the table's cases Windows runs (not POSIX-only) whose variable names a link to
    ``~/.aisquare``: the ones whose answer there depends on a junction being read as a link,
    so a new such case is marked too."""
    marked = [param.id for param in _cases() if WINDOWS_JUNCTION_XFAIL in param.marks]
    assert marked == list(WINDOWS_JUNCTION_CASES)

    def names_an_alias(case: dict[str, Any]) -> bool:
        links = [
            link for link, target in case.get("links", {}).items() if target == "user/.aisquare"
        ]
        spelt = {"{" + link.replace("/", "}/", 1) for link in links}  # user/alias: {user}/alias
        return not case.get("unix_only") and not spelt.isdisjoint(case["env"].values())

    assert [case["name"] for case in _table()["cases"] if names_an_alias(case)] == list(
        WINDOWS_JUNCTION_CASES
    )


def test_each_pipe_row_hashes_its_home_as_rlxd_does() -> None:
    """Windows' pipe, ``\\\\.\\pipe\\rlxd-<hash>``: the first 16 hex digits of the SHA-256 of
    the home's path as UTF-8 (``Home::pipe_name``, which home_rule.rs checks on the same
    rows). The rows' homes are not there, so each is hashed as written."""
    for row in _table()["pipes"]:
        assert not Path(row["home"]).exists(), row
        digest = hashlib.sha256(row["home"].encode("utf-8")).hexdigest()[:16]
        assert row["pipe"] == "\\\\.\\pipe\\rlxd-" + digest, row


def test_rlxd_env_names_the_home_rlx_reads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """On a machine with only ``~/.aisquare`` and no variable, rlx's home is ``~/.aisquare``,
    and every rlxd it runs is told so by both names."""
    user = _user_home(tmp_path, monkeypatch)
    (user / ".aisquare").mkdir()
    env = spawn.rlxd_env({"KEEP": "1"})
    assert env == {
        "KEEP": "1",
        paths.RLX_HOME_ENV: str(user / ".aisquare"),
        paths.HOME_ENV_VAR: str(user / ".aisquare"),
    }
    named = spawn.rlxd_env({paths.HOME_ENV_VAR: str(tmp_path / "h")})
    assert named[paths.RLX_HOME_ENV] == named[paths.HOME_ENV_VAR] == str(tmp_path / "h")


def test_rlxd_env_names_a_relative_home_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A relative ``AISQUARE_HOME`` is read from this rlx's folder, so rlxd is told it whole:
    as written, rlxd would read it from its own."""
    _user_home(tmp_path, monkeypatch)
    (tmp_path / "work").mkdir()
    monkeypatch.chdir(tmp_path / "work")
    env = spawn.rlxd_env({paths.HOME_ENV_VAR: "h"})
    whole = str(Path.cwd() / "h")
    assert env[paths.RLX_HOME_ENV] == env[paths.HOME_ENV_VAR] == whole


def test_every_rlxd_rlx_runs_is_told_its_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """rlxd's command line (``upgrade``'s and ``connectors``'), and rlxd started again after an
    upgrade, each get ``RLX_HOME``; ``watch`` and ``serve``, rlx's own, read the home as this
    rlx does and are started as they were."""
    user = _user_home(tmp_path, monkeypatch)
    (user / ".rlx").mkdir()
    home = str(user / ".rlx")
    envs: list[tuple[str, dict[str, str]]] = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        envs.append((argv[1], kwargs["env"]))
        if kwargs.get("text"):
            return subprocess.CompletedProcess(argv, 0, "{}", "")
        return subprocess.CompletedProcess(argv, 0, b"{}", b"")  # connectors' reads bytes (#777)

    def popen(argv: list[str], **kwargs: Any) -> None:
        envs.append((argv[0], kwargs["env"]))

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "Popen", popen)
    upgrade_daemons.Rlxd(("rlxd",))._run("status")
    upgrade_daemons.spawn_detached(["rlxd", "serve", "--detach"], None, kind="rlxd")
    upgrade_daemons.spawn_detached(["rlx", "watch"], None, kind="watch")
    connectors_cli.run_rlxd(["rlxd", "call", "connectors.list"])

    told = {what: env.get(paths.RLX_HOME_ENV) for what, env in envs}
    assert told == {"status": home, "rlxd": home, "rlx": None, "call": home}
