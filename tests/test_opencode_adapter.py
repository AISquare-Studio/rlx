"""The opencode adapter's own answers: what it asks for, what it reads and what it refuses."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from aisquare.cli.ui import spawn
from aisquare.core import agents, experimental
from aisquare.core import claude_accounts as core
from aisquare.core.agent_adapters import (
    kimi_routing,
    model_owner,
    opencode_launch,
    opencode_permissions,
)
from aisquare.core.agent_adapters.opencode import OpencodeAdapter
from aisquare.core.agent_adapters.types import BadEffortError, PermissionIntent
from aisquare.core.config import FleetRoleSettings
from aisquare.models import ProjectInfo
from aisquare.services import agent_launch, model_memory
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import fleet as fleet_service
from tests.test_codex_account_switch import codex_on_path  # noqa: F401 - fixture, by name
from tests.test_fleet_service import (  # noqa: F401 - fixtures, by name
    FakeTmux,
    claude_on_path,
    project,
    repo,
    tmux,
)
from tests.test_the_spawn_dialogs_account_is_the_one_its_spawn_runs_on import _home

ADAPTER = OpencodeAdapter()


def test_a_prompt_queued_in_a_running_turn_is_told_apart() -> None:
    """Both come under the turn that runs: its number says which, the text which prompt."""
    first, second = (
        ADAPTER.decode_event(
            {"hook_event_name": "prompt", "session_id": "ses_1", "turn_id": 7, "prompt": text}
        )
        for text in ("one", "two")
    )
    assert first is not None and second is not None
    assert (first.turn_id, first.prompt) == ("7", "one")
    assert (second.turn_id, second.prompt) == ("7", "two")


@pytest.mark.parametrize("handed", ["tell", "spawn", None])
def test_a_prompt_says_how_it_came_past_the_keyboard(handed: str | None) -> None:
    payload = {"hook_event_name": "prompt", "session_id": "ses_1", "prompt": "x", "handed": handed}
    event = OpencodeAdapter().decode_event(payload)
    assert event is not None and event.handed == handed


def test_an_event_of_no_kind_rlx_knows_is_none() -> None:
    assert ADAPTER.decode_event({"hook_event_name": "PreToolUse", "session_id": "ses_1"}) is None
    assert ADAPTER.decode_event({}) is None


@pytest.mark.parametrize(
    ("error", "read"),
    [
        ("provider.quota", "rate_limit"),
        ("provider.rate-limit", "rate_limit"),
        ("provider.go-limit", "rate_limit"),
        ("provider.budget-limit", "rate_limit"),
        ("provider.model-budget-limit", "rate_limit"),
        ("provider.auth", "provider.auth"),
        ("provider.no-route", "model_unavailable"),
        ("provider.invalid-request", "provider.invalid-request"),
        (None, None),
    ],
)
def test_only_opencodes_own_limit_errors_are_a_limit(error: str | None, read: str | None) -> None:
    """Its message is never read: a failed login that speaks of a limit is no limit."""
    event = ADAPTER.decode_event(
        {
            "hook_event_name": "turn_failed",
            "session_id": "ses_1",
            "error": error,
            "message": "usage limit reached",
        }
    )
    assert event is not None
    assert event.error == read


@pytest.mark.parametrize(
    ("wait", "hours"), [(10_800_000, 3), (None, None), (0, None), ("9", None), (10**15, None)]
)
def test_a_limit_ends_when_its_provider_says(wait: object, hours: int | None) -> None:
    event = ADAPTER.decode_event(
        {
            "hook_event_name": "turn_failed",
            "session_id": "ses_1",
            "error": "provider.rate-limit",
            "lifts_in_ms": wait,
        }
    )
    assert event is not None and (event.lifts_at is None) is (hours is None)
    if event.lifts_at is not None and hours is not None:
        off = event.lifts_at - datetime.now(tz=UTC) - timedelta(hours=hours)
        assert abs(off) < timedelta(minutes=1)


def test_a_question_is_named_and_so_is_a_permission() -> None:
    def said(**payload: object) -> str | None:
        event = ADAPTER.decode_event({"hook_event_name": "attention", "session_id": "s", **payload})
        assert event is not None
        return event.message

    assert said(asks="question") == "opencode asks a question"
    assert said(asks="permission", action="edit", resources=["a.py", "b.py"]) == (
        "opencode asks for approval: edit: a.py, b.py"
    )


def test_a_reply_says_whether_the_turn_goes_on() -> None:
    assert json.loads(ADAPTER.encode_reply("prompt", "the board")) == {"context": "the board"}
    assert json.loads(ADAPTER.encode_reply("stop", "one more thing")) == {"again": "one more thing"}
    assert ADAPTER.encode_reply("stop", None) == ""


def test_nobody_is_asked_unless_the_spawn_says_so() -> None:
    assert str(ADAPTER.default_intent("coder")) == "workspace:never"
    assert str(ADAPTER.default_intent("reviewer")) == "read_only:never"
    given = ADAPTER.permission_args(PermissionIntent("workspace", "ask"), "coder")
    assert given.args == ()
    assert given.env == {opencode_permissions.INTENT_ENV: "workspace:ask"}


def test_an_intent_that_needs_a_reviewer_asks_the_person_and_is_no_choice_of_its_own() -> None:
    given = ADAPTER.permission_args(PermissionIntent("workspace", "auto"), "coder")
    assert given.env == {opencode_permissions.INTENT_ENV: "workspace:ask"}
    assert given.notes == (
        "opencode has no reviewer of its own: workspace:auto runs as workspace:ask",
    )
    offered = spawn.intent_options("opencode", "coder", FleetRoleSettings())
    assert offered[0][0] == "role default (workspace:never — Project only, Never Ask)"
    assert [intent for _, intent in offered[1:]] == [
        f"{write}:{approvals}"
        for write in ("read_only", "workspace", "full")
        for approvals in ("ask", "never")
    ]


def test_a_server_of_ours_in_the_accounts_settings_is_named_for_an_uninstall(
    tmp_path: Path,
) -> None:
    """``opencode mcp add`` writes the older shape and comments may stand in it."""
    ours = '{ // mine\n "mcp": {"memory": {"type": "local", "command": ["rlx", "serve"]}}}'
    (tmp_path / "opencode.jsonc").write_text(ours, encoding="utf-8")
    [found] = ADAPTER.lasting_installs(tmp_path)
    assert (found.name, found.fetches) == ("memory", False)
    assert found.remove == f"take memory out of mcp in {found.file}"


def test_an_effort_is_any_variant_but_never_part_of_the_name() -> None:
    assert ADAPTER.model_args("acme/one", "deep") == ["--model", "acme/one", "--effort", "deep"]
    for wrong in ("", "high#low"):
        with pytest.raises(BadEffortError):
            ADAPTER.validate(None, wrong)


@pytest.mark.parametrize(
    ("model", "without", "beside"),
    [
        ("openai/gpt-5.4", "codex", "codex"),
        ("anthropic/claude-opus-5-5", "claude-code", "claude-code"),
        ("kimi-code/k3.1-pro", None, None),
        ("gpt-5.4", "codex", "codex"),
        ("acme/one", None, "opencode"),
    ],
)
def test_no_other_agent_loses_a_model_to_it(
    model: str, without: str | None, beside: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """opencode writes every model as ``provider/model``, another agent's own among them. Kimi's
    has two owners, on or off: ``kimi_routing`` places it."""
    monkeypatch.setenv(experimental.OPENCODE.env, "0")
    assert model_owner(model) == without
    monkeypatch.setenv(experimental.OPENCODE.env, "1")
    assert model_owner(model) == beside


@pytest.mark.parametrize(
    ("model", "runs"), [("openai/gpt-5.4", "codex"), ("anthropic/claude-opus-5-5", "claude-code")]
)
def test_turned_on_it_runs_another_agents_model_only_where_it_is_named(
    model: str,
    runs: str,
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    codex_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(experimental.OPENCODE.env, "1")

    row = fleet_service.spawn(project, "coder", model=model).agent
    assert row.agent == runs
    command = tmux.spawned[-1]["command"]
    assert isinstance(command, list) and model in command

    asked = fleet_service.role_agent(project, "coder", agent="opencode", model=model)
    assert asked.adapter.id == "opencode"


@pytest.mark.parametrize("default", ["kimi", "codex", "claude-code", "opencode", None])
def test_a_default_agent_a_person_set_comes_before_its_claim(
    default: str | None,
    claude_on_path: Path,  # noqa: F811
    codex_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Then a name no other agent claims goes where it goes with opencode off."""
    monkeypatch.setenv(experimental.KIMI.env, "1")
    monkeypatch.setenv(experimental.OPENCODE.env, "1")
    if default is not None:
        agent_launch.use(default)

    def runs() -> str:
        return fleet_service.role_agent(project, "coder", model="acme/one").adapter.id

    assert runs() == (default or "opencode")

    _home()  # accounts, a Claude Code one first: their order comes before any default agent
    if default in ("opencode", None):
        assert runs() == "opencode"
    else:
        assert runs() == "claude-code"
        monkeypatch.setenv(experimental.OPENCODE.env, "0")
        assert runs() == "claude-code"


def test_an_account_of_it_runs_a_plan_of_kimis(monkeypatch: pytest.MonkeyPatch) -> None:
    name = "kimi-code-plan-global/k3.1-pro"
    assert kimi_routing.kimi_model(name), "by its provider's name"
    monkeypatch.setenv(experimental.OPENCODE.env, "1")
    slot = core.create_account("opencode")
    chosen = accounts_service.choose(str(slot.slot), role="coder", agent="opencode", model=name)
    assert chosen.account is not None and chosen.account.slot == slot.slot
    assert kimi_routing.home_runs("opencode", name) and not kimi_routing.home_runs("codex", name)
    codex = core.create_account("codex")
    assert not kimi_routing.runs_on(codex, name)


def test_each_agent_remembers_the_model_it_ran_beside_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(experimental.OPENCODE.env, "1")
    for agent, model, kept in (
        ("opencode", "openai/gpt-5.4", True),
        ("codex", "openai/gpt-5.4", True),
        ("claude-code", "openai/gpt-5.4", False),
        ("kimi", "acme/one", True),
        ("claude-code", "acme/one", True),
    ):
        model_memory.remember(model="", agent=agent)
        model_memory.remember(model=model, agent=agent)
        picked = model_memory.remembered(agent=agent).model
        assert picked == (model if kept else None), (agent, model)


def test_on_windows_nothing_of_it_starts_outside_wsl2(monkeypatch: pytest.MonkeyPatch) -> None:
    """Where a spawn, a restart, a launch and a sign-in ask (``core.agents.too_old``)."""
    monkeypatch.setattr(agents, "_outside_wsl", lambda: True)
    why = agents.too_old("opencode", "opencode")
    assert why is not None and "runs inside WSL2" in why
    assert agents.too_old("opencode", "a-wrapper-of-it") == why
    assert agents.too_old("codex", "codex") is None
    monkeypatch.setattr(shutil, "which", lambda name: f"/bin/{name}")
    with pytest.raises(accounts_service.AgentTooOld, match="runs inside WSL2"):
        accounts_service.startable("opencode")


def test_the_persons_own_opencode_is_never_started_on(tmp_path: Path) -> None:
    env: dict[str, str] = {}
    with pytest.raises(ValueError, match="your own opencode"):
        ADAPTER.launch_line(["opencode"], env, home=Path.home() / ".config" / "opencode")
    assert env == {}
    line = ADAPTER.launch_line(["opencode"], env, home=tmp_path / "account").argv
    assert line[:2] == ["opencode", "--standalone"]
    assert opencode_launch.CONTENT_VAR in env
