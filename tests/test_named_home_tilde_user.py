"""PH1: a home variable naming a user this machine does not have (``RLX_HOME=~nosuchuser/x``)
no longer raises.

``Path.expanduser`` raises RuntimeError for such a ``~user``, so ``paths.named_home`` did too:
every ``rlx`` command ended in a traceback, the status line printed nothing, and one such
variable in another process's environment cost the instance scan its whole look. The value is
now kept as written (``paths.expand_user``). Read as written it is a relative path, which a
command would make in its working directory, so whatever would use it says in one line that it
cannot, and makes nothing.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from datetime import timedelta
from pathlib import Path, PurePath, PureWindowsPath

import pytest
from typer.testing import CliRunner

from aisquare import statusline
from aisquare.cli.app import app
from aisquare.core import instance_scan, orchestrator, paths
from aisquare.services import diagnostics, service_login

NO_USER = "rlx-ph1-nosuchuser"
AS_WRITTEN = f"~{NO_USER}/x"

VARIABLES = pytest.mark.parametrize("variable", [paths.RLX_HOME_ENV, paths.HOME_ENV_VAR])
"""Each case for ``RLX_HOME`` and for its twin, ``AISQUARE_HOME``, the name before it."""

REFUSAL = (
    "✗ cannot use the rlx home: {variable} is " + AS_WRITTEN + ", which names a user this "
    "machine does not have; set {variable} to ~/… for your own home, or to a full path"
)


@pytest.fixture(autouse=True)
def _pathlib_cannot_expand_it() -> None:
    """The premise, checked rather than assumed: pathlib raises for this ``~user``. Every POSIX
    system without the user does; Windows may guess a sibling of the user's own folder."""
    try:
        expanded = Path(AS_WRITTEN).expanduser()
    except RuntimeError:
        return
    pytest.skip(f"this machine expands {AS_WRITTEN} to {expanded}")


@pytest.fixture
def cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty working directory, where a home read as written would be made."""
    here = tmp_path / "cwd"
    here.mkdir()
    monkeypatch.chdir(here)
    return here


@pytest.fixture
def named(variable: str, monkeypatch: pytest.MonkeyPatch) -> str:
    """This process's home named ``~nosuchuser/x`` by ``variable`` alone."""
    monkeypatch.delenv(paths.RLX_HOME_ENV, raising=False)
    monkeypatch.setenv(variable, AS_WRITTEN)
    return variable


# --- the reading -------------------------------------------------------------------------------


@VARIABLES
def test_a_home_variable_naming_an_unknown_user_is_kept_as_written(variable: str) -> None:
    assert paths.named_home({variable: AS_WRITTEN}) == Path(AS_WRITTEN)


@VARIABLES
def test_a_home_variable_naming_your_own_home_or_a_full_path_reads_as_before(
    variable: str, tmp_path: Path
) -> None:
    assert paths.named_home({variable: "~/x"}) == Path.home() / "x"
    assert paths.named_home({variable: str(tmp_path / "x")}) == tmp_path / "x"


@VARIABLES
def test_this_process_s_home_reads_as_written_and_ensure_home_makes_nothing(
    named: str, cwd: Path
) -> None:
    assert paths.aisquare_home() == Path(AS_WRITTEN)
    with pytest.raises(paths.NoSuchUsersHome) as raised:
        paths.ensure_home()
    # A path, spelt the platform's way: ~rlx-ph1-nosuchuser\x on Windows (integration-1).
    assert Path(raised.value.filename) == Path(AS_WRITTEN)
    assert list(cwd.iterdir()) == []


# --- the first caller: rlx's CLI ---------------------------------------------------------------


@VARIABLES
def test_rlx_says_in_one_line_that_it_cannot_use_the_home_and_makes_nothing(
    named: str, cwd: Path, runner: CliRunner
) -> None:
    """``config set`` writes its file under the home without ``ensure_home``: refused only
    there, it would make ``./~nosuchuser/x/config.toml``."""
    result = runner.invoke(
        app, ["config", "set", "explainability.proxy_url", "http://127.0.0.1:9191"]
    )

    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr.splitlines() == [REFUSAL.format(variable=named)]
    assert list(cwd.iterdir()) == []


@pytest.mark.parametrize("spelt", [Path, PureWindowsPath], ids=["this-platform", "as-on-windows"])
@VARIABLES
def test_the_refusal_quotes_the_variable_as_written_however_its_path_is_spelt(
    named: str,
    spelt: type[PurePath],
    cwd: Path,
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Integration-1 (run 47128976639): on Windows the refusal quoted the home as its path is
    spelt there, ``~rlx-ph1-nosuchuser\\x``, not as the person wrote it. Here the variable is
    read into a path spelt as Windows spells it, on any platform: the refusal still quotes the
    variable's own text. For each home variable: one that read ``RLX_HOME`` alone fell back to
    the path as spelt for its twin, and only the Windows spelling shows it (#7875 NIT 1)."""
    monkeypatch.setattr(paths, "named_home", lambda environment=None: spelt(AS_WRITTEN))

    result = runner.invoke(app, ["config", "list"])

    assert isinstance(result.exception, SystemExit), result.exception
    assert (result.exit_code, result.stdout) == (1, "")
    assert result.stderr.splitlines() == [REFUSAL.format(variable=named)]
    assert list(cwd.iterdir()) == []


FULL = "<a full path>"
"""Stands for a full path under the test's own folder, which this home may be made in."""


@pytest.mark.parametrize(
    ("variables", "refused_by"),
    [
        pytest.param(
            {paths.RLX_HOME_ENV: AS_WRITTEN, paths.HOME_ENV_VAR: FULL},
            paths.RLX_HOME_ENV,
            id="RLX_HOME-is-read-before-a-good-AISQUARE_HOME",
        ),
        pytest.param(
            {paths.RLX_HOME_ENV: "", paths.HOME_ENV_VAR: AS_WRITTEN},
            paths.HOME_ENV_VAR,
            id="an-empty-RLX_HOME-is-unset",
        ),
        pytest.param(
            {paths.RLX_HOME_ENV: FULL, paths.HOME_ENV_VAR: AS_WRITTEN},
            None,
            id="a-good-RLX_HOME-leaves-AISQUARE_HOME-unread",
        ),
    ],
)
def test_the_refusal_names_the_variable_rlx_read_the_home_from(
    variables: dict[str, str],
    refused_by: str | None,
    cwd: Path,
    tmp_path: Path,
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both variables may be set, each by its own shell rc. rlx reads ``RLX_HOME`` first and an
    empty one as unset; the refusal names the variable it read, so its way out is the one that
    works. An unknown user's home in the variable it does not read costs nothing."""
    for variable, value in variables.items():
        monkeypatch.setenv(variable, str(tmp_path / "home") if value == FULL else value)

    result = runner.invoke(app, ["config", "list"])

    if refused_by is None:
        assert result.exit_code == 0, (result.exception, result.output)
    else:
        assert isinstance(result.exception, SystemExit), result.exception
        assert (result.exit_code, result.stdout) == (1, "")
        assert result.stderr.splitlines() == [REFUSAL.format(variable=refused_by)]
    assert list(cwd.iterdir()) == []


@pytest.mark.parametrize("variable", [paths.RLX_HOME_ENV])
def test_under_json_the_refusal_is_home_not_creatable(
    named: str, cwd: Path, runner: CliRunner
) -> None:
    result = runner.invoke(app, ["--json", "config", "list"])

    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 1
    assert json.loads(result.stdout) == {
        "error": "home_not_creatable",
        "hint": f"set {named} to ~/… for your own home, or to a full path",
        "detail": "names a user this machine does not have",
    }
    assert list(cwd.iterdir()) == []


@pytest.mark.parametrize("variable", [paths.RLX_HOME_ENV])
def test_a_hook_does_nothing_and_says_nothing(named: str, cwd: Path, runner: CliRunner) -> None:
    """As on a home part-way through its move: no agent is held up by its hook."""
    result = runner.invoke(app, ["hook", "session-start"], input="{}")

    assert (result.exit_code, result.output) == (0, ""), result.exception
    assert list(cwd.iterdir()) == []


@pytest.mark.parametrize("variable", [paths.RLX_HOME_ENV])
def test_a_help_page_is_still_read(named: str, cwd: Path, runner: CliRunner) -> None:
    result = runner.invoke(app, ["config", "--help"])

    assert result.exit_code == 0, result.output
    assert "Usage" in result.output
    assert list(cwd.iterdir()) == []


# --- the other readers of a home variable ------------------------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="the scan is skipped on Windows")
def test_an_asq_whose_home_names_an_unknown_user_costs_the_scan_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another process's environment: the asq on ``~nosuchuser/x`` cannot be told apart from
    this home's (its home is relative to a working directory not ours to read), so it counts as
    this home's, and the other one is still found. It raised, and the look found neither."""
    asq = "/Users/u/.local/share/uv/tools/aisquare-cli/bin/python /Users/u/.local/bin/asq"
    lines = [
        f"{4242:>7} {1:>6} {'02:00:00':>11} {'ttys004':<8} {asq}",
        f"{4243:>7} {1:>6} {'01:00:00':>11} {'ttys005':<8} {asq}",
    ]
    monkeypatch.setattr(instance_scan, "_ps", lambda: "\n".join(lines) + "\n")
    monkeypatch.setattr(
        instance_scan,
        "_environment",
        lambda process: {"AISQUARE_HOME": AS_WRITTEN} if process.pid == 4243 else None,
    )

    assert [ui.pid for ui in instance_scan.unregistered_uis(set())] == [4242, 4243]


ELSEWHERE = os.path.abspath("/tmp/rlx-ph1-another-home")
"""Another home, absolute and never made: only a process's environment names it."""


@pytest.mark.skipif(sys.platform == "win32", reason="the scan is skipped on Windows")
@pytest.mark.parametrize(
    ("variables", "on_this_home"),
    [
        pytest.param({paths.RLX_HOME_ENV: ELSEWHERE}, False, id="RLX_HOME-elsewhere"),
        pytest.param(
            {paths.RLX_HOME_ENV: AS_WRITTEN, paths.HOME_ENV_VAR: ELSEWHERE},
            True,
            id="RLX_HOME-names-an-unknown-user",
        ),
    ],
)
def test_another_process_s_rlx_home_is_read_before_its_aisquare_home_and_home(
    variables: dict[str, str], on_this_home: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A live process's own environment, read as ``named_home`` reads it: ``RLX_HOME`` first.

    macOS's ``ps -E`` read took only ``AISQUARE_HOME`` and ``HOME``, so an asq on
    ``RLX_HOME=<elsewhere>`` beside this home's ``AISQUARE_HOME`` was judged on this home: the
    instance gate refused beside it, and a home move waited on it. ``RLX_HOME=~nosuchuser/x``
    was never read there: judged by its ``AISQUARE_HOME``, it counted as another home's, where
    such a home cannot be told apart from this one (it is relative to a working directory not
    ours to read). Linux's ``/proc`` read had all three."""
    monkeypatch.delenv(paths.RLX_HOME_ENV, raising=False)
    assert os.environ.get(paths.HOME_ENV_VAR), "the suite names this home by AISQUARE_HOME"
    environment = {k: v for k, v in os.environ.items() if k != paths.RLX_HOME_ENV}
    environment.update(variables)

    def as_ps_says(pid: int) -> instance_scan._Process:
        command = subprocess.run(
            ["ps", "-ww", "-p", str(pid), "-o", "command="],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        return instance_scan._Process(pid, 1, timedelta(minutes=5), None, command)

    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], env=environment)
    try:
        process = as_ps_says(other.pid)
        assert instance_scan._on_this_home(process) is on_this_home
        assert instance_scan._environment(process) == {
            key: environment[key]
            for key in (paths.RLX_HOME_ENV, paths.HOME_ENV_VAR, "HOME")
            if key in environment
        }
    finally:
        other.kill()
        other.wait()


def test_the_service_reads_an_unknown_users_home_as_a_named_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(paths.RLX_HOME_ENV, AS_WRITTEN)

    assert service_login.named_home() == Path(AS_WRITTEN)


def test_the_status_line_prints_its_line_and_keeps_no_record_there(
    monkeypatch: pytest.MonkeyPatch, cwd: Path
) -> None:
    """The status line reads the variables itself (it may not import ``core.paths``)."""
    monkeypatch.setenv(paths.RLX_HOME_ENV, AS_WRITTEN)
    payload = {"session_id": "s1", "cwd": os.fspath(cwd), "model": {"id": "claude-opus-5-5"}}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)

    assert statusline.home() == Path(AS_WRITTEN)
    assert statusline.main([]) == 0
    assert out.getvalue().strip()
    assert list(cwd.iterdir()) == []


def test_a_team_hub_naming_an_unknown_user_is_ignored_with_its_warning(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``AISQUARE_TEAM_HUB``, read by every team command: kept as written it is a relative hub,
    ignored with its one warning, as any relative hub is. It raised in every one of them."""
    monkeypatch.setattr(orchestrator, "_WARNED_HUBS", set())
    here = tmp_path / "project"
    here.mkdir()
    monkeypatch.delenv(orchestrator.TEAM_HUB_ENV_VAR, raising=False)
    unhubbed = orchestrator.team_project(here)
    hub = f"~{NO_USER}/hub"
    monkeypatch.setenv(orchestrator.TEAM_HUB_ENV_VAR, hub)

    assert orchestrator.team_hub() is None
    assert orchestrator.team_project(here) == unhubbed
    said = " ".join(capsys.readouterr().err.split())
    assert (
        f"⚠ AISQUARE_TEAM_HUB={hub!r} names a user this machine does not have. Read as a "
        "RELATIVE path, it resolves to whatever directory each command runs in"
    ) in said
    assert " so " not in said.split(" — ")[0], "one plain sentence, no chain of so's"


def test_doctor_reads_an_unknown_users_hub_and_gh_folder_as_written(
    monkeypatch: pytest.MonkeyPatch, cwd: Path
) -> None:
    """The fleet server's environment (another process's) may pin such a hub, and this one's
    may name ``gh``'s folder so: each is read as written, where doctor ended in a traceback."""
    assert diagnostics._resolved(Path(f"~{NO_USER}/hub")) == cwd.resolve() / f"~{NO_USER}" / "hub"
    monkeypatch.setenv("GH_CONFIG_DIR", f"~{NO_USER}/gh")
    assert diagnostics._gh_config_dir() == Path(f"~{NO_USER}/gh")
    monkeypatch.delenv("GH_CONFIG_DIR")
    monkeypatch.setenv("XDG_CONFIG_HOME", f"~{NO_USER}/config")
    assert diagnostics._gh_config_dir() == Path(f"~{NO_USER}/config/gh")
