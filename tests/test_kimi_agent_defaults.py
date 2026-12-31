"""What a native Kimi Code agent starts with where nothing says.

Three defaults: K3.1 Pro, thinking high, Never Ask. Before, a Kimi agent started
on Kimi Code's own default model (a signed-in home's ``default_model``: K2.8 Preview, thinking
max) in Ask When Needed (``--yolo``), and a reviewer in its Plan mode (``--plan``), which ends
every plan at a person's approval ("Ready to build with this plan?"): a reviewer nobody
watched stopped there.

- **Model.** ``--model kimi-code/k3.1-pro``, the lowest rung: under the spawn's own arguments,
  its pick, the role's ``agent_args``, ``[agents.models.kimi]`` and the user's last pick. Only
  in a home whose ``config.toml`` lists it: Kimi Code 2.10.0 refuses to run on one it does not
  (measured: ``Model "kimi-code/k3.1-pro" is not configured in config.toml.``).
- **Thinking.** Kimi Code 2.10.0 takes no effort at a launch (no flag; its
  ``KIMI_MODEL_THINKING_EFFORT`` is its env-defined model's alone). K3.1 Pro's own
  ``default_effort`` is ``high``, so the model is the effort, in a home that pins none.
- **Permission.** Never Ask (``--auto``): ``full:never``, a reviewer's ``read_only:never``.
  ``read_only`` is no Plan mode any more: the agent's environment says it
  (``kimi_asks.READ_ONLY_ENV``) and rlx's ``PreToolUse`` hook refuses its ``Write`` and
  ``Edit`` tools there, in every mode. Its deny rules hold in Never Ask as before (#972): a
  force push, a remote delete, a merge and a repository delete are refused.
"""

from __future__ import annotations

import json
import tomllib
from importlib import import_module
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import agents, experimental
from aisquare.core import claude_accounts as core
from aisquare.core.agent_adapters import get_adapter, kimi_asks, kimi_config
from aisquare.core.agent_adapters.types import PermissionIntent
from aisquare.core.config import (
    AgentModelSettings,
    FleetRoleSettings,
    load_config,
    save_config,
)
from aisquare.core.store import store_session
from aisquare.models import ClaudeAccount, ProjectInfo
from aisquare.services import agent_launch, delivery, model_memory
from aisquare.services import fleet as fleet_service
from tests.test_fleet_service import (  # noqa: F401 - fixtures, by name
    FakeTmux,
    _board_session,
    _command,
    _flag,
    _window_env,
    claude_on_path,
    clock,
    project,
    repo,
    tmux,
)
from tests.test_kimi_asks import _home, _payload, _refused
from tests.test_kimi_cli_accounts import _sign_in, kimi_on_path  # noqa: F401 - fixture

KIMI = get_adapter("kimi")
#: Kimi Code's screens as 2.9.0 draws them (``tests/fixtures/agent_screens/kimi.json``).
KIMI_SCREENS = {
    shown["what"]: shown
    for shown in json.loads(
        (Path(__file__).parent / "fixtures" / "agent_screens" / "kimi.json").read_text("utf-8")
    )["not_dialogs"]
}
K31 = "kimi-code/k3.1-pro"
K28 = "kimi-code/kimi-for-coding"
READ_ONLY = "AISQUARE_KIMI_READ_ONLY"
"""``kimi_asks.READ_ONLY_ENV``, spelled out: the name the installed hook reads is the name a
launch sets, in this release and the next."""


def _lists(home: Path, *aliases: str) -> None:
    """``home``'s ``config.toml`` listing ``aliases`` as a ``kimi login`` lists its account's."""
    tables = "".join(
        f'\n[models."{alias}"]\nprovider = "managed:kimi-code"\n'
        f'model = "{alias.partition("/")[2]}"\nmax_context_size = 262144\n'
        for alias in aliases
    )
    path = home / "config.toml"
    path.write_text(path.read_text(encoding="utf-8") + tables, encoding="utf-8")


def _account(*aliases: str) -> ClaudeAccount:
    """A signed-in Kimi Code CLI account (fake tokens) whose home lists ``aliases``."""
    account = core.create_account("kimi")
    _sign_in(account.config_dir)
    _lists(account.config_dir, *aliases)
    return account


def _spawned(
    project: ProjectInfo,  # noqa: F811
    tmux: FakeTmux,  # noqa: F811
    role: str = "coder",
    account: ClaudeAccount | None = None,
    **chosen: Any,
) -> tuple[list[str], dict[str, str], list[str]]:
    """A Kimi agent spawned as ``role``: its window's command, its environment, the notes."""
    on = account or _account(K31, K28)
    receipt = fleet_service.spawn(
        project, role, agent="kimi", worktree=False, account=str(on.slot), **chosen
    )
    assert receipt.agent.agent == "kimi"
    return _command(tmux), _window_env(tmux), receipt.notes


def _to_kimi(command: list[str]) -> list[str]:
    """The agent's own arguments in a window's command (``… launch <role> … -- <these>``)."""
    return command[command.index("--") + 1 :]


def _models(command: list[str]) -> list[str]:
    args = _to_kimi(command)
    return [args[at + 1] for at, word in enumerate(args) if word in ("--model", "-m")]


def _modes(command: list[str]) -> list[str]:
    return [word for word in _to_kimi(command) if word in ("--auto", "--yolo", "-y", "--plan")]


# --- the three defaults ----------------------------------------------------------------------


def test_a_kimi_agent_starts_on_k31_pro_in_never_ask_where_nothing_says(
    tmux: FakeTmux,  # noqa: F811 - pytest resolves fixtures by NAME
    kimi_on_path: Path,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    command, env, _ = _spawned(project, tmux)

    assert _models(command) == [K31]
    assert _modes(command) == ["--auto"]
    assert READ_ONLY not in env  # a coder writes
    assert fleet_service.spawn_choice("coder", agent="kimi") == (
        model_memory.Pick(K31, None),
        model_memory.Pick("default", None),
    )


def test_a_kimi_reviewer_runs_unattended_in_never_ask_read_only_and_never_in_plan_mode(
    tmux: FakeTmux,  # noqa: F811
    kimi_on_path: Path,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    """Its Plan mode stops at "Ready to build with this plan?" in every permission
    mode; Never Ask with its file-writing tools refused stops for nobody."""
    command, env, _ = _spawned(project, tmux, role="reviewer")

    assert _modes(command) == ["--auto"], "never --plan: its plan approval waits for a person"
    assert env[READ_ONLY] == "1"
    assert _models(command) == [K31]


def test_thinking_high_is_k31_pros_own_default_as_kimi_code_takes_no_effort_at_a_launch() -> None:
    """Read on 2.10.0: ``resolveThinkingEffortForModel`` is the home's ``[thinking] effort``,
    else the model's ``default_effort`` (``high`` for K3.1 Pro, ``max`` for K2.8 Preview)."""
    from aisquare.core.agent_adapters.types import BadEffortError

    assert KIMI.effort_levels == ()
    assert KIMI.model_args(K31, None) == ["--model", K31]
    with pytest.raises(BadEffortError, match="takes no effort"):
        KIMI.model_args(K31, "high")


# --- each is a default only ------------------------------------------------------------------


def test_the_spawns_own_model_and_permission_win_over_the_defaults(
    tmux: FakeTmux,  # noqa: F811
    kimi_on_path: Path,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    """The Spawn dialog's Model and Permission fields, ``fleet spawn --model`` and
    ``--permission-mode``."""
    command, env, _ = _spawned(project, tmux, model=K28, permission_mode="workspace:auto")

    assert _models(command) == [K28]
    assert _modes(command) == ["--yolo"]
    assert READ_ONLY not in env


def test_the_spawns_own_arguments_win_over_the_defaults(
    tmux: FakeTmux,  # noqa: F811
    kimi_on_path: Path,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    command, _, _ = _spawned(project, tmux, agent_args=["--model", K28, "--yolo"])

    assert _models(command) == [K28], "never two --model: Kimi Code takes the option once"
    assert _modes(command) == ["--yolo"]


def test_the_roles_own_kimi_arguments_and_permission_win_over_the_defaults(
    tmux: FakeTmux,  # noqa: F811
    kimi_on_path: Path,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    """``fleet.roles.<role>.agent_args.kimi`` and ``fleet.roles.<role>.permission``."""
    config = load_config()
    config.fleet.roles["coder"] = FleetRoleSettings(agent_args={"kimi": ["--model", K28]})
    config.fleet.roles["tester"] = FleetRoleSettings(permission="workspace:ask")
    save_config(config)
    account = _account(K31, K28)

    command, _, _ = _spawned(project, tmux, account=account)
    asks, env, _ = _spawned(project, tmux, role="tester", account=account)

    assert _models(command) == [K28] and _modes(command) == ["--auto"]
    assert _modes(asks) == [] and _models(asks) == [K31]  # Always Ask is no flag
    assert READ_ONLY not in env


def test_a_configured_model_and_the_users_last_pick_win_over_the_default(
    tmux: FakeTmux,  # noqa: F811
    kimi_on_path: Path,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    """``[agents.models.kimi]`` over the last pick, the last pick over the default: the order
    every agent that keeps its own models has, K3.1 Pro under all of it. The pick here is an
    alias of the user's own; a ``kimi-code/…`` one is kept as well."""
    account = _account(K31, K28, "kimi-code/k3.1-pro-highspeed")
    model_memory.remember(model="kimi-code/k3.1-pro-highspeed", agent="kimi")
    assert model_memory.remembered(agent="kimi").model == "kimi-code/k3.1-pro-highspeed"
    model_memory.remember(model="house-k28", agent="kimi")
    assert model_memory.remembered(agent="kimi").model == "house-k28"

    kept, _, _ = _spawned(project, tmux, account=account)
    assert _models(kept) == ["house-k28"]
    assert fleet_service.spawn_choice("coder", agent="kimi")[1].model == "remembered"

    config = load_config()
    config.agents.models["kimi"] = AgentModelSettings(model="kimi-code/k3.1-pro-highspeed")
    save_config(config)

    pinned, _, _ = _spawned(project, tmux, account=account)
    assert _models(pinned) == ["kimi-code/k3.1-pro-highspeed"]
    assert fleet_service.spawn_choice("coder", agent="kimi")[1].model == "configured"


def test_a_home_that_does_not_list_k31_pro_starts_on_its_own_default_and_the_receipt_says_so(
    tmux: FakeTmux,  # noqa: F811
    kimi_on_path: Path,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    """Kimi Code lists the models of the account a home is signed in to, and refuses to run a
    prompt on one it does not list: rlx's default is never the reason an agent cannot start."""
    account = _account(K28)

    command, _, notes = _spawned(project, tmux, account=account)

    assert _models(command) == []
    assert _modes(command) == ["--auto"]
    said = [note for note in notes if K31 in note]
    assert said == [
        f"Kimi Code in {account.config_dir} lists no model {K31}: it starts on its own default"
    ]
    assert KIMI.default_model() == K31
    assert KIMI.default_model(account.config_dir) is None
    assert KIMI.default_model(_account(K31).config_dir) == K31


def _replayed(
    project: ProjectInfo,  # noqa: F811
    tmux: FakeTmux,  # noqa: F811
    label: str,
    onto: ClaudeAccount | None,
) -> tuple[list[str], list[str]]:
    """``label`` restarted where it is, or moved ``onto`` another account as a hand-over on a
    quota moves it: its new window's command, and what the receipt says."""
    receipt = (
        fleet_service.restart(project, label)
        if onto is None
        else fleet_service.switch(project, label, to=str(onto.slot))
    )
    assert receipt.started.agent == "kimi"
    return _command(tmux), receipt.notes


def test_a_hand_over_to_a_home_without_k31_pro_starts_there_on_that_homes_own_default(
    tmux: FakeTmux,  # noqa: F811
    kimi_on_path: Path,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    """A hand-over on a quota moves an agent to another account, and so to another home. The
    model rlx starts it on is asked of that home again: Kimi Code would not start a session on
    one it does not list ("is not configured in config.toml"), and the agent would sit at an
    empty prompt. Moved back to a home that lists it, it is on K3.1 Pro again: rlx's default
    was never recorded as the agent's own choice."""
    listed, bare, again = _account(K31, K28), _account(K28), _account(K31)
    spawned = fleet_service.spawn(
        project, "coder", agent="kimi", worktree=False, account=str(listed.slot)
    )
    assert _models(_command(tmux)) == [K31]
    label = spawned.agent.label

    command, notes = _replayed(project, tmux, label, bare)

    assert _models(command) == [], command
    assert _modes(command) == ["--auto"]
    assert [note for note in notes if K31 in note] == [
        f"Kimi Code in {bare.config_dir} lists no model {K31}: it starts on its own default"
    ]

    command, notes = _replayed(project, tmux, label, again)

    assert _models(command) == [K31], command
    assert [note for note in notes if "lists no model" in note] == []


@pytest.mark.parametrize("lists_it", [True, False])
def test_a_restart_asks_the_agents_home_for_k31_pro_as_its_spawn_did(
    tmux: FakeTmux,  # noqa: F811
    kimi_on_path: Path,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    lists_it: bool,
) -> None:
    account = _account(K31, K28) if lists_it else _account(K28)
    spawned = fleet_service.spawn(
        project, "coder", agent="kimi", worktree=False, account=str(account.slot)
    )
    first = _models(_command(tmux))

    command, notes = _replayed(project, tmux, spawned.agent.label, None)

    assert first == _models(command) == ([K31] if lists_it else []), command
    assert bool([note for note in notes if "lists no model" in note]) is not lists_it, notes


def test_a_model_someone_chose_is_replayed_to_any_home_as_it_was(
    tmux: FakeTmux,  # noqa: F811
    kimi_on_path: Path,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    """Only rlx's own default is asked of the home. A model the Spawn dialog picked is the
    person's choice, and a hand-over replays it as recorded, as before."""
    listed, other = _account(K31, K28), _account(K31, K28)
    spawned = fleet_service.spawn(
        project, "coder", agent="kimi", worktree=False, account=str(listed.slot), model=K28
    )
    assert _models(_command(tmux)) == [K28]

    command, notes = _replayed(project, tmux, spawned.agent.label, other)

    assert _models(command) == [K28], command
    assert [note for note in notes if "lists no model" in note] == []


def test_settings_shows_a_kimi_reviewers_read_only_mark_before_its_flag(
    fake_home: Path,
) -> None:
    """Settings ▸ a role's launch line is what ``fleet spawn <role>`` passes for permission.
    A read-only Kimi Code agent is marked in its environment, which no flag of Kimi Code's
    says, so the line shows the mark as a shell writes it, before the flags: without it a
    reviewer's line read ``--auto``, a coder's."""
    from aisquare.cli.ui.views.app_settings import launch_line

    reviewer = launch_line("reviewer", "kimi", FleetRoleSettings()).plain
    coder = launch_line("coder", "kimi", FleetRoleSettings()).plain
    asked = launch_line("reviewer", "kimi", FleetRoleSettings(permission="read_only:auto")).plain

    assert reviewer == f"  reviewer → Kimi Code {READ_ONLY}=1 --auto"
    assert coder == "  coder → Kimi Code --auto"
    # The role's own permission, said for every agent: Kimi Code's part keeps the mark.
    assert f"Kimi Code {READ_ONLY}=1 --yolo" in asked, asked
    assert "--plan" not in reviewer + coder + asked


# --- the permission's mapping ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "intent"),
    [("coder", "full:never"), ("manager", "full:never"), ("reviewer", "read_only:never")],
)
def test_its_own_intent_for_a_role_is_never_ask_and_a_reviewers_is_read_only(
    role: str, intent: str
) -> None:
    assert str(KIMI.default_intent(role)) == intent
    assert KIMI.fleet_args(role, f"{role}-1", None) == ["--auto"]


@pytest.mark.parametrize(
    ("intent", "flags", "named"),
    [
        ("read_only:ask", [], "Read-only, Always Ask"),
        ("read_only:auto", ["--yolo"], "Read-only, Ask When Needed (--yolo)"),
        ("read_only:never", ["--auto"], "Read-only, Never Ask (--auto)"),
    ],
)
def test_read_only_is_every_mode_with_its_file_writing_tools_refused_and_no_plan_mode(
    intent: str, flags: list[str], named: str
) -> None:
    assert kimi_asks.READ_ONLY_ENV == READ_ONLY
    granted = KIMI.permission_args(PermissionIntent.parse(intent), "reviewer")

    assert list(granted.args) == flags
    assert dict(granted.env) == {READ_ONLY: "1"}
    assert granted.named == named


def test_a_mode_flag_of_the_launchs_own_does_not_make_a_read_only_agent_write() -> None:
    """The launch's own flag names its mode, as before; read-only is no mode, and stays."""
    intent = PermissionIntent.parse("read_only:never")

    granted = KIMI.permission_args(intent, "reviewer", ["--yolo"])

    assert list(granted.args) == [] and dict(granted.env) == {READ_ONLY: "1"}
    assert dict(KIMI.permission_args(PermissionIntent.parse("full:never"), "coder").env) == {}


# --- the hook --------------------------------------------------------------------------------


def _write(tool: str) -> dict[str, Any]:
    payload = _payload("", tool)
    payload["tool_input"] = {"file_path": "/repo/src/app.py", "content": "x = 1\n"}
    return payload


@pytest.mark.parametrize("tool", ["Write", "Edit"])
@pytest.mark.parametrize("mode", ["auto", "yolo", "manual"])
def test_a_read_only_agents_file_writing_tools_are_refused_in_every_mode(
    tmp_path: Path, tool: str, mode: str
) -> None:
    home = _home(tmp_path, mode)

    said = _refused(kimi_asks.decide(_write(tool), home, environ={READ_ONLY: "1"}))

    assert said.startswith(f"Not run. rlx started this agent read-only, so its {tool} tool")
    # Any other agent's are let through, in the same home: the environment is the launch's.
    assert kimi_asks.decide(_write(tool), home, environ={}) is None
    assert kimi_asks.decide(_write(tool), home, environ={READ_ONLY: "0"}) is None


@pytest.mark.parametrize(
    "command",
    [
        "aisquare task show tsk_1",
        "rlx note 'two findings' --as 6d506dc9",
        "gh pr view 123 --json headRefOid",
        "gh pr review 123 --comment --body 'see the board'",
        "git fetch origin && git diff origin/main...HEAD --stat",
        "python -m pytest -q tests/test_kimi_asks.py",
    ],
)
def test_a_read_only_reviewer_in_never_ask_runs_its_rlx_and_gh_commands_unasked(
    tmp_path: Path, command: str
) -> None:
    """What a reviewer does all day: nothing of it is asked about or refused, so nothing waits
    for a person (in Never Ask, Kimi Code approves the rest itself)."""
    home = _home(tmp_path, "auto")

    assert kimi_asks.decide(_payload(command), home, environ={READ_ONLY: "1"}) is None


@pytest.mark.parametrize(
    ("command", "what"),
    [
        ("git push --force origin main", kimi_asks.FORCE),
        ("git push origin --delete release/0.10.4", kimi_asks.DELETE),
        ("gh pr merge 123 --squash", kimi_asks.MERGE),
        ("gh repo delete AISquare-Studio/rlx --yes", kimi_asks.REPO_DELETE),
    ],
)
@pytest.mark.parametrize("read_only", [False, True], ids=["coder", "reviewer"])
def test_never_ask_the_default_still_refuses_what_a_person_cannot_take_back(
    tmp_path: Path, command: str, what: str, read_only: bool
) -> None:
    """The deny rules (#972) under the new default: the mode a Kimi agent now starts in is the one
    where nobody answers an ask, so each of these is refused, never run."""
    role = "reviewer" if read_only else "coder"
    assert KIMI.fleet_args(role, f"{role}-1", None) == ["--auto"]
    home = _home(tmp_path, "auto")  # what `--auto` journals: permission.set_mode "auto"
    environ = {READ_ONLY: "1"} if read_only else {}

    said = _refused(kimi_asks.decide(_payload(command), home, environ=environ))

    assert said.startswith(f"Not run. rlx asks a person before {what}")
    assert "Never Ask (--auto)" in said and "nobody answers" in said


def test_the_hook_as_kimi_code_runs_it_reads_read_only_from_its_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kimi Code hands a hook its own environment (2.10.0, read on its source: a hook with no
    ``env`` of its own is spawned with none given, so it inherits)."""
    import io
    import sys

    home = _home(tmp_path, "auto")
    monkeypatch.setenv(READ_ONLY, "1")
    monkeypatch.setattr(
        sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(_write("Edit")).encode()))
    )

    assert kimi_asks.main(["--config-dir", str(home)]) == 0

    reply = json.loads(capsys.readouterr().out)
    assert reply["hookSpecificOutput"]["permissionDecision"] == "deny"


# --- the hook in a home an older rlx connected -----------------------------------------------


def _connected_before(home: Path) -> str:
    """``home`` connected by a release whose hook matched ``Bash`` alone."""
    assert agents.install_hooks("kimi", home)
    path = home / "config.toml"
    text = path.read_text(encoding="utf-8")
    assert text.count(f'matcher = "{kimi_asks.MATCHER}"') == 1, text
    old = text.replace(f'matcher = "{kimi_asks.MATCHER}"', 'matcher = "^Bash$"')
    path.write_text(old, encoding="utf-8")
    return old


def _layer(home: Path, env: dict[str, str]) -> list[str]:
    part = KIMI.settings_layer({}, home / "unused", home=home, env=env, cwd=home)
    assert part is not None
    return list(part.notes)


def test_a_launch_brings_an_older_hook_up_to_matching_write_and_edit_and_keeps_the_rest(
    tmp_path: Path,
) -> None:
    """A home connected before this matched ``Bash`` alone: its Write and Edit calls never
    reached the hook, so a read-only agent there would have written. The launch gives rlx's
    own table today's matcher, and no other line of the file changes."""
    home = tmp_path / "k"
    home.mkdir()
    (home / "config.toml").write_text('# mine\ntheme = "dark"\n', encoding="utf-8")
    old = _connected_before(home)

    notes = _layer(home, {READ_ONLY: "1"})

    text = (home / "config.toml").read_text(encoding="utf-8")
    assert text == old.replace('matcher = "^Bash$"', f'matcher = "{kimi_asks.MATCHER}"')
    assert kimi_config.asks_matchers(text) == [kimi_asks.MATCHER]
    assert notes == [
        f"Kimi Code's hook in {home / 'config.toml'} now matches its Write and Edit tools too"
    ]
    assert _layer(home, {READ_ONLY: "1"}) == []  # once
    assert agents.connected("kimi", home)
    assert tomllib.loads(text)["theme"] == "dark" and text.startswith("# mine\n")


def test_a_read_only_agent_is_not_started_in_a_home_whose_hook_would_not_see_its_writes(
    tmp_path: Path,
) -> None:
    """Nothing else keeps a read-only Kimi Code agent from writing: with no hook of rlx's in
    its home, the launch is refused, and any other agent's goes on as before."""
    home = tmp_path / "k"
    home.mkdir()
    (home / "config.toml").write_text('theme = "dark"\n', encoding="utf-8")

    with pytest.raises(ValueError, match="is not started read-only") as refused:
        _layer(home, {READ_ONLY: "1"})

    assert f"agents connect kimi --config-dir {home}" in str(refused.value)
    assert _layer(home, {}) == []
    assert (home / "config.toml").read_text(encoding="utf-8") == 'theme = "dark"\n'


# --- a launch typed by hand ------------------------------------------------------------------


def _by_hand(monkeypatch: pytest.MonkeyPatch, home: Path, *aliases: str) -> tuple[list[str], str]:
    """``rlx launch coder --agent kimi`` typed in a shell whose Kimi Code home lists
    ``aliases``: the arguments Kimi Code is started with, and what the launch said."""
    home.mkdir()
    (home / "config.toml").write_text('default_model = "house"\n', encoding="utf-8")
    _lists(home, *aliases)
    monkeypatch.setenv(KIMI.home_env, str(home))
    execute = Mock()
    monkeypatch.setattr(import_module("aisquare.cli.launch"), "_exec", execute)
    monkeypatch.setattr(agent_launch, "executable", lambda selected: "/fixture/kimi")
    result = CliRunner().invoke(app, ["launch", "coder", "--agent", "kimi"])
    assert result.exit_code == 0, result.output
    _, argv, _env = execute.call_args.args
    return list(argv), " ".join(result.output.split())


def test_a_launch_by_hand_starts_on_k31_pro_where_its_home_lists_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    argv, said = _by_hand(monkeypatch, tmp_path / "k", K31, K28)

    assert argv[argv.index("--model") + 1] == K31, argv
    assert "lists no model" not in said


def test_a_launch_by_hand_in_a_home_without_k31_pro_starts_on_its_own_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kimi Code 2.10.0 ends a launch on a model its home does not list ("Model … is not
    configured in config.toml."), so the default is left out there, and the launch says so."""
    argv, said = _by_hand(monkeypatch, tmp_path / "k", K28)

    assert "--model" not in argv and "-m" not in argv, argv
    assert f"lists no model {K31}: it starts on its own default" in said, said


def test_a_model_someone_chose_is_never_left_out_for_its_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only rlx's own default is asked of the home: a model a person named is theirs, and
    Kimi Code's refusal of one it does not list is the answer they need."""
    config = load_config()
    config.agents.models["kimi"] = AgentModelSettings(model="house-k28")
    save_config(config)

    argv, said = _by_hand(monkeypatch, tmp_path / "k", K28)

    assert argv[argv.index("--model") + 1] == "house-k28", argv
    assert "lists no model" not in said


# --- the experimental switch: the defaults with it on, a plain refusal with it off ------------


def test_with_the_switch_on_a_reviewers_window_carries_its_read_only_mark_and_the_switch(
    tmux: FakeTmux,  # noqa: F811
    kimi_on_path: Path,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A spawn adds two things of Kimi Code's to its window's environment, each its own: the
    read-only mark its hook reads, and the switch the window's own ``launch`` reads when it
    was set for this shell alone. Without the first a reviewer writes; without the second
    its window's ``launch`` refuses the agent the spawn had just allowed."""
    monkeypatch.setenv(experimental.KIMI_ENV, "1")

    reviewer, env, _ = _spawned(project, tmux, role="reviewer")

    assert (env[READ_ONLY], env[experimental.KIMI_ENV]) == ("1", "1")
    assert (_modes(reviewer), _models(reviewer)) == (["--auto"], [K31])
    coder, env, _ = _spawned(project, tmux)
    assert READ_ONLY not in env and env[experimental.KIMI_ENV] == "1"
    assert (_modes(coder), _models(coder)) == (["--auto"], [K31])


@pytest.mark.parametrize("role", ["coder", "reviewer"])
def test_with_the_switch_off_a_kimi_spawn_is_refused_with_the_hint_and_no_window_starts(
    tmux: FakeTmux,  # noqa: F811
    kimi_on_path: Path,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    role: str,
) -> None:
    """Off is how it ships. Nothing of the new defaults is reached: no model asked of a home,
    no read-only mark, no window."""
    account = _account(K31, K28)
    monkeypatch.setenv(experimental.KIMI_ENV, "0")

    with pytest.raises(fleet_service.FleetError) as refused:
        fleet_service.spawn(project, role, agent="kimi", worktree=False, account=str(account.slot))

    assert experimental.kimi_off() in str(refused.value)
    assert tmux.spawned == []


def test_with_the_switch_off_settings_and_a_launch_by_hand_say_so_and_start_nothing(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.cli.ui.views.app_settings import launch_line

    monkeypatch.setenv(experimental.KIMI_ENV, "0")
    execute = Mock()
    monkeypatch.setattr(import_module("aisquare.cli.launch"), "_exec", execute)

    line = launch_line("reviewer", "kimi", FleetRoleSettings()).plain
    launched = CliRunner().invoke(app, ["launch", "reviewer", "--agent", "kimi"])

    # Settings says what the spawn would: its refusal, with how to turn the agent on. Never
    # the flags of a spawn that will not happen, and never "not an agent this version knows".
    assert line == f"  reviewer → Kimi Code: refused at spawn — {experimental.kimi_off()}", line
    assert launched.exit_code != 0
    assert "experimental.kimi" in "".join(launched.output.split())
    execute.assert_not_called()


@pytest.mark.parametrize("tool", ["Write", "Edit"])
def test_with_the_switch_off_a_reviewer_still_running_is_still_refused_its_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    """Turning the switch off stops nothing that runs. Its hook goes on answering for it, and
    a read-only agent's file-writing tools stay refused."""
    home = _home(tmp_path, "auto")
    monkeypatch.setenv(experimental.KIMI_ENV, "0")

    said = _refused(kimi_asks.decide(_write(tool), home, environ={READ_ONLY: "1"}))

    assert said.startswith(f"Not run. rlx started this agent read-only, so its {tool} tool")


# --- a tell ------------------------------------------------------------------------------------


@pytest.mark.parametrize("line", ["/exit", "/clear the board", "!touch x", "\ufeff/auto"])
def test_a_tell_that_opens_with_a_kimi_code_command_is_refused_and_types_nothing(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    kimi_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    line: str,
) -> None:
    """``fleet tell`` into a waiting Kimi Code agent: a line Kimi Code would take as its own
    command (``delivery.TypedCommand``) is refused as a tell is (``FleetError``, "not told to
    …"), and nothing reaches its pane. Unpinned before (a mutant that survived the test of
    #993, NIT-2): without the catch the refusal left ``tell`` as a ``TypedCommand``, which its
    callers do not read."""
    on = _account(K31, K28)
    spawned = fleet_service.spawn(
        project, "coder", agent="kimi", worktree=False, account=str(on.slot)
    ).agent
    # Kimi Code names its session at its first hook; the board's row as that hook leaves it.
    agent = spawned.model_copy(update={"session_id": "ses_kimi_told"})
    with store_session() as store:
        store.upsert_fleet_agent(agent)
    _board_session(agent, "waiting")
    tmux.set_command(agent.pane_id, "kimi")
    tmux.typed.clear()
    told = rf"^not told to {agent.label}: Kimi Code takes a line that opens with [/!]"
    with pytest.raises(fleet_service.FleetError, match=told):
        fleet_service.tell(project, agent.label, line)
    assert tmux.typed == []


def test_a_plain_tell_to_a_waiting_kimi_code_agent_is_typed_its_box_never_read_as_claude_codes(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    kimi_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GS1's draft guard and its box checks read Claude Code's box in Claude Code's pane alone
    (``fleet.claude_box_of``): read with Claude Code's reader, Codex's composer was a box under
    a mark no reader knew and every tell to it was refused. A tell to a Kimi Code agent at its
    empty prompt, Kimi Code 2.9.0's own screen in its pane, is typed and sent, its guard asking
    the typing lease alone (``claude_box`` False)."""
    from datetime import UTC, datetime, timedelta

    on = _account(K31, K28)
    spawned = fleet_service.spawn(
        project, "coder", agent="kimi", worktree=False, account=str(on.slot)
    ).agent
    agent = spawned.model_copy(update={"session_id": "ses_kimi_told"})
    with store_session() as store:
        store.upsert_fleet_agent(agent)
    _board_session(agent, "waiting")
    tmux.set_command(agent.pane_id, "kimi")
    tmux.screens[agent.pane_id] = list(KIMI_SCREENS["its empty prompt after a turn"]["rows"])
    tmux.typed.clear()
    real_keys = tmux.send_keys

    def submit(pane_id: str, *keys: str) -> None:  # Kimi Code takes it: its prompt hook ran
        real_keys(pane_id, *keys)
        with store_session() as store:
            store.mark_prompted("ses_kimi_told", datetime.now(tz=UTC) + timedelta(seconds=1))

    monkeypatch.setattr(tmux, "send_keys", submit)
    guarded: list[object] = []
    real_guard = delivery.draft_guard

    def guard(*args: Any, **kwargs: Any) -> str | None:
        guarded.append(kwargs.get("claude_box"))
        return real_guard(*args, **kwargs)

    monkeypatch.setattr(delivery, "draft_guard", guard)

    told = fleet_service.tell(project, agent.label, "carry on with the tests")

    assert told.typed == "yes", told
    assert (agent.pane_id, "paste", "carry on with the tests") in tmux.typed
    assert (agent.pane_id, "key", "Enter") in tmux.typed
    assert guarded == [False], "the typing lease alone, never Claude Code's box reader"


def test_a_line_the_typing_step_itself_refuses_is_a_tell_refused_too(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    kimi_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``tell`` refuses such a line before it reads the pane (``delivery.typed_command``), and
    the one typing step refuses it again (``PlacedPane.deliver_typed``, ``delivery.paste``):
    where the step alone refuses, ``tell`` says so as it says its own refusal, a
    ``FleetError``, and types nothing. The step is made to refuse a plain line here, so this
    holds with the first check passing; the test above holds both."""
    on = _account(K31, K28)
    spawned = fleet_service.spawn(
        project, "coder", agent="kimi", worktree=False, account=str(on.slot)
    ).agent
    agent = spawned.model_copy(update={"session_id": "ses_kimi_told"})
    with store_session() as store:
        store.upsert_fleet_agent(agent)
    _board_session(agent, "waiting")
    tmux.set_command(agent.pane_id, "kimi")
    # Kimi Code's empty prompt as 2.9.0 draws it: what tell reads before it types (TL1).
    tmux.screens[agent.pane_id] = list(KIMI_SCREENS["its empty prompt after a turn"]["rows"])
    tmux.typed.clear()
    refusal = "Kimi Code takes a line that opens with / as its own command"

    def refuses(*args: Any, **kwargs: Any) -> None:
        raise delivery.TypedCommand(refusal)

    monkeypatch.setattr(fleet_service.PlacedPane, "deliver_typed", refuses)
    with pytest.raises(fleet_service.FleetError) as refused:
        fleet_service.tell(project, agent.label, "carry on")
    assert str(refused.value) == f"not told to {agent.label}: {refusal}"
    assert tmux.typed == []
