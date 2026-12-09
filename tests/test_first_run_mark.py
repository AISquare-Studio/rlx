"""ON1: a home's first run opens on the repo pick; a home holding anything resumes.

The one rule (``services.first_run_mark``): ``init --first-run-if-new``, the installer's, marks
a home whose store holds no project row and no live agent, before it registers anything. The
app opens Welcome while the mark is pending, a project listed or not, until an agent has run in
the home. ``init --no-project`` registers nothing: an install from ``~`` listed ``~`` (G2).

The app half is driven as ``test_manager_tab_is_home.py`` drives it: the real store in the
isolated home, ``list_agents`` scripted, tmux held to the test's own socket.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from textual.pilot import Pilot
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.cli.ui import app as ui_app
from aisquare.cli.ui.views.project import ProjectView
from aisquare.core import paths
from aisquare.core.selfcli import CliResult
from aisquare.core.store import SqliteStore, store_session
from aisquare.models import ProjectInfo
from aisquare.services import first_run_mark, onboarding
from aisquare.services import project as project_service
from tests.test_ui_shell import PRIVATE_SOCKET, Script, drive, fleet_app, seed, settle, status
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script

no_real_tmux = _no_real_tmux
script = _script


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder the installer runs in: a git repository (a ``.git`` folder is enough for
    rlx's root walk), the working directory."""
    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    monkeypatch.chdir(root)
    return root


@pytest.fixture
def plain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A working directory that is no repository: ``~`` for an install run from there."""
    folder = tmp_path / "plain"
    folder.mkdir()
    monkeypatch.chdir(folder)
    return folder


def _init(runner: CliRunner, *args: str) -> dict[str, Any]:
    result = runner.invoke(app, ["--json", "init", "--no-service", *args])
    assert result.exit_code == 0, result.output
    report: dict[str, Any] = json.loads(result.stdout)
    return report


def _mark() -> str | None:
    with store_session() as store:
        return store.ui_state(first_run_mark.KEY)


def _listed() -> list[ProjectInfo]:
    with store_session() as store:
        return store.list_projects(include_forgotten=True)


# --- init ---------------------------------------------------------------------------------


def test_the_installers_init_marks_a_new_home_and_registers_the_repo(
    runner: CliRunner, repo: Path
) -> None:
    report = _init(runner, "--first-run-if-new", str(repo))

    assert report["first_run"] is True
    assert _mark() == first_run_mark.PENDING
    assert report["project"]["root"] == str(repo.resolve())
    assert [p.root for p in _listed()] == [repo.resolve()]


def test_without_the_flag_init_never_marks_a_home(runner: CliRunner, repo: Path) -> None:
    """``init`` from the command line, the sandbox kit's seeds and every test: no mark."""
    report = _init(runner, str(repo))

    assert report["first_run"] is False
    assert _mark() is None


def test_a_home_holding_a_project_is_never_marked(runner: CliRunner, repo: Path) -> None:
    """An existing user re-running the installer resumes: one row is enough."""
    _init(runner, str(repo))

    report = _init(runner, "--first-run-if-new", str(repo))

    assert report["first_run"] is False
    assert _mark() is None


@pytest.mark.parametrize("kind", ["forgotten", "captured"])
def test_a_forgotten_or_captured_project_is_a_home_holding_something(
    runner: CliRunner, tmp_path: Path, plain: Path, kind: str
) -> None:
    project = ProjectInfo(id="prj_old", root=tmp_path / "old")
    with store_session() as store:
        if kind == "forgotten":
            store.onboard_project(project)
            store.forget_project(project.id)
        else:
            store.ensure_project(project)  # a session's own capture: never onboarded

    report = _init(runner, "--first-run-if-new", "--no-project")

    assert report["first_run"] is False
    assert _mark() is None


def test_an_ended_agent_row_whose_project_row_is_gone_is_a_home_holding_something(
    runner: CliRunner, tmp_path: Path, plain: Path
) -> None:
    """The design's rule (ON1 section 3): new means no fleet-agent row, ended ones included,
    whatever became of its project. No product path leaves such a row (a purge deletes the
    project's rows with it), so it is made by hand here, as the tester's probe made it."""
    (project,) = seed(tmp_path, ("prj_a", "alpha", None))
    agent = status(project.id, "manager", "manager", "working").agent
    with store_session() as store:
        store.upsert_fleet_agent(agent)
        store.end_fleet_agent(agent.id, ended_by="stopped")
        assert isinstance(store, SqliteStore)
        store._conn.execute("DELETE FROM project WHERE id = ?", (project.id,))  # no API does
        store._conn.commit()
        assert store.list_projects(include_forgotten=True) == []
        assert first_run_mark.home_is_new(store) is False
        assert first_run_mark.has_had_an_agent(store) is True

    report = _init(runner, "--first-run-if-new", "--no-project")

    assert report["first_run"] is False
    assert _mark() is None


def test_the_mark_is_written_before_the_repo_is_registered(
    runner: CliRunner, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An install stopped between the two still opens on the pick: registered first, the
    re-run would read a home holding a project, and resume a first-timer."""

    def stopped(*_: object, **__: object) -> None:
        raise RuntimeError("the install was stopped here")

    monkeypatch.setattr(project_service, "onboard_on_purpose", stopped)

    result = runner.invoke(app, ["--json", "init", "--no-service", "--first-run-if-new"])

    assert result.exit_code != 0
    assert _mark() == first_run_mark.PENDING
    assert _listed() == []


def test_a_rerun_on_a_pending_home_keeps_it_pending(runner: CliRunner, repo: Path) -> None:
    """The person quit before picking and runs the installer again: still their first run."""
    _init(runner, "--first-run-if-new", str(repo))

    report = _init(runner, "--first-run-if-new", str(repo))

    assert report["first_run"] is True
    assert _mark() == first_run_mark.PENDING


def test_a_finished_first_run_is_never_marked_again(runner: CliRunner, plain: Path) -> None:
    _init(runner, "--first-run-if-new", "--no-project")
    with store_session() as store:
        first_run_mark.end_first_run(store)

    report = _init(runner, "--first-run-if-new", "--no-project")

    assert report["first_run"] is False
    assert _mark() == first_run_mark.DONE


def test_an_installed_cli_whose_home_holds_no_row_is_a_first_run_that_resets_nothing(
    runner: CliRunner, plain: Path
) -> None:
    """O4, and the review's addition 1: a home with settings and an account but no project and
    no agent is first-run, and the installer's init leaves its config and accounts as they
    were, byte for byte. The mark is one ``ui_state`` row."""
    _init(runner, "--no-project")
    assert runner.invoke(app, ["config", "set", "fleet.min_free_mb", "1024"]).exit_code == 0
    account = paths.aisquare_home() / "accounts" / "claude" / "2" / ".claude.json"
    account.parent.mkdir(parents=True, exist_ok=True)
    account.write_text('{"oauthAccount": {"emailAddress": "someone@example.com"}}')
    config_before = paths.config_path().read_bytes()
    accounts_before = {
        p: p.read_bytes() for p in (paths.aisquare_home() / "accounts").rglob("*") if p.is_file()
    }

    report = _init(runner, "--first-run-if-new", "--no-project")

    assert report["first_run"] is True
    assert paths.config_path().read_bytes() == config_before
    accounts_after = {
        p: p.read_bytes() for p in (paths.aisquare_home() / "accounts").rglob("*") if p.is_file()
    }
    assert accounts_after == accounts_before


def test_the_picks_set_up_resets_nothing_the_first_run_home_held(
    runner: CliRunner, plain: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The review's addition 1, through the pick: Welcome sets a picked folder up as ``+``
    does (``onboarding.onboard``: ``init --no-explainability <repo>``, then ``doctor``), and
    that writes no config.toml or account the first-run home held, byte for byte. It
    registers the repo and leaves the mark pending: the manager's start is what ends it."""
    _init(runner, "--first-run-if-new", "--no-project")
    assert runner.invoke(app, ["config", "set", "fleet.min_free_mb", "1024"]).exit_code == 0
    # The doctor the pick runs asks the fleet's tmux server: this test's own, never "asq".
    socket = ["config", "set", "fleet.tmux_socket", PRIVATE_SOCKET]
    assert runner.invoke(app, socket).exit_code == 0
    account = paths.aisquare_home() / "accounts" / "claude" / "2" / ".claude.json"
    account.parent.mkdir(parents=True, exist_ok=True)
    account.write_text('{"oauthAccount": {"emailAddress": "someone@example.com"}}')
    accounts = paths.aisquare_home() / "accounts"
    config_before = paths.config_path().read_bytes()
    accounts_before = {p: p.read_bytes() for p in accounts.rglob("*") if p.is_file()}
    shop = tmp_path / "shop"
    (shop / ".git").mkdir(parents=True)

    def in_process(args: Any, *, cwd: Path | None = None) -> CliResult:
        # The CLI the pick runs, in this process (its own subprocess is the same commands).
        if cwd is not None:
            monkeypatch.chdir(cwd)
        result = runner.invoke(app, list(args))
        return CliResult(
            argv=["aisquare", *args],
            returncode=result.exit_code,
            stdout=result.stdout,
            stderr=result.stderr,
        )

    outcome = onboarding.onboard(shop, run=in_process)

    assert outcome.project_id is not None, outcome.log
    assert [p.root for p in _listed()] == [shop.resolve()]
    assert paths.config_path().read_bytes() == config_before
    assert {p: p.read_bytes() for p in accounts.rglob("*") if p.is_file()} == accounts_before
    assert _mark() == first_run_mark.PENDING


# --- init --no-project (G2) ---------------------------------------------------------------


def test_no_project_registers_nothing_outside_a_repository(runner: CliRunner, plain: Path) -> None:
    """The installer run from ``~``: the machine is set up, and no folder becomes a project."""
    report = _init(runner, "--no-project")

    assert report["project"] is None
    assert report["onboarded"] == 0
    assert _listed() == []


def test_no_onboard_alone_still_registers_the_working_directory(
    runner: CliRunner, plain: Path
) -> None:
    """Why ``--no-project`` exists (G2): ``--no-onboard`` skips seeding facts only, so the
    installer's run outside a repository registered the folder it ran in."""
    report = _init(runner, "--no-onboard")

    assert report["project"]["root"] == str(plain.resolve())
    assert [p.root for p in _listed()] == [plain.resolve()]


def test_no_project_says_so_in_words(runner: CliRunner, plain: Path) -> None:
    result = runner.invoke(app, ["init", "--no-service", "--no-project"])

    assert result.exit_code == 0, result.output
    assert "no project registered" in result.stdout


def test_a_repository_is_still_registered_as_the_installer_asks(
    runner: CliRunner, repo: Path
) -> None:
    """The installer run inside a git repository keeps registering it (review addition 3)."""
    report = _init(runner, str(repo))

    assert report["project"]["root"] == str(repo.resolve())
    assert [p.root for p in _listed()] == [repo.resolve()]


def test_no_project_with_a_directory_is_refused(runner: CliRunner, repo: Path) -> None:
    result = runner.invoke(app, ["--json", "init", "--no-service", "--no-project", str(repo)])

    assert result.exit_code == 2
    assert json.loads(result.stdout)["error"] == "no_project_with_a_directory"
    assert _listed() == []


# --- the mark's own rules -----------------------------------------------------------------


def test_a_pending_home_an_agent_has_run_in_opens_home_and_ends_the_mark(tmp_path: Path) -> None:
    """A manager started from the CLI, or from the Manager tab, during the first run: rows of
    agents, ended ones too, mean there is somewhere to resume."""
    (project,) = seed(tmp_path, ("prj_a", "alpha", None))
    agent = status(project.id, "manager", "manager", "working").agent
    with store_session() as store:
        store.set_ui_state(first_run_mark.KEY, first_run_mark.PENDING)
        assert first_run_mark.opens_on_the_pick(store) is True
        store.upsert_fleet_agent(agent)
        store.end_fleet_agent(agent.id, ended_by="stopped")

        assert first_run_mark.opens_on_the_pick(store) is False
        assert store.ui_state(first_run_mark.KEY) == first_run_mark.DONE


def test_welcomes_start_ends_the_first_run_once_its_manager_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Welcome's start (its default ``start`` seam) ends the home's first run as soon as the
    manager it asked for started, or was running already; a refused start (short of memory)
    leaves it pending, so the next open is the pick again."""
    from aisquare.cli.ui.views import welcome
    from aisquare.services import first_run

    (project,) = seed(tmp_path, ("prj_a", "alpha", None))
    agent = status(project.id, "manager", "manager", "working").agent
    refused = first_run.FleetStart(
        (first_run.FleetStep("manager", "manager", "refused", "short", code="capacity_memory"),)
    )
    started = first_run.FleetStart(
        (first_run.FleetStep("manager", "manager", "started", agent.id, agent),)
    )
    asked: list[tuple[str, bool, int]] = []
    answers = iter([refused, started])

    def start_on_agent(p: ProjectInfo, *, manager: bool, coders: int) -> first_run.FleetStart:
        asked.append((p.id, manager, coders))
        return next(answers)

    monkeypatch.setattr(first_run, "start_on_agent", start_on_agent)
    with store_session() as store:
        store.set_ui_state(first_run_mark.KEY, first_run_mark.PENDING)

    assert welcome._start(project, True, 0) is refused
    assert _mark() == first_run_mark.PENDING
    assert welcome._start(project, True, 0) is started
    assert _mark() == first_run_mark.DONE
    assert asked == [(project.id, True, 0)] * 2


def test_no_mark_never_opens_the_pick(tmp_path: Path) -> None:
    seed(tmp_path, ("prj_a", "alpha", None))
    with store_session() as store:
        assert first_run_mark.opens_on_the_pick(store) is False
        assert store.ui_state(first_run_mark.KEY) is None


# --- the app's start ----------------------------------------------------------------------


def _shown(pilot: Pilot[None]) -> tuple[str | None, str | None]:
    app_ = fleet_app(pilot)
    view = app_.current_view()
    return app_.content.current, view.active if isinstance(view, ProjectView) else None


async def _start_shown(pilot: Pilot[None]) -> tuple[str | None, str | None]:
    await settle(fleet_app(pilot))
    return _shown(pilot)


def test_a_first_run_starts_on_welcome_with_the_installers_repo_listed(
    tmp_path: Path, script: Script
) -> None:
    seed(tmp_path, ("prj_a", "alpha", None))
    with store_session() as store:
        store.set_ui_state(first_run_mark.KEY, first_run_mark.PENDING)

    assert drive(_start_shown) == ("welcome", None)
    assert _mark() == first_run_mark.PENDING


def test_a_first_run_an_agent_ran_in_starts_home_and_ends(tmp_path: Path, script: Script) -> None:
    (project,) = seed(tmp_path, ("prj_a", "alpha", None))
    with store_session() as store:
        store.set_ui_state(first_run_mark.KEY, first_run_mark.PENDING)
        store.upsert_fleet_agent(status(project.id, "manager", "manager", "working").agent)
    script["prj_a"] = [status("prj_a", "manager", "manager", "working")]

    assert drive(_start_shown) == ("project-prj_a", "tab-manager")
    assert _mark() == first_run_mark.DONE


def test_an_existing_home_still_starts_on_its_last_project(tmp_path: Path, script: Script) -> None:
    """No mark (every home from before 0.10.4, every upgrade): home as before (L1)."""
    seed(tmp_path, ("prj_a", "alpha", None), ("prj_b", "beta", None))
    ui_app._remember_ui_state(ui_app.LAST_PROJECT_KEY, "prj_b")

    assert drive(_start_shown) == ("project-prj_b", "tab-manager")
    assert _mark() is None
