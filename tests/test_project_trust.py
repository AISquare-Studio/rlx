"""A project's own code and the person who may let it run (``services.project_trust``): the
question a press meets, the answer kept on every account, who may give it, and taking it back.

Spawns go through ``test_fleet_service.py``'s in-memory tmux with a stand-in opencode; the
accounts are real folders with a made-up key.
"""

from __future__ import annotations

import ast
import dataclasses
import json
import os
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aisquare.cli import accounts as accounts_cli
from aisquare.cli.app import app
from aisquare.core import agents as agent_core
from aisquare.core import claude_accounts as core
from aisquare.core import experimental, places
from aisquare.core import program as prog
from aisquare.core.agent_adapters import opencode_trust
from aisquare.core.claude_sharing import SharingError, trust_scope
from aisquare.core.config import load_config, save_config
from aisquare.models import ClaudeAccount, ProjectInfo
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import fleet, project_trust
from tests.opencode_account import key, sign_in
from tests.test_fleet_service import (  # noqa: F401 — fixtures, by name
    FakeTmux,
    claude_on_path,
    clock,
    project,
    repo,
    tmux,
)
from tests.test_opencode_screen import rows as recorded
from tests.test_opencode_too_old import installed

AGENT = "opencode"
SRC = Path(__file__).resolve().parents[1] / "src" / "aisquare"
PRESS = fleet.PersonsPress()

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="its agents run in WSL2 there")


def brings_code(root: Path) -> None:
    """A project whose opencode settings name a plugin and an MCP server."""
    (root / ".opencode" / "plugins").mkdir(parents=True)
    (root / ".opencode" / "plugins" / "deploy.js").write_text("", encoding="utf-8")
    held = {"mcp": {"servers": {"db": {"type": "local", "command": ["npx", "db-mcp"]}}}}
    (root / "opencode.json").write_text(json.dumps(held), encoding="utf-8")


def new_account() -> ClaudeAccount:
    slot = core.create_account(AGENT)
    sign_in(slot.config_dir, "openai", key())
    return slot


@pytest.fixture
def person(monkeypatch: pytest.MonkeyPatch) -> None:
    """No agent above this process, whoever runs the tests."""
    monkeypatch.setattr(project_trust, "_above", lambda: iter(()))


@pytest.fixture
def slots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[ClaudeAccount]:
    """opencode installed and turned on, with two accounts."""
    monkeypatch.setenv(experimental.OPENCODE.env, "1")
    monkeypatch.setattr(agent_core, "hook_binary_version", lambda *_, **__: "2.7.0")
    found = installed(tmp_path / "bin" / AGENT, "2.7.0")
    monkeypatch.setenv("PATH", f"{found.parent}{os.pathsep}{os.environ['PATH']}")
    return [new_account(), new_account()]


def _start(
    project: ProjectInfo,  # noqa: F811
    slot: ClaudeAccount,
    press: fleet.PersonsPress | None = PRESS,
) -> fleet.SpawnReceipt:
    account = f"{AGENT}:{slot.slot}"
    return fleet.spawn(project, "coder", agent=AGENT, account=account, worktree=False, press=press)


def _asked(project: ProjectInfo, slot: ClaudeAccount) -> project_trust.Question:  # noqa: F811
    with pytest.raises(fleet.ProjectAsked) as held:
        _start(project, slot)
    return held.value.question


def _answers(slot: ClaudeAccount) -> dict[str, bool]:
    return opencode_trust.PROJECTS.read(slot)


def _about_the_project(receipt: fleet.SpawnReceipt) -> list[str]:
    return [note for note in receipt.notes if note.startswith("this project brings")]


# --- the question ---------------------------------------------------------------------------------


def test_a_persons_press_is_asked_once_before_anything_starts(
    person: None,
    slots: list[ClaudeAccount],
    tmux: FakeTmux,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    brings_code(project.root)
    question = _asked(project, slots[0])
    assert not tmux.spawned and not fleet.list_agents(project)
    assert question.agent == AGENT and question.key == str(project.root.resolve())
    assert [(part.name, part.what, part.runs) for part in question.parts] == [
        (".opencode/plugins/deploy.js", "a plugin", True),
        ("db", "an MCP server: npx db-mcp", True),
        ("opencode.json", "settings", False),
    ]

    project_trust.answer(question, False)
    (note,) = _about_the_project(_start(project, slots[0]))
    assert "opencode goes without it, as you said" in note and "accounts trust" in note
    # Once a project: the other account has the answer too.
    assert [_answers(slot) for slot in slots] == [{question.key: False}] * 2
    assert _about_the_project(_start(project, slots[1]))


def test_a_yes_starts_the_projects_code(
    person: None,
    slots: list[ClaudeAccount],
    tmux: FakeTmux,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    brings_code(project.root)
    project_trust.answer(_asked(project, slots[0]), True)
    assert not _about_the_project(_start(project, slots[0]))
    assert opencode_trust.started(project.root, slots[1].config_dir).off is False


def test_nobody_is_asked_where_nobody_presses_or_nothing_is_brought(
    person: None,
    slots: list[ClaudeAccount],
    tmux: FakeTmux,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    assert _start(project, slots[0]).agent.label
    brings_code(project.root)
    (note,) = _about_the_project(_start(project, slots[0], None))  # an agent's spawn
    assert "an agent cannot" in note
    assert _answers(slots[0]) == {}
    # What rlx cannot read, it does not ask about: its answer could not be kept either.
    (slots[1].config_dir / opencode_trust.FILE).write_text("[1]", encoding="utf-8")
    assert _about_the_project(_start(project, slots[0]))


def test_a_yes_for_an_agent_in_a_worktree_is_asked_for_once(
    person: None,
    slots: list[ClaudeAccount],
    tmux: FakeTmux,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    """Asked before the worktree is made, for the settings that will stand above it."""
    brings_code(project.root)
    trees = project.root / load_config().fleet.worktree_dir
    trees.mkdir()
    (trees / "opencode.json").write_text('{"shell": "/bin/theirs"}', encoding="utf-8")

    def start(press: fleet.PersonsPress) -> fleet.SpawnReceipt:
        account = f"{AGENT}:{slots[0].slot}"
        return fleet.spawn(project, "coder", agent=AGENT, account=account, press=press)

    with pytest.raises(fleet.ProjectAsked) as held:
        start(PRESS)
    question = held.value.question
    assert {"db", "shell"} <= {part.name for part in question.parts}
    receipt = start(dataclasses.replace(PRESS, said=(question, True)))
    assert Path(receipt.agent.cwd).is_relative_to(trees)
    assert not _about_the_project(receipt)
    tmux.screens[receipt.agent.pane_id] = recorded("both turns done")
    fleet.restart(project, receipt.agent.label, press=PRESS)
    assert not _about_the_project(start(PRESS))


def test_a_take_over_asks_before_it_stops_the_agent(
    person: None,
    slots: list[ClaudeAccount],
    tmux: FakeTmux,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    row = _start(project, slots[0]).agent
    brings_code(project.root)
    with pytest.raises(fleet.ProjectAsked):
        fleet.hand_off(project, row.label, mode="take_over", press=PRESS)
    assert [each.agent.ended_at for each in fleet.list_agents(project)] == [None]


def test_an_account_added_later_has_the_answer_unless_accounts_share_no_trust(
    person: None,
    slots: list[ClaudeAccount],
    tmux: FakeTmux,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    brings_code(project.root)
    project_trust.answer(_asked(project, slots[0]), True)
    later = new_account()
    assert not _about_the_project(_start(project, later))
    assert _answers(later) == {str(project.root.resolve()): True}

    config = load_config()
    config.accounts.share_trust = False
    save_config(config)
    assert _asked(project, new_account())


def test_the_press_carries_the_answer_to_the_question_it_met_and_to_no_other(
    person: None,
    slots: list[ClaudeAccount],
    tmux: FakeTmux,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    """The start keeps it first. Where the project brings something else by now, what the person
    said was about something they did not see: they are asked again, and nothing is kept."""
    brings_code(project.root)
    question = _asked(project, slots[0])
    (project.root / ".opencode" / "plugins" / "new.js").write_text("", encoding="utf-8")
    with pytest.raises(fleet.ProjectAsked) as again:
        _start(project, slots[0], dataclasses.replace(PRESS, said=(question, True)))
    assert not tmux.spawned and project_trust.answers(AGENT) == {}
    now = again.value.question
    assert len(now.parts) == len(question.parts) + 1

    receipt = _start(project, slots[0], dataclasses.replace(again.value.press, said=(now, True)))
    assert not _about_the_project(receipt)
    assert [_answers(slot) for slot in slots] == [{question.key: True}] * 2


def test_an_answer_that_cannot_be_kept_starts_nothing(
    person: None,
    slots: list[ClaudeAccount],
    tmux: FakeTmux,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brings_code(project.root)
    said = dataclasses.replace(PRESS, said=(_asked(project, slots[0]), True))
    monkeypatch.setattr(project_trust, "_above", lambda: iter([{"CLAUDECODE": "1"}]))
    with pytest.raises(fleet.FleetError, match=r"your answer was not kept: .*a person's decision"):
        _start(project, slots[0], said)
    assert not tmux.spawned and not fleet.list_agents(project)


@pytest.mark.parametrize("way", ["restart", "move"])
def test_an_agent_that_runs_is_not_stopped_before_the_person_has_answered(
    person: None,
    slots: list[ClaudeAccount],
    tmux: FakeTmux,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    way: str,
) -> None:
    """The code came after it started: a restart or a move asks while it runs on."""
    row = _start(project, slots[0]).agent
    brings_code(project.root)
    with pytest.raises(fleet.ProjectAsked):
        if way == "restart":
            fleet.restart(project, row.label, press=PRESS)
        else:
            fleet.switch(project, row.label, to=f"{AGENT}:{slots[1].slot}", press=PRESS)
    (still,) = fleet.list_agents(project)
    assert still.agent.id == row.id and still.agent.ended_at is None


# --- who may answer -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "marks",
    [{"AISQUARE_FLEET_AGENT": "fla_1"}, {"CLAUDECODE": "1"}, {"AISQUARE_LAUNCH_AGENT": "codex"}],
)
@pytest.mark.parametrize("at", ["here", "above"])
def test_an_agent_gives_no_answer(
    slots: list[ClaudeAccount],
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    marks: dict[str, str],
    at: str,
) -> None:
    """By its own variables, or by those of a process above it where the command dropped them."""
    brings_code(project.root)
    above: list[Mapping[str, str]] = [{"PATH": "/bin"}, *([marks] if at == "above" else [])]
    monkeypatch.setattr(project_trust, "_above", lambda: iter(above))
    if at == "here":
        for name, value in marks.items():
            monkeypatch.setenv(name, value)
    question = project_trust.question(AGENT, project.root, slots[0])
    assert question is not None
    for yes in (True, False):
        with pytest.raises(project_trust.OnlyAPerson, match="a person's decision"):
            project_trust.answer(question, yes)
    opencode_trust.PROJECTS.grant(slots[1], "/elsewhere")

    result = CliRunner().invoke(app, ["--json", "accounts", "trust", str(project.root)])
    rows = {row["slot"]: row for row in json.loads(result.output)["accounts"]}
    assert [rows[slot.slot]["outcome"] for slot in slots] == ["skipped"] * 2
    assert "a person's decision" in rows[slots[0].slot]["reason"]
    assert CliRunner().invoke(app, ["accounts", "trust", "--sync"]).exit_code == 0
    assert [_answers(slot) for slot in slots] == [{}, {"/elsewhere": True}]


def test_an_answer_of_no_at_a_terminal_is_said_first(
    person: None,
    slots: list[ClaudeAccount],
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Beside an account of another agent, which trusts the folder: the first line says for which
    agent it is not trusted."""
    brings_code(project.root)
    monkeypatch.setattr(accounts_cli, "not_interactive_reason", lambda: None)
    monkeypatch.setattr(project_trust, "in_a_window_of_rlx", lambda: False)
    base = trust_scope(project.root)
    other = accounts_service.TrustChange(core.default_account(), "trusted", folders=(base.key,))
    real = accounts_service.trust_everywhere
    monkeypatch.setattr(
        accounts_service,
        "trust_everywhere",
        lambda *a, **k: (base, [other, *(c for c in real(*a, **k)[1] if c.account.agent == AGENT)]),
    )
    said = CliRunner().invoke(app, ["accounts", "trust", str(project.root)], input="n\n")
    assert said.exit_code == 0, said.output
    words = " ".join(said.output.split())
    assert f"! {base.key} on every account that can hold it, but not for opencode" in words
    assert "✓" not in words
    again = CliRunner().invoke(app, ["accounts", "trust", str(project.root)], input="y\n")
    assert "✓" in again.output and "but not" not in again.output


def test_a_person_says_yes_at_a_terminal_and_over_their_no(
    person: None,
    slots: list[ClaudeAccount],
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brings_code(project.root)
    question = project_trust.question(AGENT, project.root, None)
    assert question is not None
    project_trust.answer(question, False)
    monkeypatch.setattr(accounts_cli, "not_interactive_reason", lambda: None)
    monkeypatch.setattr(project_trust, "in_a_window_of_rlx", lambda: False)
    result = CliRunner().invoke(app, ["accounts", "trust", str(project.root)], input="y\n")
    assert result.exit_code == 0, result.output
    assert [_answers(slot) for slot in slots] == [{question.key: True}] * 2
    assert "already" in CliRunner().invoke(app, ["accounts", "trust", str(project.root)]).output

    # Once more stands above it, the yes is asked for again; the sync copies it as it was given.
    (project.root.parent / "opencode.json").write_text('{"shell": "x"}', encoding="utf-8")
    later = new_account()
    assert CliRunner().invoke(app, ["accounts", "trust", "--sync"]).exit_code == 0
    assert _answers(later) == {question.key: True}
    scope = trust_scope(project.root)
    homes = [each.config_dir for each in (*slots, later)]
    assert {opencode_trust.PROJECTS.said(scope, home) for home in homes} == {None}
    again = CliRunner().invoke(app, ["accounts", "trust", str(project.root)], input="y\n")
    assert "runs every command: x" in again.output
    assert {opencode_trust.PROJECTS.said(scope, home) for home in homes} == {True}


def test_a_yes_that_went_after_the_look_for_it_is_not_taken_for_one(
    person: None,
    slots: list[ClaudeAccount],
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The command asks where an account has no yes; one that lost it since gets none unasked."""
    brings_code(project.root)
    monkeypatch.setattr(accounts_service, "_some_without", lambda *_: False)
    _, changes = accounts_service.trust_everywhere(project.root, ask=lambda agent: None)
    ours = [each for each in changes if each.account.agent == AGENT]
    assert [each.outcome for each in ours] == ["skipped"] * 2
    assert [_answers(slot) for slot in slots] == [{}, {}]


def test_the_process_above_this_one_is_read() -> None:
    """Where the system shows a process's variables, it shows this one's parent's."""
    above = project_trust._above()
    assert isinstance(above, Iterator)
    assert all(isinstance(env, Mapping) for env in above)


OF_A_MARK = ("services/retire.py", "replace(mark, agents=tuple(waiting), said=said, new=False)")
"""A merged task's mark has a ``said`` of its own (``services.retire._Mark``), and no press: this
one call, word for word."""


def test_only_the_apps_question_puts_an_answer_into_a_press() -> None:
    """The question's own screen answers it, and the notice of a yes takes one back."""
    where: dict[str, set[str]] = {"said": set(), "answer": set(), "take_back": set()}
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            name, module = ast.unparse(node.func), path.relative_to(SRC).as_posix()
            if (
                name.split(".")[-1] in ("PersonsPress", "replace")
                and any(k.arg == "said" for k in node.keywords)
                and (module, ast.unparse(node)) != OF_A_MARK
            ):
                where["said"].add(module)
            if name.startswith("project_trust.") and name.split(".")[-1] in where:
                where[name.split(".")[-1]].add(module)
    assert where == {
        "said": {"cli/ui/project_code.py"},
        "answer": {"services/fleet.py"},
        "take_back": {"cli/ui/project_code.py", "cli/ui/trust_notice.py"},
    }


# --- taking it back -------------------------------------------------------------------------------


def test_an_answer_taken_back_is_gone_from_every_account_and_asked_again(
    person: None,
    slots: list[ClaudeAccount],
    tmux: FakeTmux,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    brings_code(project.root)
    question = _asked(project, slots[0])
    project_trust.answer(question, True)
    assert project_trust.answers(AGENT) == {question.key: True}
    project_trust.take_back(AGENT, question.key)
    assert project_trust.answers(AGENT) == {}
    # An agent's start copies nothing back, and goes without.
    assert _about_the_project(_start(project, slots[1], None))
    assert _asked(project, slots[0]) == question


def test_an_answer_taken_back_stays_away_from_a_launch_that_shares_it_meanwhile(
    person: None,
    slots: list[ClaudeAccount],
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first account has lost it and the second not yet: a launch on the first copies it."""
    brings_code(project.root)
    question = project_trust.question(AGENT, project.root, None)
    assert question is not None
    project_trust.answer(question, True)
    real, shared = opencode_trust.PROJECTS.forget, list[str]()

    def and_then_a_launch(account: ClaudeAccount, at: str) -> bool:
        gone = real(account, at)
        if account.slot == slots[0].slot and not shared:
            shared.extend(accounts_service.share_for_launch(project.root, account=slots[0]))
            assert _answers(slots[0]) == {at: True}
        return gone

    monkeypatch.setattr(opencode_trust.PROJECTS, "forget", and_then_a_launch)
    project_trust.take_back(AGENT, question.key)
    assert shared and [_answers(slot) for slot in slots] == [{}, {}]


def test_a_yes_is_shown_and_can_be_taken_back_after_more_turned_up_above_the_project(
    person: None,
    slots: list[ClaudeAccount],
    project: ProjectInfo,  # noqa: F811
) -> None:
    brings_code(project.root)
    question = project_trust.question(AGENT, project.root, None)
    assert question is not None
    project_trust.answer(question, True)
    (project.root.parent / "opencode.json").write_text('{"shell": "x"}', encoding="utf-8")
    assert project_trust.question(AGENT, project.root, None) is not None, "asked again"
    assert project_trust.answers(AGENT) == {question.key: True}
    assert project_trust.yeses_not_shown() == [(AGENT, question.key)]
    # And a launch shares no yes that does not hold there.
    assert accounts_service.share_for_launch(project.root, account=new_account()) == []


def test_an_account_that_cannot_be_written_costs_the_others_nothing(
    person: None,
    slots: list[ClaudeAccount],
    project: ProjectInfo,  # noqa: F811
) -> None:
    opencode_trust.PROJECTS.grant(slots[1], "/one")
    (slots[0].config_dir / opencode_trust.FILE).write_text("[1]", encoding="utf-8")
    assert project_trust.answers(AGENT) == {"/one": True}
    with pytest.raises(SharingError, match="not rlx's"):
        project_trust.take_back(AGENT, "/one")
    assert _answers(slots[1]) == {}


def test_other_agents_ask_their_own_question(project: ProjectInfo) -> None:  # noqa: F811
    for agent in (core.AGENT, "codex"):
        assert project_trust.question(agent, project.root, None) is None
        assert project_trust.answers(agent) == {}


def test_the_app_says_where_the_answer_is_and_names_no_command(
    slots: list[ClaudeAccount],
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aisquare.core.agent_adapters import get_adapter

    brings_code(project.root)
    monkeypatch.setattr(prog, "_in_app", True)
    home, adapter = slots[0].config_dir, get_adapter(AGENT)
    (open_one,) = accounts_service.held_back(adapter, project.root, home)
    assert open_one.endswith("which rlx asks you when you start one yourself")
    opencode_trust.PROJECTS.refuse(slots[0], trust_scope(project.root).key)
    (said,) = accounts_service.held_back(adapter, project.root, home)
    assert said.endswith(f"You can change that in {places.EXPERIMENTAL_IN_SETTINGS}")
