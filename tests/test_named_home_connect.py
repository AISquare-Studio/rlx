"""A named home never offers a one-click Connect on another rlx home's config dir (RB2).

Found by #87's sandbox try (board note 6052): under ``RLX_HOME``, the Doctor listed the live
``~/.claude`` as "found on disk, not connected in this home", and its hint was a button
(``agents connect`` is in ``onboarding.KNOWN_FIXES``). One click pointed the live hooks at
the sandbox's build. Hooks name a program, never a home: a plain ``claude`` session runs the
program they name against the home its own environment names, the default one, so that
click ran the sandbox's build in every live session.

Every test here runs in a sandbox: the suite's own home is a named one (``AISQUARE_HOME``, a
temp folder), the test's HOME is a temp folder, and the stand-in "other home" is the default
home made under it, ``~/.rlx``, whose ``agents.json`` lists a fake ``~/.claude`` whose hooks
run a stand-in install of rlx that is not this one. Nothing real is read or written.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.cli.ui.views import welcome
from aisquare.cli.ui.views.doctor import names_a_command, ui_way
from aisquare.core import agents as agent_core
from aisquare.core import claude_accounts as accounts_core
from aisquare.core import paths
from aisquare.core import program as prog
from aisquare.core.agent_adapters import get_adapter
from aisquare.core.version import __version__
from aisquare.models import CheckStatus, DoctorCheck
from aisquare.services import agents as agents_service
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import diagnostics, first_run, onboarding

CLAUDE = "claude-code"
CODEX = "codex"
OLD = "0.0.1"
"""The version the other install answers: not this one's, so its hooks grade as stale."""

#: The Accounts page's own words: the ▾ beside its add button lists every kind, whichever one
#: the button itself adds (the one last chosen there).
CLAUDE_IN_APP = (
    "add an account of this home's own with the ▾ beside + Add, then Claude Code, "
    "on the Accounts page"
)
CODEX_IN_APP = (
    "add an account of this home's own with the ▾ beside + Add, then Codex, on the Accounts page"
)


# --- the sandbox ---------------------------------------------------------------------------


def _program(path: Path) -> Path:
    """A program that starts: another install of rlx, as its hooks name it (a ``.cmd`` on
    Windows, which is what Windows runs). The suite's probe answers for its version."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        path = path.with_name(path.name + ".cmd")
        path.write_text(f"@echo off\r\necho rlx {OLD}\r\n", encoding="utf-8")
        return path
    path.write_text(f"#!/bin/sh\necho 'rlx {OLD}'\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _hooks_run(settings: Path, program: Path, *, drop: tuple[str, ...] = ()) -> None:
    """Point every rlx hook in ``settings`` at ``program``, as another install's connect wrote
    them; without the events in ``drop``, as an install that knew fewer of them wrote them."""
    data = json.loads(settings.read_text(encoding="utf-8"))
    for event in drop:
        data["hooks"].pop(event)
    for groups in data["hooks"].values():
        for group in groups:
            for item in group["hooks"]:
                sub = item["command"].rsplit(" hook ", 1)[1]
                item["command"] = f"{agent_core._quote(str(program))} hook {sub}"
    settings.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _list_in(home: Path, agent: str, config_dir: Path) -> None:
    """Record ``config_dir`` as connected in the home at ``home``, as its connect records it."""
    registry = {"connected": [agent], "connections": {agent: [str(config_dir)]}}
    paths.agents_registry_path(home).write_text(json.dumps(registry), encoding="utf-8")


def _snapshot(directory: Path) -> dict[str, tuple[bytes, int]]:
    """Every file under ``directory``, with its bytes and when it was last written."""
    return {
        str(path.relative_to(directory)): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


def _stale(monkeypatch: pytest.MonkeyPatch, program: Path) -> None:
    """The other install answers its own version, older than this one."""

    def answers(argv: list[str], **_kwargs: object) -> str:
        return OLD if Path(argv[0]) == program else __version__

    monkeypatch.setattr(agent_core, "hook_binary_version", answers)


def _connects(fixes: list[onboarding.FixCommand]) -> list[tuple[str, ...]]:
    """The buttons among ``fixes`` that would run a Connect."""
    return [fix.argv for fix in fixes if fix.argv[:2] == ("agents", "connect")]


@pytest.fixture
def other_install(tmp_path: Path) -> Path:
    """The program the other home's hooks run: an install of rlx that is not this one."""
    return _program(tmp_path / "other-install" / "bin" / "aisquare")


@pytest.fixture
def default_home() -> Path:
    """The default home, ``~/.rlx`` under this test's own HOME: the other home."""
    home = Path.home() / paths.HOME_NAME
    home.mkdir()
    return home


@pytest.fixture
def claude_on_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        agent_core, "on_path", lambda name: "/opt/homebrew/bin/claude" if name == CLAUDE else None
    )


@pytest.fixture
def live_claude(
    isolated_agent_home: Path, other_install: Path, default_home: Path, claude_on_path: None
) -> Path:
    """``~/.claude`` as the live install leaves it: the default home connected it, and its
    hooks run that install."""
    claude = isolated_agent_home / ".claude"
    agent_core.install_hooks(CLAUDE, claude)
    _hooks_run(claude / "settings.json", other_install)
    _list_in(default_home, CLAUDE, claude)
    return claude


@pytest.fixture
def in_app() -> Iterator[None]:
    """What is built inside is shown in asq (R13: no shell command)."""
    prog.enter_app()
    try:
        yield
    finally:
        prog.leave_app()


# --- which home is named -------------------------------------------------------------------


def test_a_home_a_variable_names_is_named_and_the_default_homes_own_path_is_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert paths.this_home_is_named(), "the suite's home, a temp folder AISQUARE_HOME names"
    monkeypatch.setenv(paths.HOME_ENV_VAR, str(Path.home() / paths.HOME_NAME))
    assert not paths.this_home_is_named(), "~/.rlx by name is the default home"
    monkeypatch.setenv(paths.HOME_ENV_VAR, str(Path.home() / paths.OLD_HOME_NAME))
    assert not paths.this_home_is_named(), "~/.aisquare, as the fleet hands it to its windows"
    monkeypatch.delenv(paths.HOME_ENV_VAR)
    assert not paths.this_home_is_named()
    monkeypatch.setenv(paths.RLX_HOME_ENV, str(Path.home() / "rlx-try"))
    assert paths.this_home_is_named()
    assert paths.default_home() == Path.home() / paths.HOME_NAME


# --- the Doctor ----------------------------------------------------------------------------


def test_the_doctor_says_whose_the_dir_is_and_offers_no_connect(
    live_claude: Path, default_home: Path, other_install: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#87's probe, inverted: the live ``~/.claude``, its hooks an older install's, gets this
    home's way to an account and no Connect, in the shell's words and in asq's."""
    _stale(monkeypatch, other_install)
    before = _snapshot(live_claude)

    check = diagnostics._check_claude_code()

    assert check.status is CheckStatus.warn
    said = f"{live_claude} belongs to another rlx home (the one at {default_home})"
    assert said in check.detail, check.detail
    assert check.fix == "add an account of this home's own: rlx accounts add", check.fix
    assert check.ui_fix == CLAUDE_IN_APP[:1].upper() + CLAUDE_IN_APP[1:]
    assert not names_a_command(check.ui_fix)
    assert ui_way(check, {}) == check.ui_fix
    assert onboarding.fix_commands([check]) == []
    assert _snapshot(live_claude) == before


def test_the_row_says_only_whose_the_dir_is_never_what_its_hooks_run(
    live_claude: Path,
    default_home: Path,
    other_install: Path,
    isolated_agent_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reviewer of #727, MINOR 1: the row said "hooks in ~/.claude point at <its install>"
    beside "~/.claude belongs to another rlx home … leaves it alone". What another home's
    hooks run is that home's to grade. This home's own directory, beside it, running the
    same stale install, is still told what its hooks run, and only it."""
    _stale(monkeypatch, other_install)
    mine = isolated_agent_home / ".claude-mine"
    agent_core.install_hooks(CLAUDE, mine)
    _hooks_run(mine / "settings.json", other_install)
    agent_core.set_connected(CLAUDE, True, mine)

    check = diagnostics._check_claude_code()

    assert check.status is CheckStatus.warn
    assert f"{live_claude} belongs to another rlx home (the one at {default_home})" in check.detail
    assert f"hooks in {mine} point at {other_install} ({OLD})" in check.detail, check.detail
    assert "not connected in this home" not in check.detail, "its label, in that clause"
    assert _connects(onboarding.fix_commands([check])) == [
        ("agents", "connect", CLAUDE, "--config-dir", str(mine))
    ]


def test_a_dir_whose_hooks_run_a_program_that_is_gone_stays_this_homes_to_repair(
    runner: CliRunner,
    isolated_agent_home: Path,
    other_install: Path,
    tmp_path: Path,
    claude_on_path: None,
) -> None:
    """Reviewer of #727, NIT 1: hooks naming a program that is gone fail on every event, and
    no install is behind them, so a directory no home lists keeps its Connect, which repairs
    it, as upgrade's refresh reads it. So does one this home connected whose hooks run
    another install."""
    old = isolated_agent_home / ".claude-old"
    agent_core.install_hooks(CLAUDE, old)
    _hooks_run(old / "settings.json", tmp_path / "gone" / "bin" / "aisquare")
    ours = isolated_agent_home / ".claude-ours"
    agent_core.install_hooks(CLAUDE, ours)
    _hooks_run(ours / "settings.json", other_install)
    agent_core.set_connected(CLAUDE, True, ours)

    assert agent_core.other_home(CLAUDE, old) is None
    assert agent_core.other_home(CLAUDE, ours) is None
    fixes = onboarding.fix_commands([diagnostics._check_claude_code()])
    assert ("agents", "connect", CLAUDE, "--config-dir", str(old)) in _connects(fixes)
    result = runner.invoke(app, ["agents", "connect", CLAUDE, "--config-dir", str(old)])
    assert result.exit_code == 0, result.output
    binaries = {agent_core.hook_binary(c) for c in agent_core.hook_commands(CLAUDE, old)}
    assert binaries and all(b is not None and agent_core.same_install(b) for b in binaries)


def test_an_older_installs_partial_hooks_get_no_connect_either(
    live_claude: Path, default_home: Path, other_install: Path
) -> None:
    """The other branch that offered Connect: hooks missing events (an older install), which
    read as "missing or outdated"."""
    _hooks_run(live_claude / "settings.json", other_install, drop=("Stop", "SessionEnd"))
    before = _snapshot(live_claude)

    check = diagnostics._check_claude_code()

    assert check.status is CheckStatus.warn
    assert f"belongs to another rlx home (the one at {default_home})" in check.detail
    assert "missing or outdated" not in check.detail, "said as another home's, not as broken"
    assert "agents connect" not in (check.fix or "")
    assert _connects(onboarding.fix_commands([check])) == []
    assert _snapshot(live_claude) == before


def test_hooks_running_another_install_in_a_dir_this_home_never_connected_are_its_too(
    isolated_agent_home: Path, other_install: Path, claude_on_path: None
) -> None:
    """No default home lists it: the program its hooks run is named instead."""
    work = isolated_agent_home / ".claude-work"
    agent_core.install_hooks(CLAUDE, work)
    _hooks_run(work / "settings.json", other_install, drop=("Stop",))

    check = diagnostics._check_claude_code()

    assert f"{work} belongs to another rlx install ({other_install})" in check.detail
    # The unmade ~/.claude this shell's sessions read keeps its bare Connect: it is no one's.
    assert _connects(onboarding.fix_commands([check])) == [("agents", "connect", CLAUDE)]


def test_a_healthy_dir_of_another_home_is_named_on_the_ok_row(
    live_claude: Path, default_home: Path
) -> None:
    """Its hooks complete and current (the suite's probe answers this version): ok, and
    said to be the other home's, not "not connected in this home"."""
    check = diagnostics._check_claude_code()

    assert check.status is CheckStatus.ok, check
    assert (
        f"{live_claude} holds the hooks of another rlx home (the one at {default_home})"
        in check.detail
    )
    assert "not connected in this home" not in check.detail


def test_no_button_runs_a_connect_on_another_homes_dir_whatever_a_hint_says(
    live_claude: Path, isolated_agent_home: Path
) -> None:
    """The button list's own guard, whichever row names it: by ``--config-dir``, and bare,
    where it means the directory sessions from this shell read (``~/.claude`` here). A
    directory connected nowhere keeps its button."""
    nowhere = isolated_agent_home / ".claude2"
    nowhere.mkdir(parents=True)
    rows = [
        DoctorCheck(
            name="one",
            status=CheckStatus.warn,
            detail="x",
            fix=agents_service.config_dir_command("connect", CLAUDE, live_claude),
        ),
        DoctorCheck(
            name="two", status=CheckStatus.warn, detail="x", fix="rlx agents connect claude-code"
        ),
        DoctorCheck(
            name="three",
            status=CheckStatus.warn,
            detail="x",
            fix=agents_service.config_dir_command("connect", CLAUDE, nowhere),
        ),
    ]

    assert _connects(onboarding.fix_commands(rows)) == [
        ("agents", "connect", CLAUDE, "--config-dir", str(nowhere))
    ]


def test_without_the_guard_the_button_comes_back(
    live_claude: Path, other_install: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The control: with the other-home answer taken away, the same sandbox gives #87's
    button again, so the tests above fail for what they claim."""
    _stale(monkeypatch, other_install)
    monkeypatch.setattr(agent_core, "other_home", lambda *_args, **_kwargs: None)

    check = diagnostics._check_claude_code()

    assert _connects(onboarding.fix_commands([check])) == [
        ("agents", "connect", CLAUDE, "--config-dir", str(live_claude))
    ]


# --- the CLI: only with explicit intent, and a warning that names the other home -------------


def test_connect_refuses_another_homes_dir_unless_told_to_take_it_over(
    runner: CliRunner, live_claude: Path, default_home: Path
) -> None:
    """What asq's Connect would have run, by ``--config-dir`` and bare: refused, naming the
    other home, this home's own way and the flag; nothing written, nothing recorded."""
    before = _snapshot(live_claude)
    whose = f"belongs to another rlx home (the one at {default_home})"

    for argv in (["--config-dir", str(live_claude)], []):
        result = runner.invoke(app, ["--json", "agents", "connect", CLAUDE, *argv])
        assert result.exit_code == 1, result.output
        payload = json.loads(result.stdout)
        assert payload["error"] == "other_home"
        assert whose in payload["detail"]
        assert "rlx accounts add" in payload["detail"]
        assert "--take-over" in payload["detail"]
    with pytest.raises(agents_service.OtherHomeError) as raised:
        agents_service.connect(CLAUDE, live_claude)

    assert raised.value.other.home == default_home
    assert _snapshot(live_claude) == before
    assert agent_core.connected_dirs(CLAUDE) == []


def test_take_over_connects_it_and_warns_naming_the_other_home(
    runner: CliRunner, live_claude: Path, default_home: Path
) -> None:
    result = runner.invoke(
        app, ["agents", "connect", CLAUDE, "--config-dir", str(live_claude), "--take-over"]
    )

    assert result.exit_code == 0, result.output
    assert "warning:" in result.output
    assert (
        f"{live_claude} belonged to another rlx home (the one at {default_home})" in result.output
    )
    binaries = {agent_core.hook_binary(c) for c in agent_core.hook_commands(CLAUDE, live_claude)}
    assert binaries and all(b is not None and agent_core.same_install(b) for b in binaries)
    assert [agent_core.dir_identity(d) for d in agent_core.connected_dirs(CLAUDE)] == [
        agent_core.dir_identity(live_claude)
    ]


# --- Welcome, the Accounts page, Codex -------------------------------------------------------


def test_welcome_step_two_names_another_homes_dir_and_hides_connect(
    live_claude: Path, other_install: Path, default_home: Path, in_app: None
) -> None:
    _hooks_run(live_claude / "settings.json", other_install, drop=("Stop",))  # not connected
    before = _snapshot(live_claude)

    state = first_run.probe_claude(sign_in=False, which=lambda _name: "/opt/claude")
    text = welcome.claude_text(state, platform=sys.platform).plain

    assert state.other_home and not state.connected
    assert state.refused is not None, "the condition that hides step 2's Connect"
    assert state.refused_remedies == (CLAUDE_IN_APP,)
    assert f"belongs to another rlx home (the one at {default_home})" in text
    assert "the ▾ beside + Add, then Claude Code, on the Accounts page" in text
    assert "Connect installs" not in text
    assert not names_a_command(text), text
    assert _snapshot(live_claude) == before


def test_a_sign_in_on_the_plain_account_leaves_another_homes_hooks_alone(
    live_claude: Path, default_home: Path
) -> None:
    """The Accounts page's Log in on the plain account (``~/.claude`` here) wires its hooks
    once the login lands: not where they are another home's."""
    (live_claude.parent / ".claude.json").write_text(
        '{"oauthAccount": {"emailAddress": "fixture@example.com"}}', encoding="utf-8"
    )
    before = _snapshot(live_claude)
    account = accounts_core.default_account()
    assert agent_core.dir_identity(account.config_dir) == agent_core.dir_identity(live_claude)

    status = accounts_service.complete_sign_in(account)

    assert status.detail is not None
    assert f"belongs to another rlx home (the one at {default_home})" in status.detail
    assert "hook setup failed" not in status.detail, "left alone on purpose, not a failure"
    assert _snapshot(live_claude) == before
    assert agent_core.connected_dirs(CLAUDE) == []


def test_codex_another_homes_home_gets_no_connect_on_the_doctor_or_welcome(
    isolated_agent_home: Path,
    other_install: Path,
    default_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    in_app: None,
) -> None:
    monkeypatch.setattr(agent_core, "on_path", lambda name: f"/opt/bin/{name}")
    codex = isolated_agent_home / ".codex"
    agent_core.install_hooks(CODEX, codex)
    settings = codex / get_adapter(CODEX).settings_name
    _hooks_run(settings, other_install, drop=("Stop",))
    _list_in(default_home, CODEX, codex)
    before = _snapshot(codex)

    rows = [
        check for check in diagnostics._check_other_agents(tmp_path) if str(codex) in check.detail
    ]
    state = first_run._probe_agent(
        get_adapter(CODEX), sign_in=False, which=lambda name: f"/opt/bin/{name}", cwd=None
    )

    assert [row.status for row in rows] == [CheckStatus.warn], rows
    assert f"belongs to another rlx home (the one at {default_home})" in rows[0].detail
    assert "agents connect" not in (rows[0].fix or "")
    assert rows[0].ui_fix == CODEX_IN_APP[:1].upper() + CODEX_IN_APP[1:]
    assert onboarding.fix_commands(rows) == []
    assert state.other_home and state.refused is not None and not state.connected
    assert state.refused_remedies == (CODEX_IN_APP,)
    assert _snapshot(codex) == before


# --- the default home is unchanged -----------------------------------------------------------


def test_the_default_home_still_connects_a_dir_connected_nowhere(
    runner: CliRunner,
    isolated_agent_home: Path,
    claude_on_path: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(paths.HOME_ENV_VAR, str(Path.home() / paths.HOME_NAME))
    claude = isolated_agent_home / ".claude"
    claude.mkdir(parents=True)

    fixes = onboarding.fix_commands([diagnostics._check_claude_code()])
    assert _connects(fixes) == [("agents", "connect", CLAUDE, "--config-dir", str(claude))]
    result = runner.invoke(app, ["agents", "connect", CLAUDE])

    assert result.exit_code == 0, result.output
    assert agent_core.hooks_installed(CLAUDE, claude)


def test_the_default_home_still_offers_connect_on_hooks_another_install_runs(
    isolated_agent_home: Path,
    other_install: Path,
    claude_on_path: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#84's repair, as it was: in the default home, hooks in ``~/.claude`` running another
    install (a stale checkout) get Connect, which points them at this one."""
    monkeypatch.setenv(paths.HOME_ENV_VAR, str(Path.home() / paths.HOME_NAME))
    claude = isolated_agent_home / ".claude"
    agent_core.install_hooks(CLAUDE, claude)
    _hooks_run(claude / "settings.json", other_install)
    _stale(monkeypatch, other_install)

    fixes = onboarding.fix_commands([diagnostics._check_claude_code()])

    assert _connects(fixes) == [("agents", "connect", CLAUDE, "--config-dir", str(claude))]


def test_a_named_home_still_connects_a_dir_connected_nowhere(
    runner: CliRunner, isolated_agent_home: Path, claude_on_path: None
) -> None:
    """Not every directory outside a named home is another's: one with no rlx hooks is
    connected nowhere, and Connect is offered, and works, as before."""
    claude = isolated_agent_home / ".claude"
    claude.mkdir(parents=True)

    fixes = onboarding.fix_commands([diagnostics._check_claude_code()])
    result = runner.invoke(app, ["agents", "connect", CLAUDE])

    assert _connects(fixes) == [("agents", "connect", CLAUDE, "--config-dir", str(claude))]
    assert result.exit_code == 0, result.output
    assert os.path.isfile(claude / "settings.json")


# --- the plain logins a named home shares (the hub's ruling on #90: a 0.10.2 known limit) ------

SHARED = " — this signs {} in for this whole computer, shared with your other rlx homes"


def test_a_sign_in_on_a_named_homes_plain_login_says_it_is_the_whole_computers(
    isolated_agent_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only on the plain login no variable points elsewhere, only in a named home; and in
    rlx's words (R13)."""
    note = accounts_service.shared_login_note
    plain, codex = accounts_core.default_account(), accounts_core.default_account(agent=CODEX)
    managed = plain.model_copy(update={"slot": 2, "managed": True})

    assert note(plain) == SHARED.format("Claude Code")
    assert note(codex) == SHARED.format("Codex")
    assert note(managed) == ""
    assert not names_a_command(note(plain))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(isolated_agent_home / "own-claude"))
    assert note(accounts_core.default_account()) == "", "a variable points it elsewhere"
    monkeypatch.delenv("CLAUDE_CONFIG_DIR")
    monkeypatch.setenv(paths.HOME_ENV_VAR, str(Path.home() / paths.HOME_NAME))
    assert note(plain) == "", "the default home's plain login is the computer's anyway"


def test_welcomes_sign_in_says_it_on_the_plain_login_only() -> None:
    """Step 2's *Sign in*, for Claude Code (the plain login) and for Codex: on its plain
    login (slot 0) it says so, on an added account's it does not."""

    def said(agent: str = CLAUDE, account_slot: int | None = None) -> str:
        state = first_run.ClaudeState(
            wanted="x",
            source="default",
            binary="/opt/x",
            signed_in=False,
            agent=agent,
            account_slot=account_slot,
        )
        return welcome.claude_text(state, platform=sys.platform).plain

    claude = said()
    codex_plain = said(agent=CODEX, account_slot=accounts_core.kind(CODEX).plain_slot)
    codex_added = said(agent=CODEX, account_slot=2)

    assert SHARED.format("Claude Code") in claude, claude
    assert SHARED.format("Codex") in codex_plain, codex_plain
    assert "whole computer" not in codex_added, codex_added
    assert not names_a_command(claude) and not names_a_command(codex_plain)


def test_the_in_app_way_to_an_own_account_names_what_the_accounts_page_shows() -> None:
    """K1R of #824, MINOR 3: the Doctor's fix, Welcome's step 2 and first run say to press what
    the page has: the ▾ beside its add button, and the ▾'s entry for the agent, by its name;
    never the button alone, which adds whichever kind was last chosen there."""
    from aisquare.cli.ui.views.accounts import account_kinds

    kinds = account_kinds(None)
    assert kinds[0].kind == CLAUDE and kinds[0].name == get_adapter(CLAUDE).label
    [codex] = [kind for kind in kinds if kind.kind == CODEX]
    assert codex.name.startswith(get_adapter(CODEX).label)
    claude_way = agents_service.add_own_account(CLAUDE, app=True)
    codex_way = agents_service.add_own_account(CODEX, app=True)
    assert (claude_way, codex_way) == (CLAUDE_IN_APP, CODEX_IN_APP)
    for way in (claude_way, codex_way):
        assert "Add Claude account" not in way and "Add Codex account" not in way
        assert not names_a_command(way), way
