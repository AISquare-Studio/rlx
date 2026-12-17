"""The Windows logon task (#19, SP3; handoff addendum 7.2): on native Windows, where rlxd is
installed, this home's login item is a task of this user's own in Task Scheduler, made, read and
taken away with ``schtasks``. Whether it is there and on is always Task Scheduler's word.

On ``tests/conftest.py``'s ``LoginOs``, whose ``schtasks`` keeps the XML it is given and prints it
in code page 437, as Windows' does: nothing here makes a real task.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from aisquare.cli.app import app
from aisquare.core import paths, spawn
from aisquare.core.config import load_config
from aisquare.services import logon_task, service_login
from tests import test_service_at_login as at_login
from tests.conftest import LoginOs, LoginRlxd

default_home = at_login.default_home
login_os = at_login.login_os
ENV_LIST = Path(__file__).resolve().parents[1] / "rlxd" / "tests" / "fixtures" / "at-login-env.json"


def _rlx(*args: str) -> Result:
    return CliRunner().invoke(app, list(args))


def _choice() -> bool | None:
    return load_config().service.start_at_login


@pytest.fixture
def rlxd(tmp_path: Path, login_os: LoginOs, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Native Windows with rlxd installed beside rlx, at a path with a letter 437 has not."""
    program = tmp_path / "Łukasz" / "rlxd.exe"
    program.parent.mkdir(parents=True)
    program.write_text("", encoding="utf-8")
    monkeypatch.setattr(service_login, "_platform", lambda: "win32")
    monkeypatch.setattr(service_login, "installed_rlxd", lambda: program)
    monkeypatch.setattr(service_login, "_windows_user", lambda: "DESK\\Łukasz")
    monkeypatch.setattr(service_login, "UNLOAD_POLL", 0.0)
    return program


def _task(login_os: LoginOs, name: str = "rlx") -> logon_task.LogonTask:
    task = logon_task.read_task(login_os.tasks[name])
    assert task is not None
    return task


def _turn_off(login_os: LoginOs, name: str = "rlx") -> None:
    """The person's own off, in Task Scheduler: rlx's text of the task does not change."""
    login_os.tasks[name] = service_login._turned_off(login_os.tasks[name].encode("utf-16")).decode(
        "utf-16"
    )


# --- made ----------------------------------------------------------------------------------------


def test_install_makes_the_default_homes_task_and_starts_it(login_os: LoginOs, rlxd: Path) -> None:
    done = _rlx("--json", "service", "install", "--no-linger")

    assert done.exit_code == 0, done.output
    task = _task(login_os)
    assert (task.command, task.arguments) == (str(rlxd), "serve --at-login"), "and nothing more"
    kept = service_login.item_path("task")
    assert kept.name == "rlx.xml" and kept.read_bytes().decode("utf-16") == login_os.tasks["rlx"]
    assert login_os.changes() == [
        ("schtasks", "/Create", "/XML", str(kept), "/TN", "rlx", "/F"),
        ("schtasks", "/Run", "/TN", "rlx"),
    ]
    state = json.loads(done.stdout)["at_login"]
    assert (state["on"], state["how"], _choice()) == (True, "task", True)
    assert "starts at login: yes (rlx in Task Scheduler)" in _rlx("service", "status").output


def test_a_named_homes_task_names_the_home_as_a_task_gives_no_environment(
    login_os: LoginOs, rlxd: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "my home"
    monkeypatch.setattr(service_login, "_named_home", lambda: home)
    for name in (paths.HOME_ENV_VAR, *spawn.place_env_vars()):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("RLX_HOME", str(home))
    monkeypatch.setenv("CODEX_HOME", "D:\\codex \\")

    assert _rlx("service", "install", "--no-linger").exit_code == 0

    name = service_login.task_name()
    assert name == f"rlx-{service_login.home_tag()}" and list(login_os.tasks) == [name]
    assert logon_task.words(_task(login_os, name).arguments) == [
        "serve",
        "--at-login",
        "--env",
        f"RLX_HOME={home}",
        "--env",
        "CODEX_HOME=D:\\codex \\",
    ]
    assert service_login.homes_named_by_items() == (home,)


def test_rlxd_takes_every_variable_a_login_item_may_set() -> None:
    """One list, which rlxd's ``serve --at-login --env`` holds too (``AT_LOGIN_ENV``): a new
    agent's variable is added there, or its named home's task would not start."""
    named = [paths.RLX_HOME_ENV, paths.HOME_ENV_VAR, *spawn.place_env_vars()]
    assert json.loads(ENV_LIST.read_text(encoding="utf-8")) == named


def test_a_task_windows_will_not_take_leaves_nothing_and_no_choice(
    login_os: LoginOs, rlxd: Path
) -> None:
    login_os.reply("schtasks", "/Create", code=1, said="ERROR: Access is denied.")
    failed = _rlx("service", "install", "--no-linger")
    assert failed.exit_code != 0 and "Access is denied" in failed.output
    assert login_os.tasks == {} and not service_login.item_path("task").exists()
    assert _choice() is None


def test_a_task_of_that_name_that_is_not_rlxs_is_left(login_os: LoginOs, rlxd: Path) -> None:
    theirs = logon_task.task_xml(["C:\\tools\\rlx-backup.exe", "nightly"], user="DESK\\x")
    login_os.tasks["rlx"] = theirs.decode("utf-16")
    refused = _rlx("service", "install", "--no-linger")
    assert refused.exit_code != 0 and "that is not rlx's" in refused.output
    assert login_os.tasks["rlx"] == theirs.decode("utf-16") and login_os.changes() == []


def test_one_windows_could_not_start_now_still_starts_at_the_next_sign_in(
    login_os: LoginOs, rlxd: Path
) -> None:
    login_os.reply("schtasks", "/Run", code=1, said="ERROR: no one is signed in")
    done = _rlx("--json", "service", "install", "--no-linger")
    assert done.exit_code == 0, done.output
    [note] = json.loads(done.stdout)["notes"]
    assert note.startswith("it starts at your next sign-in: ") and _choice() is True


# --- who gets one by default ---------------------------------------------------------------------


def test_init_registers_the_default_home_while_nothing_was_chosen(
    login_os: LoginOs, rlxd: Path, tmp_path: Path
) -> None:
    first = at_login._init(tmp_path / "one")
    assert first.exit_code == 0 and list(login_os.tasks) == ["rlx"], first.output
    assert _rlx("service", "uninstall").exit_code == 0
    again = at_login._init(tmp_path / "two")
    assert again.exit_code == 0 and login_os.tasks == {}, "the person said no"


@pytest.mark.parametrize("why", ["a named home", "CI"])
def test_init_registers_no_named_home_and_nothing_under_ci(
    why: str, login_os: LoginOs, rlxd: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if why == "CI":
        monkeypatch.setenv("CI", "true")
    else:
        monkeypatch.setattr(service_login, "_named_home", lambda: tmp_path / "scratch")
    done = at_login._init(tmp_path / "project")
    assert done.exit_code == 0, done.output
    assert login_os.tasks == {} and _choice() is None


# --- the person's removal, respected -------------------------------------------------------------


@pytest.mark.parametrize("way", ["removed", "turned off"])
def test_a_task_taken_away_in_windows_is_the_persons_choice(
    way: str, login_os: LoginOs, rlxd: Path, tmp_path: Path
) -> None:
    """``rlx service reconcile`` writes the choice off and adds nothing back, and no refresh,
    init or start does either."""
    assert _rlx("service", "install", "--no-linger").exit_code == 0
    if way == "removed":
        del login_os.tasks["rlx"]
    else:
        _turn_off(login_os)
    login_os.calls.clear()
    why = service_login.REMOVED if way == "removed" else service_login.TASK_DISABLED
    assert service_login.at_login_state().why_off == why

    done = _rlx("--json", "service", "reconcile")

    said = json.loads(done.stdout)
    assert said == {"autostart": {"choice": False, "registered": False}, "reconciled": True}
    assert _choice() is False
    service_login.refresh_the_item()
    at_login._init(tmp_path / "project")
    assert service_login.start_through_the_os() is False
    assert login_os.changes() == [], "nothing made, started or turned on"


def test_a_task_scheduler_that_does_not_answer_is_no_removal(login_os: LoginOs, rlxd: Path) -> None:
    """``schtasks`` gives 1 for a task that is gone and for any other trouble alike."""
    assert _rlx("service", "install", "--no-linger").exit_code == 0
    login_os.reply("schtasks", "/Query", code=1, said="ERROR: The service is not available.")
    assert service_login.at_login_state().on
    done = _rlx("--json", "service", "reconcile")
    assert json.loads(done.stdout)["reconciled"] is False and _choice() is True


# --- refreshed -----------------------------------------------------------------------------------


def test_a_refresh_moves_the_task_to_the_new_rlxd_and_keeps_it_as_the_person_left_it(
    login_os: LoginOs, rlxd: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert service_login.refresh_the_item() is False and login_os.tasks == {}, "never makes one"
    assert _rlx("service", "install", "--no-linger").exit_code == 0
    assert service_login.refresh_the_item() is False, "nothing changed, whatever 437 prints"

    moved = tmp_path / "elsewhere" / "rlxd.exe"
    monkeypatch.setattr(service_login, "installed_rlxd", lambda: moved)
    _turn_off(login_os)
    assert service_login.refresh_the_item() is True
    task = _task(login_os)
    assert task.command == str(moved)
    assert task.enabled is False, "turned off in Task Scheduler: made again, still off"
    assert service_login.refresh_the_item() is False


# --- taken away ----------------------------------------------------------------------------------


def test_uninstall_waits_for_rlxd_to_stop(login_os: LoginOs, rlxd: Path) -> None:
    """Task Scheduler stops nothing a deleted task started: rlxd is told, and waited for."""
    assert _rlx("service", "install", "--no-linger").exit_code == 0
    running = login_os.rlxds[None] = LoginRlxd()
    running.stopping = 3
    off = _rlx("--json", "service", "uninstall")
    assert off.exit_code == 0 and not running.running, off.output
    assert "said" not in json.loads(off.stdout)


def test_uninstall_says_so_when_rlxd_will_not_stop(
    login_os: LoginOs, rlxd: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _rlx("service", "install", "--no-linger").exit_code == 0
    login_os.rlxds[None] = LoginRlxd()
    login_os.rlxds[None].stopping = 1_000_000
    monkeypatch.setattr(service_login, "UNLOAD_SECONDS", 0.05)
    off = _rlx("--json", "service", "uninstall")
    assert off.exit_code == 0, off.output
    assert json.loads(off.stdout)["said"].startswith("rlxd was still stopping")
    assert login_os.tasks == {} and _choice() is False


def test_a_task_windows_will_not_delete_stops_nothing(login_os: LoginOs, rlxd: Path) -> None:
    """Its rlxd would start again at the next sign-in, so nothing is stopped or recorded."""
    assert _rlx("service", "install", "--no-linger").exit_code == 0
    running = login_os.rlxds[None] = LoginRlxd()
    login_os.reply("schtasks", "/Delete", code=1, said="ERROR: Access is denied.")
    off = _rlx("service", "uninstall")
    assert off.exit_code != 0 and "did not remove the task rlx" in off.output
    assert running.running and running.asked == [] and _choice() is True


@pytest.mark.parametrize("on", [True, False], ids=["on", "turned off there"])
def test_a_move_that_did_not_happen_puts_the_task_back_as_it_was(
    on: bool, login_os: LoginOs, rlxd: Path
) -> None:
    assert _rlx("service", "install", "--no-linger").exit_code == 0
    if not on:
        _turn_off(login_os)
    before = dict(login_os.tasks)
    taken = service_login.forget_at_login()
    assert taken.gone and login_os.tasks == {}
    login_os.calls.clear()

    service_login.put_back(taken)

    assert login_os.tasks == before, "with every letter 437 has not"
    assert not any("/Run" in call for call in login_os.calls), "put back, never started"


# --- started through Windows ---------------------------------------------------------------------


def test_a_start_goes_through_the_task(login_os: LoginOs, rlxd: Path) -> None:
    assert service_login.start_through_the_os() is False, "no task: nothing to run"
    assert _rlx("service", "install", "--no-linger").exit_code == 0
    login_os.ran.clear()
    assert service_login.start_through_the_os() is True
    assert login_os.ran == ["rlx"]


def test_the_upgrade_starts_rlxd_again_through_its_task(
    login_os: LoginOs, rlxd: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """So the rlxd that runs after an upgrade is the one Windows starts again if it fails. With
    no task, or in gate dev mode, which the task says nothing of, it is run as recorded."""
    from types import SimpleNamespace

    from aisquare.services import upgrade_daemons

    ran: list[list[str]] = []
    monkeypatch.setattr(
        upgrade_daemons, "spawn_detached", lambda argv, cwd, kind=None: ran.append(list(argv))
    )
    plain = SimpleNamespace(kind="rlxd", argv=[str(rlxd), "serve", "--detach"], cwd=None)
    dev = SimpleNamespace(kind="rlxd", argv=[*plain.argv, "--gate-dev-mode"], cwd=None)
    watch = SimpleNamespace(kind="watch", argv=["rlx", "watch", "--detach"], cwd=None)

    upgrade_daemons.spawn_daemon(plain)  # type: ignore[arg-type]
    assert ran == [plain.argv]
    ran.clear()
    assert _rlx("service", "install", "--no-linger").exit_code == 0
    login_os.ran.clear()
    for daemon in (plain, dev, watch):
        upgrade_daemons.spawn_daemon(daemon)  # type: ignore[arg-type]
    assert login_os.ran == ["rlx"] and ran == [dev.argv, watch.argv]


def test_the_home_move_starts_no_python_service_for_a_task(
    login_os: LoginOs, rlxd: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.services import home_migration, service_host

    assert _rlx("service", "install", "--no-linger").exit_code == 0
    monkeypatch.setattr(
        service_host, "start_service", lambda *a, **k: pytest.fail("started the Python service")
    )
    assert home_migration._start_the_service_after_the_move(ran=False) is None
