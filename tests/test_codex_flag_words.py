"""A Codex launch's refusal of a Claude Code flag says it in rlx's words in the app (R13; validator
#5592, gap 3).

The validator, in-process with ``enter_app()``: the Spawn dialog refused a Codex preset whose
args held ``--dangerously-skip-permissions`` with "team.profiles.coder.args:
--dangerously-skip-permissions is a Claude Code flag Codex has no equivalent for: Codex's
nearest, --dangerously-bypass-approvals-and-sandbox, drops its sandbox too; choose that in the
role's sandbox and approval_policy settings". The flag the person typed is fair to name. Codex's
own flag, a setting's key and the config path are not: the app names the preset, says Codex has
no equivalent, and says where in rlx the sandbox and approval are chosen. Every refusal of
``args_refusal``'s family is said the same way (``codex.APP_REASONS``), in the app and on the
phone, and the CLI's is byte for byte what it was.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from textual.pilot import Pilot

from aisquare.cli.ui.spawn import SpawnDialog
from aisquare.core import program as prog
from aisquare.core.agent_adapters import codex, get_adapter
from aisquare.core.config import FleetRoleSettings, RoleLaunchProfile, load_config, save_config
from aisquare.models import ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services.fleet import FleetError
from tests.test_asq_names_no_command import PHONE_GUARD
from tests.test_codex_account_switch import codex_on_path  # noqa: F401 - fixture, by name
from tests.test_fleet_service import (  # noqa: F401 - fixtures, by name
    FakeTmux,
    project,
    repo,
    tmux,
)
from tests.test_service_words_the_app_shows import FLAG, SHELL_LINE
from tests.test_ui_spawn import BIND_WORDS, Host, drive, note, settle

CODEX = get_adapter("codex")

SETTING_KEY = re.compile(
    r"\b[a-z]+(?:_[a-z]+)+\b|\b[a-z]+(?:\.[a-z_<>{}]+)+\b|config\.toml|key=value"
)
"""A setting's key or a config path, as the CLI says them: ``approval_policy``,
``mcp_servers``, ``browser_use``, ``team.profiles.coder.args``, ``config.toml``."""


def _app_says_no_codex_word(said: str, typed: str) -> None:
    """What the app shows: the flag the person typed, and no other flag, no setting's key or
    config path, no bind word and no shell line."""
    rest = said.replace(typed, "<typed>")
    for pattern in (FLAG, SETTING_KEY, BIND_WORDS, SHELL_LINE):
        found = pattern.search(rest)
        assert found is None, f"{found.group(0)!r} in {said!r}"
    assert PHONE_GUARD.search(rest) is None, said


def _both(args: list[str]) -> tuple[str | None, str | None]:
    """``args_refusal`` at a shell, then in the app."""
    shell = CODEX.args_refusal(args, may_prompt=False)
    prog.enter_app()
    try:
        app = CODEX.args_refusal(args, may_prompt=False)
    finally:
        prog.leave_app()
    return shell, app


def _foreign() -> Iterator[str]:
    yield from sorted(codex.FOREIGN_FLAGS)


@pytest.mark.parametrize("flag", list(_foreign()))
def test_each_claude_code_flag_codex_lacks_is_said_in_rlx_s_words_in_the_app(flag: str) -> None:
    """Every flag of ``FOREIGN_FLAGS``: the CLI's sentence byte for byte, the app's naming the
    flag given and none of Codex's, nor a setting's key."""
    shell, app = _both([flag])
    assert shell == (
        f"{flag} is a Claude Code flag Codex has no equivalent for: {codex.FOREIGN_FLAGS[flag]}"
    )
    assert app == (
        f"{flag} is a Claude Code flag Codex has no equivalent for: "
        f"{codex.APP_REASONS[codex.FOREIGN_FLAGS[flag]]}"
    )
    assert app is not None
    _app_says_no_codex_word(app, flag)


@pytest.mark.parametrize(
    ("args", "typed", "shell_said"),
    [
        (
            ["-c"],
            "-c",
            "-c without key=value is Claude Code's --continue, which Codex has no equivalent "
            f"for: {codex.FOREIGN_FLAGS['--continue']}",
        ),
        (
            ["-p"],
            "-p",
            "-p without a profile name is Claude Code's --print, which Codex has no equivalent "
            f"for: {codex.FOREIGN_FLAGS['--print']}; Codex's is --profile <name>",
        ),
    ],
    ids=["c-alone", "p-alone"],
)
def test_a_shared_short_flag_without_codex_s_value_is_said_in_rlx_s_words_in_the_app(
    args: list[str], typed: str, shell_said: str
) -> None:
    shell, app = _both(args)
    assert shell == shell_said
    assert app is not None and app.startswith(f"{typed} with no ")
    _app_says_no_codex_word(app, typed)


def test_a_p_that_names_no_profile_in_the_home_is_said_in_rlx_s_words_in_the_app(
    tmp_path: Path,
) -> None:
    args = ["-p", "fast"]
    shell = CODEX.args_refusal(args, may_prompt=False, home=tmp_path)
    prog.enter_app()
    try:
        app = CODEX.args_refusal(args, may_prompt=False, home=tmp_path)
    finally:
        prog.leave_app()
    assert shell == (
        "-p fast names no Codex profile (no fast.config.toml in its Codex home), so it is Claude "
        f"Code's --print, which Codex has no equivalent for: {codex.FOREIGN_FLAGS['--print']}; "
        "Codex's is --profile <name>"
    )
    assert app == (
        "-p fast names no profile in its Codex home, so it is Claude Code's print mode, which "
        f"Codex has no equivalent for: {codex.APP_REASONS[codex.FOREIGN_FLAGS['--print']]}"
    )
    _app_says_no_codex_word(app, "-p")


def test_every_reason_has_the_app_s_words_and_the_permission_ones_say_where() -> None:
    assert set(codex.APP_REASONS) == set(codex.FOREIGN_FLAGS.values())
    for flag in ("--permission-mode", "--dangerously-skip-permissions", "--allowedTools"):
        said = codex.APP_REASONS[codex.FOREIGN_FLAGS[flag]]
        assert said.endswith("in Settings ▸ App settings ▸ Roles"), said
    assert codex.IN_THE_ROLES.startswith("choose the role's sandbox and approval")


def test_the_phone_is_told_the_app_s_words() -> None:
    """A restart or a switch from the phone meets the same refusal (``prog.for_the_phone``)."""
    flag = "--dangerously-skip-permissions"
    with prog.for_the_phone():
        said = CODEX.args_refusal([flag], may_prompt=False)
    assert said == _both([flag])[1]


def _codex_preset(args: list[str], role_args: list[str] | None = None) -> None:
    """The coder role's preset runs Codex with ``args``; its own Codex args are ``role_args``."""
    config = load_config()
    config.fleet.roles["coder"] = FleetRoleSettings(
        worktree=False, agent_args={"codex": role_args or []}
    )
    config.team.profiles["coder"] = RoleLaunchProfile(agent="codex", args=args)
    save_config(config)


GAP_3 = (
    "--dangerously-skip-permissions is a Claude Code flag Codex has no equivalent for: Codex's "
    "nearest, --dangerously-bypass-approvals-and-sandbox, drops its sandbox too; choose that in "
    "the role's sandbox and approval_policy settings"
)
"""The validator's sentence, after the setting it came from: the CLI's, byte for byte."""


def test_the_spawn_dialog_says_a_codex_preset_s_claude_code_flag_in_rlx_s_words(
    tmux: FakeTmux,  # noqa: F811
    codex_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    """The validator's gap 3, by the real Spawn dialog (``str(FleetError)``) with the app up in
    this process; and the CLI's spawn says what it always said."""
    _codex_preset(["--dangerously-skip-permissions"])

    async def scenario(pilot: Pilot[None], host: Host, dialog: SpawnDialog) -> str | None:
        await pilot.click("#spawn-submit")
        await settle(pilot)
        return note(dialog, "#spawn-status")

    prog.enter_app()
    try:
        said = drive(project, scenario)
    finally:
        prog.leave_app()
    with pytest.raises(FleetError) as at_a_shell:
        fleet_service.spawn(project, "coder", agent="codex")

    assert said == (
        "the coder preset's args: --dangerously-skip-permissions is a Claude Code flag Codex "
        "has no equivalent for: Codex's nearest, a full-access sandbox that never asks, drops "
        "its sandbox too: choose the role's sandbox and approval in Settings ▸ App settings ▸ "
        "Roles"
    )
    assert said is not None
    _app_says_no_codex_word(said, "--dangerously-skip-permissions")
    assert str(at_a_shell.value) == f"team.profiles.coder.args: {GAP_3}"
    assert tmux.spawned == []


def test_the_role_s_own_codex_args_are_named_as_the_app_names_them(
    tmux: FakeTmux,  # noqa: F811
    codex_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    """The second list a launch reads, ``fleet.roles.<role>.agent_args.codex``: the app names
    the role's own Codex args, never the config path."""
    _codex_preset([], ["--permission-mode", "plan"])
    prog.enter_app()
    try:
        with pytest.raises(FleetError) as in_the_app:
            fleet_service.spawn(project, "coder", agent="codex")
    finally:
        prog.leave_app()
    with pytest.raises(FleetError) as at_a_shell:
        fleet_service.spawn(project, "coder", agent="codex")

    said = str(in_the_app.value)
    assert said.startswith("the coder role's own Codex args: --permission-mode is a Claude ")
    _app_says_no_codex_word(said, "--permission-mode")
    assert str(at_a_shell.value) == (
        "fleet.roles.coder.agent_args.codex: --permission-mode is a Claude Code flag Codex has "
        "no equivalent for: Codex's permissions are the role's sandbox and approval_policy "
        "settings"
    )
    assert tmux.spawned == []


def test_the_app_s_words_sent_as_the_shell_s_fail_the_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The mutant: with the app's reasons the shell's (as at rc 3d5adfc8), the check fails on
    Codex's own flag; with the app side dropped altogether, on the setting's key."""
    flag = "--dangerously-skip-permissions"
    shells = {why: why for why in codex.FOREIGN_FLAGS.values()}
    monkeypatch.setattr(codex, "APP_REASONS", shells)
    app = _both([flag])[1]
    assert app is not None
    with pytest.raises(AssertionError, match="--dangerously-bypass-approvals-and-sandbox"):
        _app_says_no_codex_word(app, flag)
    monkeypatch.undo()
    monkeypatch.setattr(prog, "shell_advice", lambda text, app="": text)
    with pytest.raises(AssertionError, match="approval_policy"):
        _app_says_no_codex_word(_both(["--permission-mode"])[1] or "", "--permission-mode")
