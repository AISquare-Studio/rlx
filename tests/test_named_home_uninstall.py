"""``rlx uninstall`` from a named home keeps to that home; ``--all`` and the default home's take
the whole machine, and say each thing they take (RB3 of 0.10.2, the owner's ruling).

Before, an uninstall run for a home ``RLX_HOME`` or ``AISQUARE_HOME`` names booted out and
deleted EVERY home's login item (``studio.aisquare.rlx.service*.plist``, ``rlx*.service``),
took rlx's hooks out of every ``~/.claude*`` and ``~/.codex*``, and removed the program the
other homes run. Now, without ``--all``, it takes that home's own login item and the hooks in
the config dirs that home holds (its account slots) or connected (its ``agents.json``), and
leaves the rest, the program included. ``--all``, and the default home's uninstall, are
machine-wide as before, and their question names every login item and hook dir.

A sandbox: three homes' login items (this one's, the default home's, another named home's) as
stand-in plists or units, stand-in hook files, ``launchctl`` and ``systemctl`` recorded
(``tests/conftest.py::no_real_login_item``), the package's removal recorded (``world``). Each
check is also run against a mutant of the code, which it catches.
"""

from __future__ import annotations

import json
import os
import plistlib
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import agents as agent_core
from aisquare.core import claude_accounts as accounts_core
from aisquare.core import paths
from aisquare.services import install_route, lifecycle, service_login
from tests.conftest import LoginOs
from tests.installer_seams import no_real_installer  # noqa: F401 — autouse, applied by import
from tests.test_lifecycle_uninstall import (
    Tool,
    World,
    _broken_hooks,
    _hooked,
    _one_object,
    _record,
    tool,
    world,
)

tool = tool
world = world

OTHER_TAGS = ("0123abcd", "89abcdef")
"""Two other homes' tags (``service_login.home_tag``): 8 hex, as a named home's item has."""
REAL_FORGET = service_login.forget_at_login
REAL_PLAN = lifecycle.uninstall_plan
REAL_NAMED_HOME_RUN: Callable[[], bool] = lifecycle._named_home_run
"""The real ones, before ``tests/conftest.py::machine_wide_uninstall`` or a mutant replaces
them."""


@dataclass
class Machine:
    """What is in place before the run: each login item by whose it is, each hook dir by why
    it is there, and every item's bytes."""

    items: dict[str, Path]
    labels: dict[str, str]
    hooks: dict[str, Path]
    bodies: dict[Path, bytes]

    def items_gone(self) -> set[str]:
        return {whose for whose, item in self.items.items() if not item.exists()}

    def items_changed(self) -> set[str]:
        return {
            whose
            for whose, item in self.items.items()
            if item.exists() and item.read_bytes() != self.bodies[item]
        }

    def unhooked(self) -> set[str]:
        """The hook dirs that no longer hold any of rlx's hooks."""
        return {
            why
            for why, directory in self.hooks.items()
            if why != "broken" and not agent_core.hook_commands("claude-code", directory)
        }


def _item_body(how: service_login.How, name: str) -> bytes:
    if how == "launchd":
        agent = {"Label": name, "ProgramArguments": ["/x/rlx", "service", "run", "--at-login"]}
        return plistlib.dumps(agent)
    return f"[Service]\nExecStart=/x/rlx service run --at-login\n# {name}\n".encode()


def _machine(how: service_login.How, tool: Tool, home_dir: Path, *, named: bool) -> Machine:
    """Three homes' login items, this home's among them, and rlx's hooks in: a config dir this
    home connected, one of its account slots, ``~/.claude`` (the default home's, which this
    home did not connect) and a sibling whose settings cannot be read."""
    mine = service_login.label() if how == "launchd" else service_login.unit_name()
    if named:
        others = {"default": service_login.LABEL, "other": f"{service_login.LABEL}.{OTHER_TAGS[0]}"}
        if how == "systemd":
            others = {"default": "rlx.service", "other": f"rlx-{OTHER_TAGS[0]}.service"}
    else:
        others = {
            "other": f"{service_login.LABEL}.{OTHER_TAGS[0]}",
            "third": f"{service_login.LABEL}.{OTHER_TAGS[1]}",
        }
        if how == "systemd":
            others = {
                "other": f"rlx-{OTHER_TAGS[0]}.service",
                "third": f"rlx-{OTHER_TAGS[1]}.service",
            }
    labels = {"mine": mine, **others}
    folder = service_login.item_path(how).parent
    folder.mkdir(parents=True, exist_ok=True)
    items: dict[str, Path] = {}
    for whose, name in labels.items():
        item = folder / (f"{name}.plist" if how == "launchd" else name)
        item.write_bytes(_item_body(how, name))
        items[whose] = item
    slot = accounts_core.create_account()
    hooks = {
        "connected": _hooked(home_dir / ".claude-work", tool.script),
        "slot": _hooked(slot.config_dir, tool.script),
        "plain": _hooked(home_dir / ".claude", tool.script),
    }
    _record(hooks["connected"])
    hooks["broken"] = _broken_hooks(home_dir / ".claude-old", tool.script)
    bodies = {item: item.read_bytes() for item in items.values()}
    return Machine(items, labels, hooks, bodies)


def _booted_out(login_os: LoginOs) -> set[str]:
    """The labels (units) the run stopped and took away."""
    found: set[str] = set()
    for call in login_os.calls:
        if call[:2] == ("launchctl", "bootout"):
            found.add(call[2].rsplit("/", 1)[1])
        if call[:3] == ("systemctl", "--user", "disable"):
            found.add(call[-1])
    return found


def _named_run_left(machine: Machine, login_os: LoginOs, world: World) -> list[str]:
    """What a named home's run did that it should not have, or left that it should not."""
    wrong: list[str] = []
    if machine.items_gone() != {"mine"}:
        wrong.append(f"login items gone: {sorted(machine.items_gone())}")
    if machine.items_changed():
        wrong.append(f"login items changed: {sorted(machine.items_changed())}")
    if _booted_out(login_os) != {machine.labels["mine"]}:
        wrong.append(f"booted out: {sorted(_booted_out(login_os))}")
    if machine.unhooked() != {"connected", "slot"}:
        wrong.append(f"hooks taken from: {sorted(machine.unhooked())}")
    if world.execs:
        wrong.append("the package was removed")
    return wrong


def _machine_wide_left(machine: Machine, login_os: LoginOs, world: World) -> list[str]:
    """What a machine-wide run left that it should have taken."""
    wrong: list[str] = []
    if machine.items_gone() != set(machine.items):
        wrong.append(f"login items left: {sorted(set(machine.items) - machine.items_gone())}")
    if _booted_out(login_os) != set(machine.labels.values()):
        wrong.append(f"booted out: {sorted(_booted_out(login_os))}")
    if machine.unhooked() != {"connected", "slot", "plain"}:
        wrong.append(f"hooks taken from: {sorted(machine.unhooked())}")
    if not world.execs:
        wrong.append("the package was kept")
    return wrong


def _unnamed(question: str, machine: Machine, *, whose: set[str], hooks: set[str]) -> list[str]:
    """Each login item and hook dir the question should name and does not."""
    wanted = [str(machine.items[one]) for one in sorted(whose)]
    wanted += [str(machine.hooks[one]) for one in sorted(hooks)]
    return [name for name in wanted if name not in question]


def _asked(runner: CliRunner, monkeypatch: pytest.MonkeyPatch, *args: str) -> str:
    """The question ``rlx uninstall`` asks at a terminal, answered no."""
    asked: list[str] = []

    def confirm(text: str, **_: object) -> bool:
        asked.append(text)
        return False

    monkeypatch.setattr("aisquare.cli.install._stdin_is_a_terminal", lambda: True)
    monkeypatch.setattr("aisquare.cli.install.typer.confirm", confirm)
    result = runner.invoke(app, ["uninstall", *args])
    assert result.exit_code == 0, result.output
    (question,) = asked
    return question


# --- a named home's run ---------------------------------------------------------------------------


Mutant = Callable[[pytest.MonkeyPatch], None]


def _every_item_anyway(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service_login, "forget_at_login", lambda *, every=True: REAL_FORGET())


def _every_hook_anyway(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lifecycle, "_homes_own", lambda *_args: True)


def _the_package_anyway(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both of the package's gates as rc had them, blind to the run's scope."""
    monkeypatch.setattr(
        lifecycle.UninstallReport,
        "package_runs",
        property(lambda report: not report.failed and report.plan.package_reason is None),
    )

    def remove_package(plan: lifecycle.UninstallPlan, *, stdout_to_stderr: bool) -> None:
        if plan.package_reason is None:
            install_route.exec_replace(
                plan.package_argv, env=plan.package_env, stdout_to_stderr=stdout_to_stderr
            )

    monkeypatch.setattr(lifecycle, "remove_package", remove_package)


NAMED_MUTANTS: dict[str, Mutant] = {
    "every-item": _every_item_anyway,
    "every-hook": _every_hook_anyway,
    "the-package": _the_package_anyway,
}


@pytest.mark.parametrize("how", ["launchd", "systemd"])
@pytest.mark.parametrize("mutant", [None, *NAMED_MUTANTS])
def test_a_named_homes_uninstall_takes_only_its_own(
    how: service_login.How,
    mutant: str | None,
    named_uninstall: None,
    tool: Tool,
    world: World,
    runner: CliRunner,
    isolated_agent_home: Path,
    no_real_login_item: LoginOs,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its own login item and the hooks of the dirs it connected or holds; never the default
    home's item or ``~/.claude``, another named home's item, or the program. A mutant that
    takes more is caught."""
    if how == "systemd":
        monkeypatch.setattr(service_login, "_platform", lambda: "linux")
        monkeypatch.setattr(service_login, "_systemd_runs", lambda: True)
    assert service_login.named_home() is not None, "the premise: the suite's home is named"
    machine = _machine(how, tool, isolated_agent_home, named=True)
    if mutant is not None:
        NAMED_MUTANTS[mutant](monkeypatch)

    ran = runner.invoke(app, ["--json", "uninstall", "--yes"])

    wrong = _named_run_left(machine, no_real_login_item, world)
    if ran.exit_code != 0:
        wrong.append(f"exit {ran.exit_code}")  # a mutant whose run fails is caught too
    assert (wrong == []) is (mutant is None), (wrong, ran.output)
    if mutant is None:
        report = _one_object(ran.stdout)
        assert report["package"]["runs"] is False
        assert "--all removes it" in report["package"]["reason"]


def test_a_named_homes_plan_names_what_it_takes_and_what_it_leaves(
    named_uninstall: None,
    tool: Tool,
    world: World,
    runner: CliRunner,
    isolated_agent_home: Path,
) -> None:
    machine = _machine("launchd", tool, isolated_agent_home, named=True)

    plan = _one_object(runner.invoke(app, ["--json", "uninstall", "--dry-run"]).stdout)
    human = runner.invoke(app, ["uninstall", "--dry-run"]).stdout

    assert plan["scope"] == {"machine_wide": False, "home": str(paths.aisquare_home())}
    assert plan["login_items"] == [str(machine.items["mine"])]
    assert set(plan["login_items_kept"]) == {
        str(machine.items["default"]),
        str(machine.items["other"]),
    }
    assert {site["config_dir"] for site in plan["hooks"]} == {
        str(machine.hooks["connected"]),
        str(machine.hooks["slot"]),
    }
    kept = {site["config_dir"]: site["reason"] for site in plan["hooks_kept"]}
    assert set(kept) == {str(machine.hooks["plain"]), str(machine.hooks["broken"])}
    assert kept[str(machine.hooks["broken"])] is not None, "another's, so it blocks nothing"
    assert plan["unreadable"] == [] and plan["package"]["runs"] is False
    assert plan["refusal"] is None
    assert "for the other homes (--all removes these too):" in human, human
    assert f"the login item {machine.items['default']}" in human, human


def test_a_named_homes_question_names_its_own_and_counts_what_stays(
    named_uninstall: None,
    tool: Tool,
    world: World,
    runner: CliRunner,
    isolated_agent_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    machine = _machine("launchd", tool, isolated_agent_home, named=True)

    question = _asked(runner, monkeypatch)

    assert _unnamed(question, machine, whose={"mine"}, hooks={"connected", "slot"}) == []
    assert str(machine.items["default"]) not in question, question
    assert "remove the package" not in question, question
    assert (
        "the program (other homes may run it), 2 other login items and rlx's hooks in 2 other "
        "directories stay: --all removes them too" in question
    ), question


# --- --all, and the default home ----------------------------------------------------------------


def _all_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        lifecycle, "uninstall_plan", lambda *, purge=False, every=False: REAL_PLAN(purge=purge)
    )


def _only_this_item(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        service_login, "forget_at_login", lambda *, every=True: REAL_FORGET(every=False)
    )


ALL_MUTANTS: dict[str, Mutant] = {"all-ignored": _all_ignored, "only-this-item": _only_this_item}


@pytest.mark.parametrize("how", ["launchd", "systemd"])
@pytest.mark.parametrize("mutant", [None, *ALL_MUTANTS])
def test_all_from_a_named_home_takes_every_homes_items_hooks_and_the_package(
    how: service_login.How,
    mutant: str | None,
    named_uninstall: None,
    tool: Tool,
    world: World,
    runner: CliRunner,
    isolated_agent_home: Path,
    no_real_login_item: LoginOs,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if how == "systemd":
        monkeypatch.setattr(service_login, "_platform", lambda: "linux")
        monkeypatch.setattr(service_login, "_systemd_runs", lambda: True)
    machine = _machine(how, tool, isolated_agent_home, named=True)
    machine.hooks.pop("broken").joinpath("settings.json").unlink()  # it would keep the package
    if mutant is not None:
        ALL_MUTANTS[mutant](monkeypatch)

    ran = runner.invoke(app, ["--json", "uninstall", "--all", "--yes"])

    wrong = _machine_wide_left(machine, no_real_login_item, world)
    if ran.exit_code != 0:
        wrong.append(f"exit {ran.exit_code}")
    assert (wrong == []) is (mutant is None), (wrong, ran.output)


def _names_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("aisquare.cli.install._listed", lambda names: names[0])


@pytest.mark.parametrize("mutant", [None, "names-one"])
@pytest.mark.parametrize("scope", ["--all", "default-home"])
def test_a_machine_wide_question_names_every_login_item_and_hook_dir(
    scope: str,
    mutant: str | None,
    tool: Tool,
    world: World,
    runner: CliRunner,
    isolated_agent_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``--all`` from a named home, and the default home's own run (machine-wide, as the hub
    ruled: #6064): the question names each thing it takes away. A question that names one of
    each list is caught."""
    if scope == "--all":
        monkeypatch.setattr(lifecycle, "_named_home_run", REAL_NAMED_HOME_RUN)
        args = ["--all"]
    else:
        monkeypatch.setattr(service_login, "_named_home", lambda: None)
        args = []
    machine = _machine("launchd", tool, isolated_agent_home, named=scope == "--all")
    machine.hooks.pop("broken").joinpath("settings.json").unlink()
    if mutant is not None:
        _names_one(monkeypatch)

    question = _asked(runner, monkeypatch, *args)

    unnamed = _unnamed(question, machine, whose=set(machine.items), hooks=set(machine.hooks))
    assert (unnamed == []) is (mutant is None), (unnamed, question)
    assert question.endswith(f"; then remove the package ({lifecycle.hooks_looked_for()})?")


def test_the_default_homes_uninstall_is_machine_wide_as_before(
    tool: Tool,
    world: World,
    runner: CliRunner,
    isolated_agent_home: Path,
    no_real_login_item: LoginOs,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No ``--all`` needed: every home's item, every hook, then the package (hub #6064)."""
    monkeypatch.setattr(service_login, "_named_home", lambda: None)
    monkeypatch.setattr(lifecycle, "_named_home_run", REAL_NAMED_HOME_RUN)
    assert service_login.named_home() is None and not lifecycle._named_home_run()
    machine = _machine("launchd", tool, isolated_agent_home, named=False)
    machine.hooks.pop("broken").joinpath("settings.json").unlink()

    ran = runner.invoke(app, ["--json", "uninstall", "--yes"])

    assert ran.exit_code == 0, ran.output
    assert _machine_wide_left(machine, no_real_login_item, world) == []


def test_upgrade_still_takes_every_homes_item(
    named_uninstall: None, tool: Tool, isolated_agent_home: Path, no_real_login_item: LoginOs
) -> None:
    """A move to a release with no service changes the program other homes run: its step takes
    every home's item, from a named home too (``forget_at_login``'s default)."""
    machine = _machine("launchd", tool, isolated_agent_home, named=True)

    taken = service_login.forget_at_login()

    assert {item.path for item in taken.items} == set(machine.items.values())
    assert machine.items_gone() == set(machine.items)


def _kept(plan: Any) -> list[str]:
    return [str(site.config_dir) for site in plan.hooks_kept]


def test_another_homes_unreadable_settings_never_hold_a_named_homes_run_up(
    named_uninstall: None, tool: Tool, world: World, isolated_agent_home: Path
) -> None:
    """``~/.claude-old`` holds rlx's hooks in a file that cannot be read: the machine-wide run
    keeps the package for it; this home's run leaves it, as it is not this home's."""
    machine = _machine("launchd", tool, isolated_agent_home, named=True)

    named = lifecycle.uninstall_plan()
    everything = lifecycle.uninstall_plan(every=True)

    assert not named.blocked and str(machine.hooks["broken"]) in _kept(named)
    assert everything.blocked and everything.hooks_kept == ()


# --- a config dir another home connected too (the manager's refinement, #6110) ------------------


def _connects(home: Path, directory: Path) -> Path:
    """``home``'s agents.json, connecting ``directory`` for Claude Code."""
    home.mkdir(parents=True, exist_ok=True)
    registry = {"connected": ["claude-code"], "connections": {"claude-code": [str(directory)]}}
    (home / "agents.json").write_text(json.dumps(registry), encoding="utf-8")
    return home


def _default_home() -> Path:
    unnamed = {k: v for k, v in os.environ.items() if k not in ("RLX_HOME", "AISQUARE_HOME")}
    return paths.home_of(unnamed)[0]


def _named_by_its_item(home: Path, tag: str = "fedcba98") -> Path:
    """Another named home with a login item of its own, which names it."""
    item = service_login.launch_agents_dir() / f"{service_login.LABEL}.{tag}.plist"
    agent = {
        "Label": f"{service_login.LABEL}.{tag}",
        "ProgramArguments": ["/x/rlx", "service", "run", "--at-login"],
        "EnvironmentVariables": {"PATH": "/usr/bin", "RLX_HOME": str(home)},
    }
    item.write_bytes(plistlib.dumps(agent))
    return home


SHARED_MUTANTS: dict[str, Mutant] = {
    "finds-no-home": lambda mp: mp.setattr(lifecycle, "_other_homes", lambda _home: {}),
    "ignores-what-it-found": lambda mp: mp.setattr(
        lifecycle, "_also_connected_from", lambda *_args: None
    ),
}


@pytest.mark.parametrize("mutant", [None, *SHARED_MUTANTS])
@pytest.mark.parametrize("other", ["the-default-home", "a-home-its-login-item-names"])
def test_a_dir_another_home_connected_too_keeps_its_hooks_and_names_that_home(
    other: str,
    mutant: str | None,
    named_uninstall: None,
    tool: Tool,
    world: World,
    runner: CliRunner,
    isolated_agent_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    machine = _machine("launchd", tool, isolated_agent_home, named=True)
    shared = machine.hooks["connected"]
    if other == "the-default-home":
        keeper = _connects(_default_home(), shared)
    else:
        keeper = _connects(_named_by_its_item(tmp_path / "other home"), shared)
    if mutant is not None:
        SHARED_MUTANTS[mutant](monkeypatch)

    plan = _one_object(runner.invoke(app, ["--json", "uninstall", "--dry-run"]).stdout)
    human = runner.invoke(app, ["uninstall", "--dry-run"]).stdout
    ran = runner.invoke(app, ["--json", "uninstall", "--yes"])

    kept = {site["config_dir"]: site["reason"] for site in plan["hooks_kept"]}
    wrong: list[str] = []
    if kept.get(str(shared)) != f"also connected from {keeper}":
        wrong.append(f"kept: {kept}")
    if f"also connected from {keeper}" not in human:
        wrong.append("the plan does not name the home that keeps it")
    if "connected" in machine.unhooked():
        wrong.append("its hooks were taken")
    if plan["shared_unseen"]:
        wrong.append(f"warned of: {plan['shared_unseen']}")
    assert ran.exit_code == 0, ran.output
    assert (wrong == []) is (mutant is None), wrong


def _no_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every dir taken for this home's own: no warning of a home rlx cannot see."""
    monkeypatch.setattr(lifecycle, "_inside", lambda *_args: True)


@pytest.mark.parametrize("mutant", [None, "no-warning"])
def test_a_dir_no_home_rlx_can_find_connected_is_unhooked_with_a_warning_naming_it(
    mutant: str | None,
    named_uninstall: None,
    tool: Tool,
    world: World,
    runner: CliRunner,
    isolated_agent_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Other homes are there (the default home, one a login item names), and neither connected
    ``~/.claude-work``: a home rlx cannot find may have, so the plan, the --json and the
    question say so, naming it. The account slot, inside this home, is no one else's."""
    machine = _machine("launchd", tool, isolated_agent_home, named=True)
    shared = machine.hooks["connected"]
    _connects(_default_home(), isolated_agent_home / ".claude")
    _connects(_named_by_its_item(tmp_path / "other home"), isolated_agent_home / ".claude")
    if mutant is not None:
        _no_warning(monkeypatch)

    plan = _one_object(runner.invoke(app, ["--json", "uninstall", "--dry-run"]).stdout)
    human = runner.invoke(app, ["uninstall", "--dry-run"]).stdout
    question = _asked(runner, monkeypatch)

    warning = f"a home rlx cannot find that also connected {shared} loses rlx's hooks there"
    wrong: list[str] = []
    if plan["shared_unseen"] != [str(shared)]:
        wrong.append(f"--json warns of: {plan['shared_unseen']}")
    if f"⚠ {warning}" not in human:
        wrong.append("the plan does not warn")
    if f"(⚠ {warning}" not in question:
        wrong.append(f"the question does not warn: {question}")
    assert (wrong == []) is (mutant is None), wrong
    assert str(shared) in {site["config_dir"] for site in plan["hooks"]}, "taken all the same"


# --- round 2 (reviewer #6202, manager's round 2 on #91) ------------------------------------------


def _every_status_line(monkeypatch: pytest.MonkeyPatch) -> None:
    """The mutant: the plan's status lines read with no regard to whose dir they are in."""

    def plan(*, purge: bool = False, every: bool = False) -> lifecycle.UninstallPlan:
        found = REAL_PLAN(purge=purge, every=every)
        hooked = [Path(site.config_dir) for site in (*found.hooks, *found.hooks_kept)]
        mine = [one for one in hooked if agent_core.statusline_entry(one).kind == "ours"]
        return replace(found, statuslines=tuple(mine))

    monkeypatch.setattr(lifecycle, "uninstall_plan", plan)


@pytest.mark.parametrize("mutant", [None, "every-status-line"])
def test_a_named_run_keeps_another_homes_status_line(
    mutant: str | None,
    named_uninstall: None,
    tool: Tool,
    world: World,
    runner: CliRunner,
    isolated_agent_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """rlx's status line in ``~/.claude`` (the default home's) stays; the one in the dir this
    home connected goes with its hooks (MINOR 1)."""
    machine = _machine("launchd", tool, isolated_agent_home, named=True)
    for which in ("plain", "connected"):
        agent_core.install_statusline(machine.hooks[which])
        assert agent_core.statusline_entry(machine.hooks[which]).kind == "ours", "the premise"
    if mutant is not None:
        _every_status_line(monkeypatch)

    ran = runner.invoke(app, ["--json", "uninstall", "--yes"])

    assert ran.exit_code == 0, ran.output
    left = {
        which: agent_core.statusline_entry(machine.hooks[which]).kind
        for which in ("plain", "connected")
    }
    assert (left == {"plain": "ours", "connected": "none"}) is (mutant is None), left


REAL_TAKEN_REFUSAL = lifecycle.taken_refusal


@pytest.mark.parametrize("mutant", [None, "refuses-anyway"])
def test_another_programs_rlx_refuses_only_a_run_that_removes_the_package(
    mutant: str | None,
    named_uninstall: None,
    tool: Tool,
    isolated_agent_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another program's ``rlx`` where uv puts this tool's is at risk only from the package's
    removal: a named home's run leaves the package, so it is not refused; ``--all`` is (NIT)."""
    _machine("launchd", tool, isolated_agent_home, named=True)
    theirs = (tmp_path / "bin" / "rlx",)
    monkeypatch.setattr(install_route, "taken_commands", lambda _route: theirs)
    if mutant is not None:
        monkeypatch.setattr(
            lifecycle,
            "taken_refusal",
            lambda command, _taken, **kw: REAL_TAKEN_REFUSAL(command, theirs, **kw),
        )

    named = lifecycle.uninstall_plan().refusal
    everything = lifecycle.uninstall_plan(every=True).refusal

    assert everything is not None and everything.error == "command_taken"
    assert (named is None) is (mutant is None), named
