"""#101: nothing that stops or restarts the rlx service ends an agent in rlxd that nobody was
told of. The service is rlxd's child (#19), and the fleet's agents may run in the same rlxd (#88),
so each path here has a busy rlxd, and looks at what was lost with it.

On ``tests/test_service_under_rlxd.py``'s ``FakeRlxd``: its stop ends every terminal in it.
Native Windows runs no rlx service in this release, and has its own test here: there, none of
these commands reaches an rlxd, which may be full of agents.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from aisquare.cli.app import app
from aisquare.services import (
    lifecycle,
    service_host,
    service_rlxd,
    service_tray,
    tray,
    upgrade_daemons,
)
from aisquare.services.tray import QUIT_NOW, Tray, quit_question, summary_of
from tests.test_service_under_rlxd import FakeRlxd, rlxd  # noqa: F401 - the fixture, by name

CODER, REVIEWER, SHELL = "c" * 32, "e" * 32, "f" * 32
NAMES = {CODER: "coder-1 (rlx)", REVIEWER: "reviewer (rlx)"}


def _rlx(*args: str) -> Result:
    return CliRunner().invoke(app, list(args))


def _said(result: Result) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(result.stdout.strip().splitlines()[-1])
    return data


NO_SERVICE_ON_WINDOWS = (
    "native Windows runs no rlx service in this release: service_rlxd.find finds no rlxd there, "
    "and start_service says NOT_HERE (#19 SP1, point 8); "
    "test_on_native_windows_no_stop_or_restart_reaches_rlxd is Windows' own"
)


@pytest.fixture
def busy(rlxd: FakeRlxd, monkeypatch: pytest.MonkeyPatch) -> FakeRlxd:  # noqa: F811
    """rlxd runs the service, two agents of the fleet and a terminal that is none's."""
    if sys.platform == "win32":
        pytest.skip(NO_SERVICE_ON_WINDOWS)
    monkeypatch.setattr(lifecycle, "agents_in_rlxd", lambda: dict(NAMES))
    assert _rlx("service", "start").exit_code == 0
    rlxd.ptys.update({CODER: "coder-1", REVIEWER: "reviewer", SHELL: "zsh"})
    rlxd.calls.clear()
    return rlxd


ALL = ["coder-1 (rlx)", "reviewer (rlx)", "the terminal zsh"]


# --- rlx service stop -----------------------------------------------------------------------------


def test_stop_ends_the_service_and_no_agent_and_says_what_runs_on(busy: FakeRlxd) -> None:
    done = _rlx("--json", "service", "stop")
    assert done.exit_code == 0, done.output
    assert _said(done) == {
        "stopped": True,
        "rlxd": {"running": True, "holds": "rlxd holds 3 live PTYs", "agents": ALL, "ended": []},
    }
    assert service_host.running_service() is None and service_host.stopped_by_you()
    assert busy.up and busy.lost == [] and busy.killed == []


def test_a_person_is_told_who_runs_on_and_what_ends_them(busy: FakeRlxd) -> None:
    said = " ".join(_rlx("service", "stop").output.split())
    assert "stopped the rlx service" in said
    assert "rlxd runs on: rlxd holds 3 live PTYs (coder-1 (rlx), reviewer (rlx)," in said
    assert "`rlxd stop` ends it with everything in it" in said


def test_what_else_rlxd_holds_keeps_it_too(busy: FakeRlxd) -> None:
    busy.ptys.clear()
    busy.holds = "rlxd has 1 enabled job"
    said = _said(_rlx("--json", "service", "stop"))["rlxd"]
    assert (said["running"], said["holds"], said["agents"]) == (True, "rlxd has 1 enabled job", [])
    assert busy.up


def test_force_names_each_agent_then_ends_it_and_rlxd(busy: FakeRlxd) -> None:
    busy.holds = "rlxd has 1 enabled job"  # a person's force does not stop at one
    done = _rlx("service", "stop", "--force")
    assert done.exit_code == 0, done.output
    lines = done.output.splitlines()
    assert lines[:3] == [f"ending {name}" for name in ALL], "each before it ends"
    assert busy.killed == [CODER, REVIEWER, SHELL] and not busy.up and busy.lost == []


def test_force_reports_by_name_what_it_ended_even_one_that_started_meanwhile(
    busy: FakeRlxd, monkeypatch: pytest.MonkeyPatch
) -> None:
    late = "9" * 32
    busy.before_stop = lambda: busy.ptys.update({late: "tester"})
    monkeypatch.setattr(lifecycle, "agents_in_rlxd", lambda: {**NAMES, late: "tester (rlx)"})
    said = _said(_rlx("--json", "service", "stop", "--force"))["rlxd"]
    assert said == {
        "running": False, "holds": None, "agents": [], "ended": [*ALL, "tester (rlx)"],
    }  # fmt: skip
    assert busy.lost == [], "none ended that was not named"


def test_force_after_a_plain_stop_ends_the_rlxd_it_left(busy: FakeRlxd) -> None:
    _rlx("service", "stop")
    said = _said(_rlx("--json", "service", "stop", "--force"))
    assert said["stopped"] is False and said["rlxd"]["ended"] == ALL and not busy.up


# --- rlx service restart, the installers' step and the upgrade ------------------------------------


def test_restart_starts_another_service_in_the_same_rlxd(busy: FakeRlxd) -> None:
    before = service_host.running_service()
    done = _rlx("--json", "service", "restart")
    assert done.exit_code == 0, done.output
    after = service_host.running_service()
    assert before is not None and after is not None and after.id != before.id
    assert busy.calls.count("service.restart") == 1 and "stop" not in busy.calls
    assert busy.up and busy.lost == [] and len(busy.ptys) == 3


def test_the_installers_step_moves_the_service_to_its_release_and_ends_no_agent(
    busy: FakeRlxd, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.core import version

    monkeypatch.setattr(version, "__version__", "99.0.0")
    said = service_host.after_an_install()
    assert said is not None and said.startswith("the rlx service runs again")
    assert "service.restart" in busy.calls and busy.lost == [] and busy.up


def test_a_restart_rlxd_refuses_says_why_and_leaves_everything(
    busy: FakeRlxd, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.services.upgrade_daemons import RlxdError

    def refuse(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        raise RlxdError("unknown_method", f"rlxd has no method {method}")

    monkeypatch.setattr(busy, "call", refuse)
    done = _rlx("service", "restart")
    assert done.exit_code != 0 and "an older rlxd runs the service" in done.output
    assert busy.up and busy.lost == []


def test_the_upgrade_stops_the_service_alone(busy: FakeRlxd) -> None:
    """Its daemons' step stops rlxd, once it has asked what runs in it."""
    assert lifecycle._stop_the_service("rlx upgrade") is True
    assert busy.calls == ["service.stop"] and busy.up and busy.lost == []


def test_the_uninstall_and_the_move_stop_rlxd_as_before(busy: FakeRlxd) -> None:
    """Both refuse while an agent runs, and neither may leave an rlxd behind."""
    assert service_host.stop_service() is True
    assert busy.calls[-1] == "stop" and not busy.up


@pytest.mark.parametrize(
    "command",
    [
        ["stop"],
        ["stop", "--force"],
        ["stop", f"--quit-naming={CODER}"],
        ["restart"],
    ],
    ids=" ".join,
)
def test_on_native_windows_no_stop_or_restart_reaches_rlxd(
    command: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fleet runs on rlxd there (#88), and rlxd never runs the service: with rlxd installed
    beside rlx, none of these asks it anything, ``--force`` included, so no agent ends. A restart
    says why it starts none."""
    asked: list[Any] = []
    monkeypatch.setattr(upgrade_daemons, "installed_rlxd", lambda: Path("C:/rlx/rlxd.exe"))
    monkeypatch.setattr(service_rlxd, "Rlxd", lambda *args, **_: asked.append(args))
    monkeypatch.setattr(sys, "platform", "win32")
    done = _rlx("--json", "service", *command)
    monkeypatch.undo()

    assert asked == [], "rlxd was asked"
    if command == ["restart"]:
        assert done.exit_code == 1, done.output
        said = _said(done)
        assert (said["error"], said["detail"]) == ("service_not_restarted", service_host.NOT_HERE)
    else:
        assert done.exit_code == 0, done.output
        assert _said(done) == {"stopped": False}, "no service ran, and nothing is said of rlxd"


# --- the tray's Quit ------------------------------------------------------------------------------


@pytest.fixture
def the_tray(busy: FakeRlxd, monkeypatch: pytest.MonkeyPatch) -> Tray:
    """The tray over the service's own words, its commands run here as they are handed over."""
    live = service_tray.in_rlxd()
    agents = [*NAMES.values(), "tester (rlx)"]  # the tester runs in tmux
    record = {"parts": {"tray": {"agents": agents, "agents_running": 3, "in_rlxd": live}}}
    monkeypatch.setattr(tray, "_spawn_rlx", lambda args: _rlx(*args))
    return Tray(platform="linux", read_status=lambda: record, folder=service_host.service_dir())


def test_the_question_says_who_ends_and_who_runs_on(the_tray: Tray) -> None:
    title, said = the_tray.question()
    assert title == "Quit rlx?"
    assert said == (
        "coder-1 (rlx), reviewer (rlx) and the terminal zsh stop too: they run inside rlx. "
        "tester (rlx) keeps running in tmux, without rlx: no handovers at their limits, and no "
        "Remote."
    )


@pytest.mark.parametrize("count", [1, 5])
def test_every_agent_that_ends_is_named_however_many(count: int) -> None:
    names = [f"coder-{n} (rlx)" for n in range(1, count + 1)]
    said = quit_question(names, count, names)[1]
    assert all(name in said for name in names) and "more" not in said
    assert "tmux" not in said and "Remote and the usage reads stop" in said


def test_quit_ends_what_it_named_and_rlxd_with_it(busy: FakeRlxd, the_tray: Tray) -> None:
    busy.holds = "rlxd has a connected app client"
    the_tray.question()
    the_tray.act(QUIT_NOW)
    assert busy.killed == [CODER, REVIEWER, SHELL] and not busy.up and busy.lost == []
    assert service_host.stopped_by_you()


def test_a_quit_that_finds_an_agent_it_did_not_name_stops_nothing_and_says_so(
    busy: FakeRlxd, the_tray: Tray, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The service's list is up to half a minute old. What the person sees next is the menu,
    which says why rlx still runs, and whose next question names that agent too."""
    late = "9" * 32
    the_tray.items()  # the menu opens, with the question in it
    busy.ptys[late] = "coder-2"
    monkeypatch.setattr(lifecycle, "agents_in_rlxd", lambda: {**NAMES, late: "coder-2 (rlx)"})

    the_tray.act(QUIT_NOW)

    assert busy.up and busy.killed == [] and busy.lost == []
    assert service_host.running_service() is not None, "the service runs, and its tray with it"
    assert not service_host.stopped_by_you(), "nothing was stopped"
    menu = the_tray.items()
    assert menu[-1].label == (
        "not quit: coder-2 (rlx) runs in rlx too, which the question did not say. Quit again to "
        "end it as well"
    )
    assert "coder-2 (rlx) stop too" in menu[2].children[0].label
    assert "coder-2 (rlx) runs in rlx too" in service_host.log_path().read_text(encoding="utf-8")

    the_tray.act(QUIT_NOW)  # asked again, named now
    assert busy.killed[-1] == late and not busy.up and busy.lost == []
    assert not (service_host.service_dir() / service_host.QUIT_SAID_NAME).exists()


def test_an_agent_that_starts_as_the_quit_ends_the_others_runs_on(
    busy: FakeRlxd, the_tray: Tray
) -> None:
    """Between the quit's look and rlxd's own: rlxd decides, so it is never ended unnamed."""
    late = "9" * 32
    the_tray.question()
    busy.before_stop = lambda: busy.ptys.update({late: "coder-2"})
    the_tray.act(QUIT_NOW)
    assert busy.up and late in busy.ptys and late not in busy.killed and busy.lost == []


def test_a_question_that_could_not_read_rlxd_ends_nothing(
    busy: FakeRlxd, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tray, "_spawn_rlx", lambda args: _rlx(*args))
    record = {"parts": {"tray": {"agents": ["coder-1 (rlx)"], "agents_running": 1}}}
    shown = Tray(platform="darwin", read_status=lambda: record, folder=service_host.service_dir())
    shown.question()
    shown.act(QUIT_NOW)
    assert busy.up and busy.killed == [] and busy.lost == []


def test_an_old_refusal_is_not_said_for_ever(
    busy: FakeRlxd, the_tray: Tray, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused = service_host.NotNamed([service_rlxd.InRlxd("9", "x")], [])
    service_host.say_the_quit(refused)
    assert the_tray.items()[-1].label.startswith("not quit: x runs")
    later: Callable[[], float] = lambda: tray.time.time() + tray.QUIT_SAID_FOR  # type: ignore[attr-defined]  # noqa: E731
    now = later()
    monkeypatch.setattr(tray.time, "time", lambda: now)  # type: ignore[attr-defined]
    assert not the_tray.items()[-1].label.startswith("not quit")


# --- what names them ------------------------------------------------------------------------------


def test_the_service_tells_the_tray_what_runs_in_rlxd_by_name(busy: FakeRlxd) -> None:
    assert service_tray.in_rlxd() == [
        {"id": CODER, "name": "coder-1 (rlx)"},
        {"id": REVIEWER, "name": "reviewer (rlx)"},
        {"id": SHELL, "name": "the terminal zsh"},
    ]
    summary = summary_of({"parts": {"tray": {"in_rlxd": service_tray.in_rlxd()}}})
    assert summary.in_rlxd[0] == (CODER, "coder-1 (rlx)")
    assert summary_of({"parts": {"tray": {"in_rlxd": ["x", {"name": "y"}, 3]}}}).in_rlxd == ()


def test_the_tray_writes_the_same_file_the_quit_reads(tmp_path: Path) -> None:
    """Built in both, as the tray's process loads no service."""
    assert tray.QUIT_SAID_NAME == service_host.QUIT_SAID_NAME
