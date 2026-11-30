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
from aisquare.models import ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import store_broker
from aisquare.services.fleet import FleetError
from tests.test_asq_names_no_command import PHONE_GUARD
from tests.test_codex_account_switch import codex_on_path  # noqa: F401 - fixture, by name
from tests.test_fleet_auto_admission import Machine, machine  # noqa: F401 - fixture, by name
from tests.test_fleet_service import (  # noqa: F401 - fixtures, by name
    FakeTmux,
    claude_on_path,
    project,
    repo,
    tmux,
)
from tests.test_service_words_the_app_shows import FLAG, SHELL_LINE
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
    with prog.for_the_phone():
        assert _codex_refusal_on_the_phone(build) == app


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
    "core/agent_adapters/codex.py",
    "core/agent_adapters/claude_code.py",
    "core/agent_adapters/types.py",
    "core/agent_adapters/native_models.py",
)
"""Where a spawn's, a restart's or a switch's notes are written, which the app toasts one by one
(``SpawnReceipt.notes``, ``RestartReceipt.notes``): the fleet's own, the account ladder's, the
launch's, the hand-off's and each agent's."""

NOTE_LISTS = frozenset({"notes", "failures"})
"""The names a receipt's notes are gathered under before it is made."""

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


def _app_text(node: ast.AST) -> str:
    """What the app shows of an expression that builds a note: a literal, an f-string's
    literal parts, a ``+``'s two sides, and of a ``shell_advice`` its ``app=`` alone."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            part.value if isinstance(part, ast.Constant) and isinstance(part.value, str) else "{}"
            for part in node.values
        )
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _app_text(node.left) + _app_text(node.right)
    if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "shell_advice":
        app = next((kw.value for kw in node.keywords if kw.arg == "app"), None)
        return "" if app is None else _app_text(app)
    return "{}"


NOT_A_RECEIPT_S = {
    "skill_listing withheld: --settings already given": (
        "claude_code.tool_policy's note, which `launch` prints in the agent's own window and "
        "`team spawn` at a shell (cli/launch.py, cli/team.py): no fleet receipt carries it "
        "(tester #5701)"
    ),
}
"""Notes written in :data:`NOTE_SOURCES` that never reach a spawn's or restart's receipt, with
where they go instead."""


def _note_texts(
    node: ast.AST, module: ModuleType | None, helpers: dict[str, ast.FunctionDef]
) -> list[str] | None:
    """What a note's expression can say, as the app shows it, or ``None`` where the sweep
    cannot read it: a literal, an f-string, a ``+``, a ``shell_advice``'s ``app=``; both sides of
    a conditional; a generator's element; a module's text constant; and what a helper of the
    same module returns. The rest are :data:`READ_ELSEWHERE`'s."""
    if isinstance(node, ast.Constant | ast.JoinedStr | ast.BinOp) or (
        isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "shell_advice"
    ):
        return [_app_text(node)]
    if isinstance(node, ast.IfExp):
        body, orelse = (_note_texts(part, module, helpers) for part in (node.body, node.orelse))
        return None if body is None or orelse is None else body + orelse
    if isinstance(node, ast.GeneratorExp | ast.ListComp):
        return _note_texts(node.elt, module, helpers)
    if isinstance(node, ast.Name) and isinstance(getattr(module, node.id, None), str):
        return [str(getattr(module, node.id))]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in helpers:
        returned = [
            inner.value
            for inner in ast.walk(helpers[node.func.id])
            if isinstance(inner, ast.Return) and inner.value is not None
        ]
        said = [_note_texts(value, module, helpers) for value in returned]
        return None if not said or None in said else [t for each in said for t in each or ()]
    return None


def _note_calls(tree: ast.AST) -> Iterator[tuple[str, ast.Call]]:
    """Each call that adds to a receipt's notes (:data:`NOTE_LISTS`), with its function."""
    for function in ast.walk(tree):
        if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        for node in ast.walk(function):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            listed = node.func.value
            name = getattr(listed, "id", None) or getattr(listed, "attr", None)
            if node.func.attr in ("append", "extend", "insert") and name in NOTE_LISTS:
                yield function.name, node


def _notes_read(
    source: str, where: str, module: ModuleType | None = None
) -> tuple[list[str], set[str]]:
    """The notes of ``source`` that name a setting, and the ones it cannot read
    (``<where>::<function>::<expression>``)."""
    tree = ast.parse(source)
    helpers = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
    found: list[str] = []
    unread: set[str] = set()
    for function, call in _note_calls(tree):
        for arg in call.args:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, int):
                continue  # insert's index
            texts = _note_texts(arg, module, helpers)
            if texts is None:
                unread.add(f"{where}::{function}::{ast.unparse(arg)}")
                continue
            for said in texts:
                if said in NOT_A_RECEIPT_S:
                    continue
                if (hit := CONFIG_KEY.search(said)) is not None:
                    found.append(f"{where}:{call.lineno}: {hit.group(0)!r} in {said[:90]!r}")
    return found, unread


def _notes_naming_a_setting(source: str, where: str) -> list[str]:
    return _notes_read(source, where)[0]


READ_ELSEWHERE: dict[str, str] = {
    "services/claude_accounts.py::_retarget_bindings::note": (
        "a binding's retarget note, built from its account's labels above it"
    ),
    'services/claude_accounts.py::_share_parts_into::SharedNote(f"{name} now shares the '
    "{plain}'s {part.name}{kept}\")": "a NamedTuple of an f-string: an account's own words",
    "services/claude_accounts.py::choose_for_handover::decision.notes": (
        "headroom_decision's notes, swept in this module"
    ),
    "services/claude_accounts.py::choose::more": "a rung's notes, made by this module's helpers",
    "services/claude_accounts.py::choose::note": "a rung's note, made by this module's helpers",
    "services/claude_accounts.py::choose::registry_note": (
        "why the registry could not be read: an OS error's text"
    ),
    "services/fleet.py::_respawn::receipt.notes": "the replacement's spawn receipt: these sweeps",
    "services/fleet.py::_respawn::seam": "a seam's note, made by fleet's own helpers above it",
    "services/fleet.py::_typed_prompt::told.late('the agent', then=' at its prompt, unsent')": (
        "delivery's late-receipt sentence, no setting in it"
    ),
    "services/fleet.py::permission_flags::granted.notes": (
        "the adapter's permission notes (permission_args), swept in the adapters"
    ),
    "services/fleet.py::permission_flags::stepped_down(adapter.capabilities, adapter.label, "
    "built_in)[1]": "types.stepped_down: '<agent> has no reviewer of its own: …', swept there",
    "services/fleet.py::restart::left": "the hand-over mark taken back: _unmark_handing_over's",
    "services/fleet.py::restart::more": "a replay's own notes, made by fleet's helpers",
    "services/fleet.py::restart::notes[-1]": "a note already in the list, said again",
    "services/fleet.py::spawn::_admit_or_make_room(config)": (
        "the admission's notes (_admit_by_load, _admit_by_burst), swept in this module"
    ),
    "services/fleet.py::spawn::_overruled_picks(role, selected.adapter, arguments, extra, "
    "models.picked)": "native_models' sentences for picks the agent's args overrule",
    "services/fleet.py::spawn::model_resolution.notes if model_resolution else []": (
        "native_models' resolution notes, swept there"
    ),
    "services/fleet.py::spawn::skipped": "the accounts skipped, by label, with why (choose's)",
    "services/fleet.py::spawn::warning": "a model's warning, native_models' (swept there)",
    "services/fleet.py::switch::choice.notes": "choose's notes: claude_accounts, swept here",
    "services/fleet.py::switch::left": "the hand-over mark taken back: _unmark_handing_over's",
    "services/fleet.py::switch::more": "a replay's own notes, made by fleet's helpers",
    "services/fleet.py::switch::receipt.failures": "the replacement's spawn failures: these sweeps",
}
"""Every note the sweep cannot read where it is added (a variable, another module's helper, an
attribute), with where its words are made: a new one fails the sweep until it is listed here
with its reason (reviewer #5748, finding 3)."""


def test_no_note_a_spawn_or_restart_toasts_in_the_app_names_a_setting_s_key() -> None:
    """Manager #5655: every note the app toasts at a spawn or restart, read as the app shows it
    (a ``shell_advice``'s ``app=``), names no setting as the config file writes it. Found three:
    the legacy extra_args note, the manager's ``board_context`` and the accounts' ``prefer =
    reset-soonest``. Flags and commands are #79's sweep's (test_service_words_the_app_shows)."""
    src = Path(codex.__file__).resolve().parents[2]
    found: list[str] = []
    unread: set[str] = set()
    for rel in NOTE_SOURCES:
        module = importlib.import_module("aisquare." + rel.removesuffix(".py").replace("/", "."))
        hits, left = _notes_read((src / rel).read_text(encoding="utf-8"), rel, module)
        found += hits
        unread |= left
    assert found == []
    assert sorted(unread) == sorted(READ_ELSEWHERE), "list a new one, with where it is made"


def test_the_notes_sweep_catches_what_it_is_for() -> None:
    """The mutant: each of the three notes as it was at rc 3d5adfc8 is caught; its app side,
    as it is now, is not."""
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
    caught = [line.split(":")[1] for line in _notes_naming_a_setting(before, "x")]
    assert caught == ["2", "3", "4", "6"], "the bare busy_floor too; its app side alone, not"
    assert _notes_read(before, "x")[1] == {"x::spawn::a_variable"}, "a variable: listed, or fails"
    assert {"busy_floor", "switch_at", "extra_args", "agent_args"} <= SETTING_NAMES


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
    assert said.endswith(RESTART_ADVICE.format(mode=mode)), said
    assert "Claude Code" not in said
    _app_says_no_codex_word(said, "<none typed>")
    assert len(tmux.spawned) == spawned, "refused before anything was stopped or started"


RESTART_ADVICE = (
    "this agent was started with a permission of its own ({mode}), and its role now has a "
    "sandbox (workspace-write), which Codex cannot take together: to restart it as it was, set "
    "the role's sandbox back to Role default in Settings ▸ App settings ▸ Agent settings ▸ "
    "Advanced ▸ Roles; to run it on the role's sandbox, stop it and spawn it again"
)
"""What the app and the phone say of a Restart that replays Codex's own mode beside the role's
sandbox: both ways out it names work (reviewer #5748, finding 1)."""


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
        assert str(refused.value).endswith(RESTART_ADVICE.format(mode=mode))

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
    installer there; the CLI's, and the sandboxed agent's, are byte for byte."""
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
            assert _launch_refusal(argv, cwd) == app, name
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
