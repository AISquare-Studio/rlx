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

import ast
import contextlib
import importlib
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType
from typing import NamedTuple, cast

import pytest
from textual.pilot import Pilot

from aisquare.cli.ui.spawn import SpawnDialog
from aisquare.core import program as prog
from aisquare.core.agent_adapters import codex, get_adapter
from aisquare.core.agent_adapters.types import (
    PRESETS_IN_SETTINGS,
    ROLES_IN_SETTINGS,
    PermissionIntent,
)
from aisquare.core.config import (
    AccountsSettings,
    FleetRoleSettings,
    FleetSettings,
    RoleLaunchProfile,
    load_config,
    save_config,
)
from aisquare.models import ProjectInfo, TeamTask
from aisquare.services import fleet as fleet_service
from aisquare.services import personas as personas_service
from aisquare.services import store_broker
from aisquare.services.fleet import FleetError
from tests.test_asq_names_no_command import PHONE_GUARD
from tests.test_codex_account_switch import codex_on_path  # noqa: F401 - fixture, by name
from tests.test_codex_fleet_parity import (  # noqa: F401 - fixture, by name
    THREAD_ONE,
    THREAD_TWO,
    Codex,
    _rollout,
    codex_agent,
)
from tests.test_fleet_auto_admission import Machine, machine  # noqa: F401 - fixture, by name
from tests.test_fleet_service import (  # noqa: F401 - fixtures, by name
    FakeTmux,
    claude_on_path,
    clock,
    project,
    repo,
    tmux,
)
from tests.test_service_words_the_app_shows import FLAG, SHELL_LINE, SWEPT
from tests.test_store_broker import _installed_at, beyond_tmp  # noqa: F401 - fixture, by name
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
        assert said.endswith(f"in {ROLES_IN_SETTINGS}"), said
    assert codex.IN_THE_ROLES.startswith("choose the role's sandbox and approval")
    # Where the rows are: Agent settings' Advanced, folded by default (tester #5654, nit 1).
    assert ROLES_IN_SETTINGS == "Settings ▸ App settings ▸ Agent settings ▸ Advanced ▸ Roles"


ROLES_ON_THE_MACHINE = "rlx's role settings on the machine"
"""Where the phone, which has no Settings page, says a role's sandbox and approval are chosen
(PL7): the app's :data:`ROLES_IN_SETTINGS`, on the machine."""


def test_the_phone_is_told_the_app_s_words_with_the_roles_on_the_machine() -> None:
    """A restart or a switch from the phone meets the same refusal (``prog.for_the_phone``),
    which says where the role's settings are: on the machine (PL7)."""
    flag = "--dangerously-skip-permissions"
    with prog.for_the_phone():
        said = CODEX.args_refusal([flag], may_prompt=False)
    app = _both([flag])[1]
    assert app is not None and ROLES_IN_SETTINGS in app
    assert said == app.replace(ROLES_IN_SETTINGS, ROLES_ON_THE_MACHINE)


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
        "the coder preset's args (in Settings ▸ App settings ▸ Agent settings ▸ Advanced ▸ "
        "Presets): --dangerously-skip-permissions is a Claude Code flag Codex has no equivalent "
        "for: Codex's nearest, a full-access sandbox that never asks, drops "
        "its sandbox too: choose the role's sandbox and approval in Settings ▸ App settings ▸ "
        "Agent settings ▸ Advanced ▸ Roles"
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
    assert said.startswith(
        "the coder role's own Codex args, which are set outside the app: --permission-mode is a "
        "Claude "
    )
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


# --- round 2: Codex's permission refusals and the notes a spawn or restart toasts ----------------
# (manager #5646 and #5655 on #86; tester #5654)


def _codex_refusal(build: Callable[[], object]) -> tuple[str, str]:
    """What ``build`` refuses with at a shell, then in the app."""

    def said() -> str:
        with pytest.raises(ValueError) as refused:
            build()
        return str(refused.value)

    shell = said()
    prog.enter_app()
    try:
        app = said()
    finally:
        prog.leave_app()
    return shell, app


PERMISSION_REFUSALS: dict[str, tuple[Callable[[], object], str]] = {
    "approve-for-me-beside-a-sandbox": (
        lambda: CODEX.fleet_args(
            "coder", "coder-1", None, sandbox="read-only", approve_for_me=True
        ),
        "Codex --approve-for-me reviews approvals in the workspace-write sandbox and cannot run "
        "with --sandbox read-only; set fleet.roles.coder.approve_for_me = false to use it",
    ),
    "approve-for-me-beside-an-approval": (
        lambda: CODEX.fleet_args("coder", "coder-1", None, approval="never", approve_for_me=True),
        "Codex --approve-for-me reviews approvals in the workspace-write sandbox and cannot run "
        "with --ask-for-approval never; set fleet.roles.coder.approve_for_me = false to use it",
    ),
    "approve-for-me-beside-its-own-args": (
        lambda: CODEX.fleet_args(
            "coder", "coder-1", None, approve_for_me=True, native=["--sandbox", "read-only"]
        ),
        "Codex --approve-for-me reviews approvals in the workspace-write sandbox and cannot run "
        "with --sandbox read-only; set fleet.roles.coder.approve_for_me = false to use it",
    ),
    "a-sandbox-and-a-permission-mode": (
        lambda: CODEX.fleet_args("coder", "coder-1", "plan", sandbox="read-only"),
        "Use --sandbox for Codex, without --permission-mode",
    ),
    "a-claude-code-permission-mode": (
        lambda: CODEX.fleet_args("coder", "coder-1", "auto"),
        "Codex permission mode must be read-only, workspace-write, or danger-full-access; Claude "
        "permission modes cannot be reused",
    ),
    "an-approval-codex-lacks": (
        lambda: CODEX.fleet_args("coder", "coder-1", None, approval="untrusted"),
        "Codex approval policy must be on-request or never, not 'untrusted'",
    ),
    "full-auto": (
        lambda: CODEX.permission_args(PermissionIntent.parse("full:auto"), "coder"),
        "Codex reviews approvals automatically only in the workspace-write sandbox; use full:ask "
        "or full:never",
    ),
}
"""Every refusal of Codex's permission combinations (``fleet_args``, ``_permission_flags``),
each with what the CLI says, byte for byte as at rc 3d5adfc8."""


@pytest.mark.parametrize("name", sorted(PERMISSION_REFUSALS))
def test_a_codex_permission_refusal_says_where_in_rlx_in_the_app_and_the_cli_s_whole(
    name: str,
) -> None:
    build, shell_said = PERMISSION_REFUSALS[name]
    shell, app = _codex_refusal(build)
    assert shell == shell_said
    _app_says_no_codex_word(app, "<none typed>")
    assert ROLES_IN_SETTINGS in app, app
    # The phone has no Spawn: where the app says to spawn it again, the phone says where
    # (manager #5876, nit 4); nor a Settings page: the role's settings are on the machine (PL7).
    spawned = app.replace(" spawn it again (", " spawn it again on the machine (")
    assert (spawned != app) == (name == "a-sandbox-and-a-permission-mode")
    phone = spawned.replace(ROLES_IN_SETTINGS, ROLES_ON_THE_MACHINE)
    with prog.for_the_phone():
        assert _codex_refusal_on_the_phone(build) == phone


def _codex_refusal_on_the_phone(build: Callable[[], object]) -> str:
    with pytest.raises(ValueError) as refused:
        build()
    return str(refused.value)


def test_the_approve_for_me_refusal_names_what_was_chosen_in_the_app() -> None:
    app = _codex_refusal(PERMISSION_REFUSALS["approve-for-me-beside-a-sandbox"][0])[1]
    assert app == (
        "Codex's approve for me reviews approvals only in the workspace-write sandbox, so it "
        "cannot run with the read-only sandbox: turn approve for me off for coder, or choose "
        f"another sandbox and approval, in {ROLES_IN_SETTINGS}"
    )
    own = _codex_refusal(PERMISSION_REFUSALS["approve-for-me-beside-its-own-args"][0])[1]
    assert "the sandbox or approval its own args give" in own


def test_app_settings_launch_line_says_a_refused_role_in_rlx_s_words() -> None:
    """App settings' line under each role says the refusal a spawn would meet
    (``app_settings.launch_line``): in the app, where in rlx, never Codex's flag or the key."""
    from aisquare.cli.ui.views.app_settings import launch_line

    settings = FleetRoleSettings(sandbox="read-only", approve_for_me=True)
    prog.enter_app()
    try:
        line = launch_line("coder", "codex", settings).plain
    finally:
        prog.leave_app()
    assert "refused at spawn" in line and ROLES_IN_SETTINGS in line, line
    _app_says_no_codex_word(line.split("refused at spawn — ", 1)[1], "<none typed>")


def test_a_role_s_permission_codex_cannot_read_names_the_role_not_its_key_in_the_app() -> None:
    settings = FleetRoleSettings(permission="bogus")
    shell = _fleet_refusal(
        lambda: fleet_service._permission_intent("coder", settings, None, native_given=False)
    )
    prog.enter_app()
    try:
        app = _fleet_refusal(
            lambda: fleet_service._permission_intent("coder", settings, None, native_given=False)
        )
    finally:
        prog.leave_app()
    assert shell.startswith("fleet.roles.coder.permission: permission intent must be ")
    assert app == (
        "the coder role's permission (bogus) cannot be read: choose one in Settings ▸ App "
        "settings ▸ Agent settings ▸ Advanced ▸ Roles"
    )
    _app_says_no_codex_word(app, "<none typed>")


def _fleet_refusal(build: Callable[[], object]) -> str:
    with pytest.raises(FleetError) as refused:
        build()
    return str(refused.value)


def test_the_legacy_extra_args_note_a_codex_spawn_toasts_says_the_preset_in_the_app(
    tmux: FakeTmux,  # noqa: F811
    codex_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    """Tester #5654's nit: the note every spawn and restart of a Codex role with legacy
    extra_args toasts (app.py's spawn_finished, on_agent_restarted) named the config path in the
    app. There it says where in rlx; the CLI's note is byte for byte."""
    config = load_config()
    config.fleet.roles["coder"] = FleetRoleSettings(worktree=False, extra_args=["--verbose"])
    save_config(config)

    shell = fleet_service.spawn(project, "coder", agent="codex").notes
    prog.enter_app()
    try:
        app = fleet_service.spawn(project, "coder", agent="codex", label="coder-2").notes
    finally:
        prog.leave_app()

    assert (
        "Legacy fleet extra_args apply only to Claude Code; use "
        "fleet.roles.coder.agent_args.codex for native arguments"
    ) in shell
    legacy = [toasted for toasted in app if "legacy extra args" in toasted]
    assert legacy == [
        "the coder role's legacy extra args apply only to Claude Code; give Codex its own args in "
        "the coder preset, in Settings ▸ App settings ▸ Agent settings ▸ Advanced ▸ Presets"
    ]
    for toasted in app:
        _app_says_no_codex_word(toasted, "<none typed>")


NOTE_SOURCES = (
    "services/fleet.py",
    "services/claude_accounts.py",
    "services/agent_launch.py",
    "services/handoff.py",
    "services/personas.py",
    "services/delivery.py",
    "services/one_model.py",
    "core/agent_adapters/codex.py",
    "core/agent_adapters/claude_code.py",
    "core/agent_adapters/kimi.py",
    "core/agent_adapters/types.py",
    "core/agent_adapters/native_models.py",
)
"""Where a spawn's, a restart's or a switch's notes are written, which the app toasts one by one
(``SpawnReceipt.notes``, ``RestartReceipt.notes``): the fleet's own, the account ladder's, the
launch's, the hand-off's, each agent's, a resumed thread's (``personas.resume_seam_note``,
reviewer #5774) and a typed prompt's (``delivery``, whose words a spawn's ``done`` gathers).
A function of another module a note is made by is read where it is called."""

NOTE_LISTS = frozenset({"notes", "failures"})
"""The names a receipt's notes are gathered under before it is made, and its fields. A list
spliced into one is one too, and so is the parameter one is handed to (:class:`_Sweep`)."""

ADDS = frozenset({"append", "extend", "insert"})
"""A list's own methods that add to it."""

READS_ONLY = frozenset(
    {"len", "list", "tuple", "sorted", "set", "fromkeys", "bool", "any", "all", "join", "dict"}
)
"""What a note list is handed to that reads it and adds nothing."""

NOTE_TYPES = frozenset({"SharedNote"})
"""A note's own type, a ``str`` made of its one text (``claude_accounts.SharedNote``)."""

SETTING_NAMES = frozenset(
    name
    for model in (FleetSettings, FleetRoleSettings, AccountsSettings)
    for name in model.model_fields
    if "_" in name
)
"""The settings a spawn reads, by the names the config file gives them (``busy_floor``,
``switch_at``, ``extra_args``…): those with a ``_``, which no English word has (tester #5701)."""

CONFIG_KEY = re.compile(
    r"\b(?:fleet|team|accounts|agents|ui|updates|projects|remote|experimental)\.[a-z_]+"
    r"|\b[a-z][a-z_]+ = [\"'\w]"
    r"|\[(?:fleet|accounts|team|ui|agents)\b[^\]]*\]"
    rf"|\b(?:{'|'.join(sorted(SETTING_NAMES, key=len, reverse=True))})\b"
)
"""A setting as the config file writes it: a dotted key, ``key = value``, a ``[table]``, or a
setting's own name alone."""

NAMED = (CONFIG_KEY, FLAG, SHELL_LINE)
"""What no note the app or the phone shows names: a setting's key, a flag (``--fresh``:
reviewer #5774, finding 1), or a line to type at a shell (#79's ``SHELL_LINE``)."""

DEEPEST = 6
"""How many bindings and calls deep the sweep reads a note."""

NOT_A_RECEIPT_S = {
    "skill_listing withheld: --settings already given": (
        "claude_code.tool_policy's note, which `launch` prints in the agent's own window and "
        "`team spawn` at a shell (cli/launch.py, cli/team.py): no fleet receipt carries it "
        "(tester #5701)"
    ),
}
"""Notes written in :data:`NOTE_SOURCES` that never reach a spawn's or restart's receipt, with
where they go instead."""

Function = ast.FunctionDef | ast.AsyncFunctionDef
_NOTHING = ast.Module(body=[], type_ignores=[])
SRC = Path(codex.__file__).resolve().parents[2]


def _callee(call: ast.Call) -> str | None:
    func = call.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)


def _advice(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and _callee(node) == "shell_advice"


def _shown(node: ast.AST) -> list[str]:
    """What the app and the phone show of an expression that builds a note: a literal, an
    f-string's literal parts, a ``+``'s two sides, and of a ``shell_advice`` its ``app=`` and its
    ``phone=``, never the shell's."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.JoinedStr):
        return [
            "".join(
                part.value
                if isinstance(part, ast.Constant) and isinstance(part.value, str)
                else "{}"
                for part in node.values
            )
        ]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return [left + right for left in _shown(node.left) for right in _shown(node.right)]
    if isinstance(node, ast.Call) and _advice(node):
        sides = [*node.args[1:2], *(kw.value for kw in node.keywords if kw.arg in ("app", "phone"))]
        return [said for side in sides for said in _shown(side)] or [""]
    return ["{}"]


def _own(function: ast.AST) -> Iterator[ast.AST]:
    """``function``'s nodes, not its nested functions'."""
    for child in ast.iter_child_nodes(function):
        if not isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            yield child
            yield from _own(child)


def _functions(tree: ast.AST) -> list[Function]:
    return [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)]


def _params(function: Function) -> tuple[list[str], list[str]]:
    """``function``'s positional parameters and its keyword-only ones."""
    arguments = function.args
    return [a.arg for a in arguments.posonlyargs + arguments.args], [
        a.arg for a in arguments.kwonlyargs
    ]


def _list_name(node: ast.AST | None) -> str | None:
    """The name a list is known by: ``notes``, ``self.notes``, ``receipt.notes``."""
    return getattr(node, "id", None) or getattr(node, "attr", None)


def _splices(node: ast.AST) -> Iterator[str]:
    """The names of the lists ``node`` adds whole: ``[*notes, *moved]``, ``installed``,
    ``dict.fromkeys(installed)``."""
    if isinstance(node, ast.Name):
        yield node.id
    elif isinstance(node, ast.List | ast.Tuple):
        for element in node.elts:
            if isinstance(element, ast.Starred):
                yield from _splices(element.value)
    elif isinstance(node, ast.Call) and _callee(node) in READS_ONLY and node.args:
        yield from _splices(node.args[0])
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        yield from _splices(node.left)
        yield from _splices(node.right)
    elif isinstance(node, ast.IfExp):
        yield from _splices(node.body)
        yield from _splices(node.orelse)


def _wholly_spliced(node: ast.AST, own: set[str]) -> bool:
    """Whether ``node`` adds only note lists, whole: ``moved``, ``dict.fromkeys(installed)``,
    ``[*notes, *typing]``, ``typing if … else []``."""
    if isinstance(node, ast.Name):
        return node.id in own
    if isinstance(node, ast.Call) and _callee(node) in READS_ONLY and node.args:
        return _wholly_spliced(node.args[0], own)
    if isinstance(node, ast.List | ast.Tuple):
        return all(isinstance(e, ast.Starred) and _wholly_spliced(e.value, own) for e in node.elts)
    if isinstance(node, ast.IfExp):
        return _wholly_spliced(node.body, own) and _wholly_spliced(node.orelse, own)
    return False


def _bound(target: ast.AST, value: ast.AST, name: str) -> list[tuple[ast.AST, int | None]]:
    """What a binding gives ``name`` among its targets: the element of a tuple bound to a tuple,
    else the value, with the place ``name`` takes in the tuple it returns."""
    if isinstance(target, ast.Name):
        return [(value, None)] if target.id == name else []
    if not isinstance(target, ast.Tuple | ast.List):
        return []
    if isinstance(value, ast.Tuple | ast.List) and len(value.elts) == len(target.elts):
        return [
            pair
            for t, v in zip(target.elts, value.elts, strict=True)
            for pair in _bound(t, v, name)
        ]
    return [
        (value, at) for at, t in enumerate(target.elts) if isinstance(t, ast.Name) and t.id == name
    ]


def _bindings(scope: ast.AST, name: str) -> list[tuple[ast.AST, int | None]] | None:
    """Everything ``name`` is bound to in ``scope``, or ``None`` where one cannot be read (a
    loop's or a ``with``'s, a parameter)."""
    found: list[tuple[ast.AST, int | None]] = []
    for node in _own(scope):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                found += _bound(target, node.value, name)
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            found += _bound(node.target, node.value, name)
        elif isinstance(node, ast.NamedExpr) and node.target.id == name:
            found.append((node.value, None))
        elif isinstance(node, ast.For | ast.withitem):
            looped = node.optional_vars if isinstance(node, ast.withitem) else node.target
            if looped is not None and any(
                isinstance(n, ast.Name) and n.id == name for n in ast.walk(looped)
            ):
                return None
    return found or None


def _element(value: ast.AST, at: int | None) -> ast.AST:
    """``value``, or its element ``at`` where a name takes that place in the tuple it returns
    (``receipt, resumed, more = _respawn(…)``: ``_respawn(…)[2]``)."""
    if at is None:
        return value
    return ast.copy_location(
        ast.Subscript(value=cast(ast.expr, value), slice=ast.Constant(at), ctx=ast.Load()), value
    )


def _items(name: str | None, value: ast.AST, own: set[str]) -> Iterator[tuple[str, ast.AST]]:
    """The notes ``value`` adds, each to be read, by ``name`` or as it is written: a list's
    items one by one, less the note lists spliced whole."""
    if _wholly_spliced(value, own):
        return
    if isinstance(value, ast.List | ast.Tuple):
        for element in value.elts:
            yield from _items(
                name, element.value if isinstance(element, ast.Starred) else element, own
            )
        return
    yield name or ast.unparse(value), value


class _Sweep:
    """The notes of ``sources`` (``{where: source}``; :data:`NOTE_SOURCES`), followed as the
    receipts gather them: each function's note lists (:data:`NOTE_LISTS`, every list spliced into
    one, every parameter one is handed to, to a fixpoint), each note read as the app and the
    phone show it, through what it is bound to and the functions it is made by, of any module."""

    def __init__(self, sources: dict[str, str]) -> None:
        self.trees: dict[str, ast.Module | None] = {
            where: ast.parse(source) for where, source in sources.items()
        }
        self.swept = list(sources)
        self.where: dict[int, str] = {}
        self.functions: list[Function] = []
        for where in self.swept:
            for function in _functions(self.trees[where] or _NOTHING):
                self.where[id(function)] = where
                self.functions.append(function)
        self.named: dict[str, list[Function]] = {}
        for function in self.functions:
            self.named.setdefault(function.name, []).append(function)
        self.classes = {
            node.name
            for where in self.swept
            for node in ast.walk(self.trees[where] or _NOTHING)
            if isinstance(node, ast.ClassDef)
        }
        self.lists = {id(function): set(NOTE_LISTS) for function in self.functions}
        self.leaks: set[str] = set()
        self._follow()

    # --- the note lists ---------------------------------------------------------------------

    def _follow(self) -> None:
        calls = {id(f): [n for n in _own(f) if isinstance(n, ast.Call)] for f in self.functions}
        changed = True
        while changed:
            changed = False
            for function in self.functions:
                own = self.lists[id(function)]
                found: set[str] = set()
                for call in calls[id(function)]:
                    for keyword in call.keywords:
                        if keyword.arg in NOTE_LISTS:
                            found |= set(_splices(keyword.value))
                    listed = call.func.value if isinstance(call.func, ast.Attribute) else None
                    if _callee(call) == "extend" and _list_name(listed) in own and call.args:
                        found |= set(_splices(call.args[0]))
                    changed |= self._hand_on(function, call, own)
                for node in _own(function):
                    if (
                        isinstance(node, ast.AugAssign)
                        and isinstance(node.op, ast.Add)
                        and _list_name(node.target) in own
                    ):
                        found |= set(_splices(node.value))
                if found - own:
                    own |= found
                    changed = True

    def _hand_on(self, function: Function, call: ast.Call, own: set[str]) -> bool:
        """A note list handed to a function of the sources is that function's parameter's; one
        handed to a function outside them is a leak, which fails the sweep until it is listed."""
        callee = _callee(call) or ""
        if callee in ADDS or callee in READS_ONLY or callee in self.classes:
            return False
        handed = [
            (at, arg.id)
            for at, arg in enumerate(call.args)
            if isinstance(arg, ast.Name) and arg.id in own
        ]
        given = [
            (kw.arg, kw.value.id)
            for kw in call.keywords
            if isinstance(kw.value, ast.Name)
            and kw.value.id in own
            and kw.arg is not None
            and kw.arg not in NOTE_LISTS
        ]
        if not handed and not given:
            return False
        targets = self.named.get(callee, [])
        if not targets:
            listed = ", ".join(name for _, name in [*handed, *given])
            self.leaks.add(f"{self.where[id(function)]}::{function.name}::{callee}({listed})")
            return False
        changed = False
        for target in targets:
            positional, keyword_only = _params(target)
            if isinstance(call.func, ast.Attribute) and positional[:1] in (["self"], ["cls"]):
                positional = positional[1:]
            names = [positional[at] for at, _ in handed if at < len(positional)]
            names += [name for name, _ in given if name in positional + keyword_only]
            for name in names:
                if name not in self.lists[id(target)]:
                    self.lists[id(target)].add(name)
                    changed = True
        return changed

    def adds(self, function: Function) -> Iterator[tuple[str, ast.AST]]:
        """What ``function`` adds to its note lists, each with the name the sweep gives it: an
        ``append``'s, ``extend``'s or ``insert``'s note, a ``+=``'s, a receipt's ``notes=`` and
        ``failures=`` items, and what a note list is bound to (``notes = [f"accounts: {n}" …]``;
        ``receipt, resumed, more = _respawn(…)``, by its name, ``more``). Less the note lists
        spliced whole, whose own adds are read where they are made."""
        own = self.lists.get(id(function), set(NOTE_LISTS))
        for node in _own(function):
            added: list[tuple[str | None, ast.AST]] = []
            if isinstance(node, ast.Call):
                listed = node.func.value if isinstance(node.func, ast.Attribute) else None
                if _callee(node) in ADDS and _list_name(listed) in own and node.args:
                    added.append((None, node.args[-1]))
                added += [(None, kw.value) for kw in node.keywords if kw.arg in NOTE_LISTS]
            elif (
                isinstance(node, ast.AugAssign)
                and isinstance(node.op, ast.Add)
                and _list_name(node.target) in own
            ):
                added.append((None, node.value))
            elif isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    for name in sorted(own):
                        added += [
                            (name, _element(value, at))
                            for value, at in _bound(target, node.value, name)
                        ]
            for called, value in added:
                yield from _items(called, value, own)

    # --- reading a note ---------------------------------------------------------------------

    def tree(self, where: str) -> ast.Module | None:
        if where not in self.trees:
            path = SRC / where
            self.trees[where] = (
                ast.parse(path.read_text(encoding="utf-8")) if path.is_file() else None
            )
        return self.trees[where]

    def module(self, where: str) -> ModuleType | None:
        try:
            return importlib.import_module(
                "aisquare." + where.removesuffix(".py").replace("/", ".")
            )
        except ImportError:
            return None

    def imported(self, where: str, name: str) -> tuple[str, str | None] | None:
        """Where ``name`` comes from in ``where``: ``(module, None)`` for a module imported as it,
        ``(module, function)`` for a function imported by name."""
        tree = self.tree(where)
        for node in tree.body if tree is not None else ():
            if not isinstance(node, ast.ImportFrom) or not (node.module or "").startswith(
                "aisquare"
            ):
                continue
            for alias in node.names:
                if (alias.asname or alias.name) != name:
                    continue
                base = (node.module or "").removeprefix("aisquare").strip(".").replace(".", "/")
                as_module = f"{base}/{alias.name}.py".lstrip("/")
                if (SRC / as_module).is_file():
                    return as_module, None
                return f"{base}.py", alias.name
        return None

    def defined(self, where: str, qualname: str) -> Function | None:
        """The function ``qualname`` (``Class.method`` too) of ``where``."""
        tree = self.tree(where)
        body: list[ast.stmt] = list(tree.body) if tree is not None else []
        found: ast.AST | None = None
        for part in qualname.split("."):
            found = next(
                (
                    n
                    for n in body
                    if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
                    and n.name == part
                ),
                None,
            )
            if found is None:
                return None
            body = list(getattr(found, "body", []))
        return found if isinstance(found, ast.FunctionDef | ast.AsyncFunctionDef) else None

    def resolve(self, where: str, call: ast.Call) -> tuple[str, Function] | None:
        """The function ``call`` makes its note by: one of ``where``'s own, one imported by name,
        or one of a module imported as it (``personas_service.resume_seam_note``)."""
        func = call.func
        if isinstance(func, ast.Name):
            own = self.defined(where, func.id)
            if own is not None:
                return where, own
            source = self.imported(where, func.id)
            if source is not None and source[1] is not None:
                found = self.defined(source[0], source[1])
                return (source[0], found) if found is not None else None
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            source = self.imported(where, func.value.id)
            if source is not None and source[1] is None:
                found = self.defined(source[0], func.attr)
                return (source[0], found) if found is not None else None
        return None

    def text(
        self, node: ast.AST, where: str, scope: ast.AST | None, depth: int = 0
    ) -> list[str] | None:
        """What a note's expression can say, as the app and the phone show it, or ``None`` where
        the sweep cannot read it: a literal, an f-string, a ``+``, a ``shell_advice``'s ``app=``
        and ``phone=``; both sides of a conditional; a generator's element; a list's or a tuple's
        elements; ``None``, which says nothing; a module's text constant; a note's own type; what
        a name is bound to; and what a function returns, of this module or another. A note list
        is read where it is added to. The rest are :data:`READ_ELSEWHERE`'s."""
        if depth > DEEPEST:
            return None
        if isinstance(node, ast.Constant) and node.value is None:
            return []
        if isinstance(node, ast.Constant | ast.JoinedStr | ast.BinOp) or _advice(node):
            return _shown(node)
        if isinstance(node, ast.IfExp):
            body, orelse = (self.text(p, where, scope, depth) for p in (node.body, node.orelse))
            return None if body is None or orelse is None else body + orelse
        if isinstance(node, ast.GeneratorExp | ast.ListComp):
            return self.text(node.elt, where, node, depth)
        if isinstance(node, ast.List | ast.Tuple):
            own = self.lists.get(id(scope), set())
            said = [
                self.text(e.value if isinstance(e, ast.Starred) else e, where, scope, depth)
                for e in node.elts
                if not (isinstance(e, ast.Starred) and _wholly_spliced(e.value, own))
            ]
            return None if None in said else [text for each in said for text in each or ()]
        if isinstance(node, ast.Name):
            return self._named(node.id, where, scope, depth)
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Name)
            and node.value.id in self.lists.get(id(scope), set())
        ):
            return []  # an item of a note list (``notes[-1]``): read where it is added
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
            at = node.slice.value
            if isinstance(node.value, ast.Call) and isinstance(at, int):
                return self._made(node.value, where, depth, at)
            return None
        if isinstance(node, ast.Call):
            if _callee(node) in NOTE_TYPES and len(node.args) == 1:
                return self.text(node.args[0], where, scope, depth)
            return self._made(node, where, depth, None)
        return None

    def _named(self, name: str, where: str, scope: ast.AST | None, depth: int) -> list[str] | None:
        constant = getattr(self.module(where), name, None)
        if isinstance(constant, str):
            return [constant]
        if scope is None:
            return None
        if name in self.lists.get(id(scope), set()):
            return []  # a note list: read where it is added to
        bound = _bindings(scope, name)
        if bound is None:
            return None
        said: list[str] = []
        for value, at in bound:
            texts = self.text(_element(value, at), where, scope, depth + 1)
            if texts is None:
                return None
            said += texts
        return said

    def _made(self, call: ast.AST, where: str, depth: int, at: int | None) -> list[str] | None:
        found = self.resolve(where, call) if isinstance(call, ast.Call) else None
        if found is None:
            return None
        return self.returned(*found, at, depth + 1)

    def returned(
        self, where: str, function: Function, at: int | None = None, depth: int = 0
    ) -> list[str] | None:
        """What ``function`` of ``where`` returns, read as a note: element ``at`` where it
        returns a tuple; ``None`` where any of it cannot be read. Its note list is read where
        it is added to."""
        own = self.lists.get(id(function), set())
        said: list[str] = []
        for node in _own(function):
            if not isinstance(node, ast.Return) or node.value is None:
                continue
            value: ast.AST = node.value
            if at is not None and isinstance(value, ast.Tuple):
                value = value.elts[at]
            elif at is not None and not (isinstance(value, ast.Constant) and value.value is None):
                return None
            if _wholly_spliced(value, own):
                continue
            texts = self.text(value, where, function, depth)
            if texts is None:
                return None
            said += texts
        return said

    def named_in(self, texts: list[str], where: str, line: int) -> list[str]:
        """Each of ``texts`` that names a setting, a flag or a command (:data:`NAMED`)."""
        return [
            f"{where}:{line}: {hit.group(0)!r} in {said[:90]!r}"
            for said in texts
            if said not in NOT_A_RECEIPT_S
            for pattern in NAMED
            if (hit := pattern.search(said)) is not None
        ]

    def read(self) -> tuple[list[str], set[str]]:
        """The notes that name a setting, a flag or a command as the app or the phone shows them,
        and the ones the sweep cannot read (``<where>::<function>::<expression>``), with every
        note list handed outside the sources."""
        found: list[str] = []
        unread = set(self.leaks)
        for function in self.functions:
            where = self.where[id(function)]
            for name, added in self.adds(function):
                texts = self.text(added, where, function)
                if texts is None:
                    unread.add(f"{where}::{function.name}::{name}")
                else:
                    found += self.named_in(texts, where, getattr(added, "lineno", 0))
        return found, unread


def _the_sources() -> _Sweep:
    return _Sweep({rel: (SRC / rel).read_text(encoding="utf-8") for rel in NOTE_SOURCES})


class Made(NamedTuple):
    """Where a note the sweep cannot read where it is added is made (reviewer #5774, finding 2;
    manager #5876): ``by``, each function its words pass through, outermost first, with how the
    sweep reads it (:data:`HOW`), and ``why``."""

    by: tuple[tuple[str, str], ...]
    why: str


HOW = {
    "gathers": "adds the note to a note list of its own, which the sweep reads",
    "returns": "returns the note as text, which the sweep reads",
    "via": "hands on what the next one makes",
    "#79": "is in a module #79's sweep reads (test_service_words_the_app_shows.SWEPT)",
    "printed": "is called by nothing in NOTE_SOURCES: what it says is printed, never a receipt's",
    "bare": "returns its type made of one value and no notes: it says none",
}

_FLEET, _ACCOUNTS, _LAUNCH = (
    "services/fleet.py",
    "services/claude_accounts.py",
    "services/agent_launch.py",
)
_CODEX, _CLAUDE = "core/agent_adapters/codex.py", "core/agent_adapters/claude_code.py"
_KIMI = "core/agent_adapters/kimi.py"
_SPAWNED = ((f"{_FLEET}::spawn", "gathers"),)
_RESPAWNED = ((f"{_FLEET}::_respawn", "via"), *_SPAWNED)
_HEADROOM = ((f"{_ACCOUNTS}::headroom_decision", "gathers"),)
_HANDED_OVER = (
    (f"{_FLEET}::_handover_target", "via"),
    (f"{_ACCOUNTS}::choose_for_handover", "via"),
    *_HEADROOM,
)
_PRINTED = ((f"{_LAUNCH}::compose", "printed"),)

READ_ELSEWHERE: dict[str, Made] = {
    f"{_LAUNCH}::compose::layer.notes": Made(
        _PRINTED,
        "the agent's settings layer's notes, which `launch` prints in the agent's own window and "
        "`team spawn` at a shell (cli/launch.py, cli/team.py)",
    ),
    f"{_LAUNCH}::compose::part.notes": Made(_PRINTED, "a launch slot's notes, printed the same"),
    f"{_LAUNCH}::model_for::notes": Made(
        ((f"{_CODEX}::CodexAdapter.resolve_model", "gathers"),),
        "the agent's model resolution's notes (Codex's: its effort)",
    ),
    f"{_ACCOUNTS}::agent_pick::notes": Made(_HEADROOM, "the headroom ladder's notes"),
    f"{_ACCOUNTS}::choose::more": Made(_HEADROOM, "the headroom ladder's notes"),
    f"{_ACCOUNTS}::choose_any::notes": Made(
        ((f"{_ACCOUNTS}::headroom_choice", "via"), *_HEADROOM), "the headroom ladder's notes"
    ),
    f"{_ACCOUNTS}::choose_for_handover::decision.notes": Made(
        _HEADROOM, "the headroom ladder's notes"
    ),
    f"{_FLEET}::_asks_as_its_intent_says::said": Made(
        ((f"{_KIMI}::KimiHomeMode.pin", "returns"),),
        "a slot rlx made, set to ask before its launch (``AgentHomeMode.pin``; #110 round 3): "
        "Kimi Code's, the one agent whose home sets its mode",
    ),
    f"{_FLEET}::_handover_target::notes": Made(
        ((f"{_FLEET}::_handover_target.among", "via"), *_HANDED_OVER[1:]),
        "the hand-over's account notes, the ladder's",
    ),
    f"{_FLEET}::_respawn::receipt.notes": Made(_SPAWNED, "the replacement's spawn receipt"),
    f"{_FLEET}::_typed_prompt::told.late('the agent', then=' at its prompt, unsent')": Made(
        (("services/delivery.py::PaneWrite.late", "returns"),),
        "a typed prompt's late-receipt sentence",
    ),
    f"{_FLEET}::hand_off::list(receipt.failures)": Made(_SPAWNED, "the fork's spawn receipt"),
    f"{_FLEET}::hand_off::list(restarted.notes)": Made(
        ((f"{_FLEET}::restart", "gathers"),), "the take-over's restart receipt"
    ),
    f"{_FLEET}::hand_off::receipt.notes": Made(_SPAWNED, "the fork's spawn receipt"),
    f"{_FLEET}::permission_flags::granted.notes": Made(
        (
            (f"{_CODEX}::CodexAdapter.permission_args", "bare"),
            (f"{_CLAUDE}::ClaudeCodeAdapter.permission_args", "bare"),
        ),
        "each adapter's permission notes: none yet (``types.stepped_down``'s is the fleet's own)",
    ),
    f"{_FLEET}::restart::receipt.failures": Made(_RESPAWNED, "the replacement's spawn receipt"),
    f"{_FLEET}::spawn::model_resolution.notes if model_resolution else []": Made(
        ((f"{_LAUNCH}::launch_model_for", "via"), (f"{_LAUNCH}::model_for", "gathers")),
        "the launch's model resolution's notes",
    ),
    f"{_FLEET}::spawn::model_resolution.notes[-1]": Made(
        ((f"{_LAUNCH}::default_in_home", "gathers"),),
        "the home's answer for the model rlx starts an agent on in place of its own default",
    ),
    f"{_FLEET}::spawn::kept": Made(
        ((f"{_KIMI}::KimiHomeMode.resume_note", "returns"),),
        "the mode a resumed session keeps (``AgentHomeMode.resume_note``, #110 round 4): Kimi's",
    ),
    f"{_FLEET}::spawn::one.notes": Made(
        (("services/one_model.py::at_launch", "gathers"),),
        "what the one model for every agent says of a model an agent named for another (UM1)",
    ),
    f"{_FLEET}::switch::choice.notes": Made(_HANDED_OVER, "the hand-over's account notes"),
    f"{_FLEET}::switch::receipt.failures": Made(_RESPAWNED, "the replacement's spawn receipt"),
    "services/personas.py::_import_with_llm::drafted.notes": Made(
        (("services/persona_import.py::draft", "#79"),),
        "a persona draft's notes, which the Import dialog shows, not a receipt",
    ),
}
"""Every note the sweep cannot read where it is added (an attribute of what a function returned,
a method of an object, a loop's item), with the functions that make it: a new one fails the
sweep until it is listed, and each entry is held to the code (:func:`_made_wrong`)."""


def _named(where: str, sweep: _Sweep, name: str) -> Function | None:
    """``where``'s function ``name``, at any depth (a method, a nested function)."""
    tree = sweep.tree(where)
    return next((f for f in _functions(tree) if f.name == name), None) if tree else None


def _heads(node: ast.AST, scope: ast.AST, depth: int = 0) -> set[str]:
    """The functions ``node``'s value comes from in ``scope``: what it calls, and what the names
    it reads are bound to."""
    if depth > DEEPEST:
        return set()
    if isinstance(node, ast.Call):
        found = {_callee(node) or ""}
        if isinstance(node.func, ast.Attribute):
            found |= _heads(node.func.value, scope, depth)
        if _callee(node) in READS_ONLY and node.args:
            found |= _heads(node.args[0], scope, depth)
        return found
    if isinstance(node, ast.Attribute | ast.Subscript | ast.Starred):
        return _heads(node.value, scope, depth)
    if isinstance(node, ast.IfExp):
        return _heads(node.body, scope, depth) | _heads(node.orelse, scope, depth)
    if isinstance(node, ast.List | ast.Tuple):
        return set().union(*(_heads(element, scope, depth) for element in node.elts))
    if isinstance(node, ast.Name):
        bound = _bindings(scope, node.id) or []
        return set().union(*(_heads(value, scope, depth + 1) for value, _ in bound))
    return set()


def _made_wrong(sweep: _Sweep, key: str, made: Made) -> list[str]:
    """How ``made`` fails to say where ``key``'s note is made: a builder that does not exist,
    one the note does not come from (neither the note's expression nor the builder before it
    calls it), or one whose words the sweep does not read as ``made`` says it does."""
    where, adding, expression = key.split("::", 2)
    scope = _named(where, sweep, adding)
    if scope is None:
        return [f"{key}: no function {adding} in {where}"]
    reached = _heads(ast.parse(expression, mode="eval").body, scope)
    wrong: list[str] = []
    before: list[Function] = []
    for builder, how in made.by:
        module, qualname = builder.split("::")
        function = sweep.defined(module, qualname)
        if function is None or how not in HOW:
            wrong.append(f"{key}: {builder} ({how}) is no function of {module}")
            continue
        made_by = {_callee(n) for f in before for n in ast.walk(f) if isinstance(n, ast.Call)}
        if function.name not in reached | made_by and function is not scope:
            wrong.append(f"{key}: the note does not come from {builder}")
        if how == "gathers" and (module not in sweep.swept or not list(sweep.adds(function))):
            wrong.append(f"{key}: {builder} gathers no note the sweep reads")
        if how == "returns":
            said = sweep.returned(module, function)
            if said is None:
                wrong.append(f"{key}: what {builder} returns cannot be read")
            else:
                wrong += sweep.named_in(said, module, function.lineno)
        if how == "bare" and any(
            not isinstance(n.value, ast.Call)
            or len(n.value.args) != 1
            or any(kw.arg == "notes" for kw in n.value.keywords)
            for n in _own(function)
            if isinstance(n, ast.Return) and n.value is not None
        ):
            wrong.append(f"{key}: {builder} returns more than its one value")
        if how == "#79" and module not in SWEPT:
            wrong.append(f"{key}: {builder} is in no module #79's sweep reads")
        if how == "printed":
            callers = [
                where
                for where in sweep.swept
                for n in ast.walk(sweep.tree(where) or _NOTHING)
                if isinstance(n, ast.Call) and _callee(n) == function.name
            ]
            if callers:
                wrong.append(f"{key}: {builder} is called in {sorted(set(callers))}")
        before.append(function)
    if made.by and made.by[-1][1] == "via":
        wrong.append(f"{key}: the last of its builders hands on nothing")
    return wrong


def test_no_note_a_spawn_or_restart_toasts_names_a_setting_a_flag_or_a_command() -> None:
    """Manager #5655: every note the app toasts at a spawn, a restart or a switch, read as the app
    and the phone show it (a ``shell_advice``'s ``app=`` and ``phone=``), names no setting as the
    config file writes it. Found three: the legacy extra_args note, the manager's
    ``board_context`` and the accounts' ``prefer = reset-soonest``.

    Reviewer #5774: nor a flag or a line to type. A Codex Restart's seam note told the app
    "restart it with --fresh": ``personas.resume_seam_note``, which the sweep did not read. It
    reads now what a note is bound to and the function of any module it is made by, and every
    list a receipt splices in (``typing``, ``moved``, ``done``, ``installed``), wherever a
    helper adds to it."""
    found, unread = _the_sources().read()
    assert found == [], "\n".join(found)
    assert sorted(unread) == sorted(READ_ELSEWHERE), "list a new one, with what makes it"


def test_every_note_read_elsewhere_names_the_functions_that_make_it() -> None:
    """Reviewer #5774, finding 2: the table's reasons were not checked, and four named the wrong
    source (the seam's, auto mode's warning, the hooks' skipped accounts, the overruled picks';
    the sweep reads all four where they are made now). Each entry names the functions that make
    its note (manager #5876), and each is held to the code: it exists, the note comes from it,
    and the sweep reads its words as the entry says."""
    sweep = _the_sources()
    wrong = [said for key, made in READ_ELSEWHERE.items() for said in _made_wrong(sweep, key, made)]
    assert wrong == [], "\n".join(wrong)
    assert {how for made in READ_ELSEWHERE.values() for _, how in made.by} <= set(HOW)


def test_a_wrong_maker_in_the_table_fails() -> None:
    """The mutants: an entry naming a function its note does not come from, one naming none, one
    whose last maker hands on nothing; and a maker whose words name a flag (the seam note's app
    side as it was at 7f15b7fd)."""
    sweep = _the_sources()
    key = f"{_FLEET}::switch::choice.notes"
    assert f"{key}: the note does not come from {_FLEET}::_respawn" in _made_wrong(
        sweep, key, Made(_RESPAWNED, "")
    )
    assert _made_wrong(sweep, key, Made(((f"{_FLEET}::no_such_maker", "gathers"),), "")) == [
        f"{key}: {_FLEET}::no_such_maker (gathers) is no function of {_FLEET}"
    ]
    assert f"{key}: the last of its builders hands on nothing" in _made_wrong(
        sweep, key, Made(_HANDED_OVER[:1], "")
    )
    seam = Made((("services/personas.py::resume_seam_note", "returns"),), "")
    assert _made_wrong(sweep, f"{_FLEET}::_respawn::seam", seam) == []
    then = _Sweep({**_sources(), "services/personas.py": _seam_as_at_round_4()})
    assert any("'--fresh'" in said for said in _made_wrong(then, f"{_FLEET}::_respawn::seam", seam))


def _sources() -> dict[str, str]:
    return {rel: (SRC / rel).read_text(encoding="utf-8") for rel in NOTE_SOURCES}


def _seam_as_at_round_4() -> str:
    """personas.py with the seam note's app side as it was at 7f15b7fd: the shell's flag."""
    now = _sources()["services/personas.py"]
    app = 'app=". To drop it, stop it and spawn it again (that starts a new conversation)",'
    assert now.count(app) == 1, "the seam note's app side, as this round wrote it"
    return now.replace(app, 'app=" — restart it with --fresh to drop it",')


def test_the_notes_sweep_catches_what_it_is_for() -> None:
    """The mutants: each of the three notes as it was at rc 3d5adfc8 is caught, and its app
    side, as it is now, is not. A note added to a list a receipt splices in, or to one handed
    to a helper under another name, is read where it is added, which the sweep of round 4 never
    did (``notes``/``failures`` alone). And the seam note as personas.py had it at 7f15b7fd
    (reviewer #5774, finding 1) is caught where fleet adds it."""
    before = (
        "def spawn():\n"
        '    notes.append(f"Legacy fleet extra_args apply only to Claude Code; use '
        'fleet.roles.{role}.agent_args.{agent} for native arguments")\n'
        '    notes.append(f"fleet.roles.manager.board_context = {x!r} is ignored: a manager")\n'
        '    notes.append(f"headroom: {s} under the line (prefer = reset-soonest)")\n'
        '    notes.append(prog.shell_advice("fleet.roles.x = 1", app="the role\'s preset"))\n'
        '    notes.append(f"admitted: {p} runs {n} of the {f} agents a project always gets '
        '(busy_floor)")\n'
        '    notes.append(f"the {f} agents a project always gets"'
        ' + prog.shell_advice(" (busy_floor)"))\n'
        "    notes.append(a_variable)\n"
    )
    found, unread = _Sweep({"x": before}).read()
    assert [line.split(":")[1] for line in found] == ["2", "3", "4", "6"], found
    assert unread == {"x::spawn::a_variable"}, "a variable: listed, or fails"
    assert {"busy_floor", "switch_at", "extra_args", "agent_args"} <= SETTING_NAMES

    spliced = (
        "def spawn(notes):\n"
        "    typing = []\n"
        '    typing.append("no turn has started yet: restart it with --fresh")\n'
        "    _type(typing)\n"
        "    return SpawnReceipt(notes=[*notes, *typing])\n"
        "def _type(lines):\n"
        '    lines.append("typed it; fleet.roles.coder.prompt_ack_seconds says how long")\n'
    )
    found, unread = _Sweep({"x": spliced}).read()
    assert len(found) == 2, found
    assert found[0].startswith("x:3: '--fresh' in "), "added to the list a receipt splices in"
    assert found[1].startswith("x:7: 'fleet.roles' in "), "added by a helper, as its lines"
    assert unread == set()

    found, _ = _Sweep({**_sources(), "services/personas.py": _seam_as_at_round_4()}).read()
    assert len(found) == 1 and "'--fresh' in 'no persona: {} resumes the thread" in found[0], found
    assert found[0].startswith(f"{_FLEET}:"), "caught where fleet adds it to a restart's notes"


# --- round 3 (manager #5704 on tester #5701) -----------------------------------------------------


def test_the_busy_note_a_spawn_toasts_names_no_setting_in_the_app(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    machine: Machine,  # noqa: F811
) -> None:
    """On a busy machine a spawn below the floor is admitted, and its note named the setting,
    '(busy_floor)', which the app toasts. The CLI's note is byte for byte."""
    machine.busy()
    shell = fleet_service.spawn(project, "coder", worktree=False).notes
    prog.enter_app()
    try:
        app = fleet_service.spawn(project, "coder", worktree=False, label="coder-9").notes
    finally:
        prog.leave_app()
    said = [note for note in shell if "agents a project always gets" in note]
    assert len(said) == 1 and said[0].endswith(" agents a project always gets (busy_floor)"), shell
    told = [note for note in app if "agents a project always gets" in note]
    assert len(told) == 1 and told[0].endswith(" of the 3 agents a project always gets"), app
    assert not [note for note in app if CONFIG_KEY.search(note)], app


@pytest.mark.parametrize("mode", ["read-only", "danger-full-access"])
@pytest.mark.parametrize("where", ["app", "phone"])
def test_a_restart_replaying_codex_s_own_mode_beside_a_role_sandbox_says_where_in_rlx(
    tmux: FakeTmux,  # noqa: F811
    codex_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    mode: str,
    where: str,
) -> None:
    """Tester #5701: an agent spawned with Codex's own mode (``fleet spawn --permission-mode
    read-only``), whose role has a sandbox since, is refused on a Restart, which replays the
    mode (``LaunchSpec.permission_mode``). The app and the phone called 'read-only' a Claude
    Code mode; they say what happened and where to choose now. The CLI's is byte for byte."""
    config = load_config()
    config.fleet.roles["coder"] = FleetRoleSettings(worktree=False)
    save_config(config)
    agent = fleet_service.spawn(project, "coder", agent="codex", permission_mode=mode).agent
    config.fleet.roles["coder"] = FleetRoleSettings(worktree=False, sandbox="workspace-write")
    save_config(config)
    spawned = len(tmux.spawned)

    with pytest.raises(FleetError) as at_a_shell:
        fleet_service.restart(project, agent.label)
    if where == "app":
        prog.enter_app()
    try:
        phone = prog.for_the_phone() if where == "phone" else contextlib.nullcontext()
        with phone, pytest.raises(FleetError) as refused:
            fleet_service.restart(project, agent.label)
    finally:
        prog.leave_app()

    assert "Use --sandbox for Codex, without --permission-mode" in str(at_a_shell.value)
    said = str(refused.value)
    on_the_machine = " on the machine" if where == "phone" else ""
    roles = ROLES_ON_THE_MACHINE if where == "phone" else ROLES_IN_SETTINGS
    advice = RESTART_ADVICE.format(mode=mode, roles=roles, machine=on_the_machine)
    assert said.endswith(advice), said
    assert "Claude Code" not in said
    _app_says_no_codex_word(said, "<none typed>")
    assert len(tmux.spawned) == spawned, "refused before anything was stopped or started"


RESTART_ADVICE = (
    "this agent was started with a permission of its own ({mode}), and its role now has a "
    "sandbox (workspace-write), which Codex cannot take together: to restart it as it was, set "
    "the role's sandbox back to Role default in {roles}, which changes it for every agent of the "
    "role; to run it on the role's sandbox, stop it and spawn it again{machine} (that starts a "
    "new conversation)"
)
"""What the app and the phone say of a Restart that replays Codex's own mode beside the role's
sandbox: both ways out it names work (reviewer #5748, finding 1), what each costs (Role default
is the whole role's; a new spawn is a new conversation), and on the phone, which has no Spawn,
where (``machine``: " on the machine"; manager #5876, nit 4). ``roles``: the app's
:data:`ROLES_IN_SETTINGS`; the phone, which has no Settings page, says them on the machine
(PL7)."""


@pytest.mark.parametrize("mode", ["read-only", "danger-full-access"])
def test_following_the_restart_refusal_s_advice_unblocks_it_either_way(
    tmux: FakeTmux,  # noqa: F811
    codex_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    mode: str,
) -> None:
    """Reviewer #5748: the refusal said to choose the role's sandbox, and any sandbox was still
    refused beside the replayed mode. Each way out it names now works, in the app: the role's
    sandbox back to Role default (App settings saves it as none) restarts the agent as it was;
    a stop and a new spawn runs it on the role's sandbox."""
    config = load_config()
    config.fleet.roles["coder"] = FleetRoleSettings(worktree=False)
    save_config(config)
    agent = fleet_service.spawn(project, "coder", agent="codex", permission_mode=mode).agent
    on_a_sandbox = FleetRoleSettings(worktree=False, sandbox="workspace-write")
    config.fleet.roles["coder"] = on_a_sandbox
    save_config(config)
    prog.enter_app()
    try:
        with pytest.raises(FleetError) as refused:
            fleet_service.restart(project, agent.label)
        advice = RESTART_ADVICE.format(mode=mode, roles=ROLES_IN_SETTINGS, machine="")
        assert str(refused.value).endswith(advice)

        config.fleet.roles["coder"] = FleetRoleSettings(worktree=False, sandbox=None)
        save_config(config)  # Role default
        restarted = fleet_service.restart(project, agent.label)
        assert restarted.started.label == agent.label, "restarted as it was"

        config.fleet.roles["coder"] = on_a_sandbox
        save_config(config)
        fleet_service.stop(project, agent.label)
        again = fleet_service.spawn(project, "coder", agent="codex", label=agent.label).agent
        # Spawned on the role's sandbox, it has no mode of its own: its Restart replays none.
        again_restarted = fleet_service.restart(project, again.label)
    finally:
        prog.leave_app()
    assert again.label == agent.label and again_restarted.started.label == agent.label


def test_every_claude_code_flag_in_a_preset_says_where_the_presets_are(
    tmux: FakeTmux,  # noqa: F811
    codex_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    """Reviewer #5748, finding 2: 25 of the 32 refusals named the preset and not where it is."""
    for flag in sorted(codex.FOREIGN_FLAGS):
        _codex_preset([flag])
        prog.enter_app()
        try:
            with pytest.raises(FleetError) as refused:
                fleet_service.spawn(project, "coder", agent="codex")
        finally:
            prog.leave_app()
        assert str(refused.value).startswith(
            f"the coder preset's args (in {PRESETS_IN_SETTINGS}): {flag} is a Claude Code flag"
        ), refused.value
    assert tmux.spawned == []


def test_an_install_the_sandbox_may_write_is_refused_in_rlx_s_words_in_the_app(
    beyond_tmp: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Manager #5704 (4): ``store_broker._remedy``, which a fleet launch's refusal says
    (``fleet._refuse_an_install_the_sandbox_writes``), named two install commands, a flag, a
    setting's key and an ``agents connect`` in the app. Each of its four remedies says rlx's
    installer there; the CLI's, and the sandboxed agent's, are byte for byte. The phone's are
    the app's, but for Welcome's agent step, which it says as rlx's agent setup on the
    machine."""
    monkeypatch.delenv("TMPDIR", raising=False)
    writes = ["codex", "--sandbox", "workspace-write"]
    checkout = beyond_tmp / "Code" / "Proj"
    (checkout / ".aisquare").mkdir(parents=True)
    added = beyond_tmp / "Shared" / "Tools"
    added.mkdir(parents=True)
    cases = {
        "an added folder": (added / "venv", [*writes, "--add-dir", str(added)], checkout),
        "the project": (checkout / ".venv", writes, checkout),
        "a launch from above": (checkout / ".venv", writes, beyond_tmp / "Code"),
        "a temporary folder": (Path("/tmp/asq-tools-x"), writes, checkout),
    }
    for name, (install, argv, cwd) in cases.items():
        _installed_at(monkeypatch, install)
        shell = _launch_refusal(argv, cwd)
        prog.enter_app()
        try:
            app = _launch_refusal(argv, cwd)
        finally:
            prog.leave_app()
        with prog.for_the_phone():
            phone = _launch_refusal(argv, cwd)
        # The phone has no Welcome: where in rlx, on the machine (tester #8211, MINOR 1).
        welcome = ("Connect, on Welcome's agent step", "rlx's agent setup on the machine")
        assert phone == app.replace(*welcome), (name, phone)
        assert "Welcome" not in phone, (name, phone)
        assert "(`uv tool install aisquare-cli`, or `pipx install aisquare-cli`)" in shell, name
        assert "rlx's installer" in app, (name, app)
        if "connect the agent's hooks" in app:  # where in rlx (reviewer #5748, nit 4)
            assert "(Connect, on Welcome's agent step)" in app, (name, app)
        for said in ("`", "install aisquare-cli", "--add-dir", "writable_roots", "agents connect"):
            assert said not in app, (name, said, app)
        assert PHONE_GUARD.search(app) is None, (name, app)
        assert app.split(". ", 1)[0] == shell.split(". ", 1)[0], "what happened, said alike"


def _launch_refusal(argv: list[str], cwd: Path) -> str:
    with pytest.raises(store_broker.LaunchRefused) as refused:
        store_broker.refuse_inside(argv, cwd, CODEX)
    return str(refused.value)


# --- round 5 (manager #5876 on reviewer #5774) ---------------------------------------------------

SEAM = "Codex resumes the thread with the system prompt it began with"
"""The seam note's middle (``personas.resume_seam_note``; tests/test_a_codex_restart_says_its_
thread_keeps_its_first_persona.py)."""

SEAM_DROPPED = {
    "shell": f"no persona: {SEAM}, so its system seam keeps skeptic — restart it with --fresh to "
    "drop it",
    "app": f"no persona: {SEAM}, so its system seam keeps skeptic. To drop it, stop it and spawn "
    "it again (that starts a new conversation)",
    "phone": f"no persona: {SEAM}, so its system seam keeps skeptic. To drop it, restart it with "
    "Fresh ticked (that starts a new conversation)",
}
"""What a resumed Codex thread begun as skeptic, its persona dropped since, says of its seam: at a
shell the flag, byte for byte; in asq, whose Restart has no fresh, a stop and a new spawn; on the
phone, whose Restart has Fresh, that (reviewer #5774, finding 1; manager #5876)."""


def _seam_said(notes: list[str]) -> list[str]:
    return [note for note in notes if SEAM in note]


def test_the_seam_note_says_each_one_s_own_way_to_a_new_conversation() -> None:
    """The builder, three ways: the CLI's is byte for byte; asq's and the phone's name no flag."""
    shell = personas_service.resume_seam_note("codex", None, "skeptic")
    prog.enter_app()
    try:
        app = personas_service.resume_seam_note("codex", None, "skeptic")
    finally:
        prog.leave_app()
    with prog.for_the_phone():
        phone = personas_service.resume_seam_note("codex", None, "skeptic")
    assert {"shell": shell, "app": app, "phone": phone} == SEAM_DROPPED
    for said in (app, phone):
        _app_says_no_codex_word(str(said), "<none typed>")
    assert personas_service.resume_seam_note("claude", None, "skeptic") is None


def test_a_codex_restart_s_seam_note_in_the_app_and_on_the_phone_and_following_it(
    codex_agent: tuple[Codex, TeamTask],  # noqa: F811
) -> None:
    """Reviewer #5774, finding 1, by real restarts: a thread begun as skeptic and resumed with no
    persona says its seam keeps skeptic at every resume. The CLI's says ``--fresh``; a Restart in
    asq says to stop it and spawn it again, and the phone's to tick Fresh. Following the phone's
    advice starts a new conversation, whose next resume says nothing of a seam."""
    codex, _ = codex_agent
    _rollout(codex, THREAD_ONE)
    codex.start(THREAD_ONE)
    fleet_service.attach_persona(codex.project, codex.agent.label, "skeptic")
    began = fleet_service.restart(codex.project, codex.agent.label, fresh=True)
    codex.agent = began.started
    codex.become()
    _rollout(codex, THREAD_TWO)
    codex.start(THREAD_TWO)

    dropped = fleet_service.restart(codex.project, codex.agent.label, persona="")
    said = {"shell": _seam_said(dropped.notes)}
    last = dropped
    for where in ("app", "phone"):
        codex.agent = last.started
        codex.become()
        codex.start(THREAD_TWO, source="resume")
        if where == "app":
            prog.enter_app()
        try:
            with prog.for_the_phone() if where == "phone" else contextlib.nullcontext():
                last = fleet_service.restart(codex.project, codex.agent.label)
        finally:
            prog.leave_app()
        assert last.resumed is True
        said[where] = _seam_said(last.notes)
    assert said == {where: [note] for where, note in SEAM_DROPPED.items()}

    codex.agent = last.started
    codex.become()
    codex.start(THREAD_TWO, source="resume")
    with prog.for_the_phone():
        fresh = fleet_service.restart(codex.project, codex.agent.label, fresh=True)
    assert fresh.resumed is False and _seam_said(fresh.notes) == []
    codex.agent = fresh.started
    codex.become()
    _rollout(codex, THREAD_ONE)
    codex.start(THREAD_ONE)
    after = fleet_service.restart(codex.project, codex.agent.label)
    assert after.resumed is True and _seam_said(after.notes) == [], "a new conversation: no seam"


def test_a_role_s_blank_sandbox_is_role_default_at_a_restart_as_app_settings_shows_it(
    tmux: FakeTmux,  # noqa: F811
    codex_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    """Reviewer #5774, nit 3: a role's ``sandbox = ""`` set by hand shows as Role default in App
    settings, which saves it as none, and a Restart replaying the agent's own mode was refused
    beside it, with advice to set Role default. "" is unset at a spawn and a restart too, and so
    is an approval of "" (App settings' Native default), which a spawn refused outright."""
    from aisquare.cli.ui.views.app_settings import launch_line

    config = load_config()
    config.fleet.roles["coder"] = FleetRoleSettings(worktree=False)
    save_config(config)
    agent = fleet_service.spawn(project, "coder", agent="codex", permission_mode="read-only").agent
    blank = FleetRoleSettings(worktree=False, sandbox="", approval_policy="")
    config.fleet.roles["coder"] = blank
    save_config(config)

    restarted = fleet_service.restart(project, agent.label)
    assert restarted.started.label == agent.label, "restarted as it was, at a shell"
    unset = FleetRoleSettings(worktree=False)
    assert launch_line("coder", "codex", blank).plain == launch_line("coder", "codex", unset).plain
    for mode in (None, "read-only"):
        flags = [
            fleet_service.permission_flags(CODEX, "coder", "coder-1", each, permission_mode=mode)
            for each in (blank, unset)
        ]
        assert flags[0] == flags[1], f"{mode}: Role default's flags"


def test_kimis_two_notes_are_read_where_they_are_made() -> None:
    """Manager on #110's round-4 reopen, blocker 2: the slot's pin note and a resume's kept mode
    are made by Kimi Code's ``AgentHomeMode`` and read there, in rlx's words. The mutants: the
    pin note naming its key as the file spells it, the resume line naming a flag."""
    sweep, now = _the_sources(), _sources()[_KIMI]
    pin = (
        f"{_FLEET}::_asks_as_its_intent_says::said",
        READ_ELSEWHERE[f"{_FLEET}::_asks_as_its_intent_says::said"],
    )
    kept = (f"{_FLEET}::spawn::kept", READ_ELSEWHERE[f"{_FLEET}::spawn::kept"])
    assert _made_wrong(sweep, *pin) == [] and _made_wrong(sweep, *kept) == []

    asks = '"to Always Ask, which this launch\'s intent asks for"'
    keeps = 'f"{LABEL} cannot be started asking on a resume, so the session keeps its own"'
    assert now.count(asks) == 1 and now.count(keeps) == 1, "the two notes, as this round words them"
    keyed = _Sweep(
        {**_sources(), _KIMI: now.replace(asks, '"to default_permission_mode = manual"')}
    )
    flagged = _Sweep({**_sources(), _KIMI: now.replace(keeps, 'f"only --yolo sets {LABEL}\'s"')})
    assert any("'default_permission_mode" in said for said in _made_wrong(keyed, *pin))
    assert any("'--yolo'" in said for said in _made_wrong(flagged, *kept))
