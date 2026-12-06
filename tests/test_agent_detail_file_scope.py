"""A board command an agent runs reads a file it is named only in that agent's tree (task #103,
[KIMI][SEC2]).

The #102 tester's residual (board #31515), merged since #767 and needing no sandbox: a Kimi
slot's rules allow ``aisquare task add``, which runs with nobody asked, as the user, and
``--detail-file <the slot's kimi-code.key>`` put the key on the board, where every agent,
Anthropic's too, reads it back. #772 scoped that read for a sandboxed session; every agent rlx
launches now names its tree (``agent_launch.name_tree``, ``core.spawn.AGENT_TREE_ENV``) and the
read keeps to it (``store_broker.read_named``), whatever its account; a person at a shell of
their own reads any file, as before. The native half is
``tests/test_claude_native_kimi_detail_file.py``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from aisquare.cli import accounts as accounts_cli
from aisquare.cli.app import app
from aisquare.core import claude_accounts as core
from aisquare.core import paths, spawn
from aisquare.core.agent_adapters import claude_provider
from aisquare.core.orchestrator import team_project
from aisquare.core.spawn import AGENT_TREE_ENV, MANAGER_DIR_ENV
from aisquare.core.store import store_session
from aisquare.services import agent_launch, store_broker, team
from tests.test_claude_accounts import _installed
from tests.test_store_broker import work  # noqa: F401 - the fixture, by name

FAKE = "sk-kimi-test-0000-not-for-the-board"
REFUSED = "is outside this agent's tree: a board command of an agent reads only there"
#: On native Windows no rlx agent runs, and an agent's command reads no file by name: its
#: refusal names ``--detail`` alone (#104's review, the manager's ruling at board #31597).
WINDOWS_HOW = "an agent's board command reads no file on Windows: give its text with --detail"
HOW = (
    WINDOWS_HOW
    if sys.platform == "win32"
    else "write the file in this agent's tree, or give its text with --detail"
)
#: A test of an agent's command READING a file by name: none does on native Windows.
POSIX_READS = pytest.mark.skipif(
    sys.platform == "win32",
    reason="rlx agents never run on native Windows (no tmux; the fleet runs in WSL2 there): "
    "an agent's board command reads no file by name there, and #103's refusal holds fail-closed",
)
NO_TREE = "this agent's launch named no tree"
#: What it asks for (K2b's addendum 2, board seq 8728): a restart from rlx, in the words of the
#: in-app note after an update (UP1 #83): Restart all… does every one, managers last by itself,
#: so "managers first" is for restarts one by one.
RESTART = (
    "restart it in its project from rlx (Restart all… under ⚙ Settings, or the agent's "
    "Restart, managers first)"
)


@dataclass(frozen=True)
class Agent:
    """A board command's process as an agent's launch leaves it: its launch id (the ``work``
    fixture's) and its tree, the board's checkout; a slot's key outside it."""

    tree: Path
    key: Path


@pytest.fixture
def agent(work: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Agent:  # noqa: F811
    key = tmp_path / "slot" / claude_provider.KEY_FILE
    key.parent.mkdir()
    key.write_text(f"{FAKE}\n", encoding="utf-8")
    monkeypatch.setenv(AGENT_TREE_ENV, str(work.resolve()))
    return Agent(work.resolve(), key)


def _add(title: str, named: Path | str, *, as_json: bool = False) -> Result:
    shape = ["--json"] if as_json else []
    return CliRunner().invoke(app, [*shape, "task", "add", title, "--detail-file", str(named)])


def _said(result: Result) -> str:
    return f"{result.stdout}{result.stderr}"


def _store_bytes() -> bytes:
    """Every byte of the board's store as it lies on disk: the database, its WAL and the rest."""
    database = paths.db_path()
    return b"".join(
        found.read_bytes()
        for found in database.parent.iterdir()
        if found.name.startswith(database.name) and found.is_file()
    )


def _titles() -> list[str]:
    with store_session() as store:
        return [t.title for project in store.list_projects() for t in store.team_tasks(project.id)]


def test_an_agents_detail_file_outside_its_tree_is_refused_with_no_byte_of_it_kept(
    agent: Agent, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The slot's key by its path, by a link in the tree, by a ``..`` out of the tree and by a
    relative name from a directory outside it: each refused, saying what to do instead, with
    no task made and no byte of the key in what was said or anywhere in the store."""
    link = agent.tree / "notes.md"
    link.symlink_to(agent.key)
    climbing = agent.tree / os.path.relpath(agent.key, agent.tree)
    assert ".." in climbing.parts
    for n, named in enumerate((agent.key, link, climbing)):
        result = _add(f"leak {n}", named)
        assert result.exit_code != 0, _said(result)
        assert REFUSED in _said(result) and HOW in _said(result), _said(result)
        assert FAKE not in _said(result)
    monkeypatch.chdir(agent.key.parent)
    relative = _add("leak relative", claude_provider.KEY_FILE)
    assert relative.exit_code != 0 and REFUSED in _said(relative), _said(relative)

    assert not any(title.startswith("leak") for title in _titles())
    assert FAKE.encode() not in _store_bytes()


@POSIX_READS
def test_an_agents_detail_file_in_its_tree_is_read(agent: Agent) -> None:
    """By its absolute path, by a name relative to the agent's directory, and by a link that
    stays in the tree."""
    brief = agent.tree / "docs" / "brief.md"
    brief.parent.mkdir()
    brief.write_text("objective: x\n", encoding="utf-8")
    (agent.tree / "brief-link.md").symlink_to(brief)
    names: tuple[Path | str, ...] = (brief, "docs/brief.md", agent.tree / "brief-link.md")
    for n, named in enumerate(names):
        result = _add(f"fine {n}", named, as_json=True)
        assert result.exit_code == 0, _said(result)
        assert json.loads(result.stdout)["detail"].strip() == "objective: x"


@pytest.mark.parametrize("tree", ["/", "<home>", "", "relative/tree", None], ids=lambda t: repr(t))
def test_an_agent_whose_tree_is_lost_or_widened_reads_no_file(
    agent: Agent, monkeypatch: pytest.MonkeyPatch, tree: str | None
) -> None:
    """A tree set by hand to a filesystem root, the home, nothing or a relative path, or taken
    out of the environment while the launch id stays (``env -u``, ``unset``; each of which
    Claude Code asks about first, the command no longer an allowed board command): no tree, so
    no file is read, the key's nor one of the checkout's."""
    if tree is None:
        monkeypatch.delenv(AGENT_TREE_ENV)
    else:
        monkeypatch.setenv(AGENT_TREE_ENV, str(Path.home()) if tree == "<home>" else tree)
    brief = agent.tree / "brief.md"
    brief.write_text("objective: x\n", encoding="utf-8")
    for named in (agent.key, brief):
        result = _add("lost", named)
        assert result.exit_code != 0, _said(result)
        assert NO_TREE in _said(result) and FAKE not in _said(result), _said(result)
        assert RESTART in " ".join(_said(result).split()), _said(result)
        assert "relaunch" not in _said(result), _said(result)
    assert FAKE.encode() not in _store_bytes()


def test_a_person_at_a_shell_of_their_own_reads_any_file_as_before(
    agent: Agent, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner, or a manager, at a shell no launch started: no launch id and no tree, and
    ``--detail-file`` reads what it is named, outside every tree, as it always did."""
    monkeypatch.delenv(AGENT_TREE_ENV)
    monkeypatch.delenv("AISQUARE_LAUNCH_ID")
    assert store_broker.agent_tree() is None
    result = _add("theirs", agent.key, as_json=True)
    assert result.exit_code == 0, _said(result)
    assert json.loads(result.stdout)["detail"].strip() == FAKE


def test_a_manager_at_a_shell_of_their_own_reads_any_file_as_before(
    agent: Agent, manager: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A person at a shell no launch started, with a manager's role and folder in it (set by
    hand, or left from a manager's pane): no launch id and no tree, so it is no agent's
    command, and ``--detail-file`` reads what it is named, its folder's and a slot's key alike,
    as it always did (K7 of #104's review)."""
    monkeypatch.delenv(AGENT_TREE_ENV)
    monkeypatch.delenv("AISQUARE_LAUNCH_ID")
    assert store_broker.agent_tree() is None and store_broker.manager_folder() == (manager,)
    contract = manager / "contract.md"
    contract.write_text("objective: the manager's\n", encoding="utf-8")
    for n, (named, detail) in enumerate(
        ((agent.key, FAKE), (contract, "objective: the manager's"))
    ):
        result = _add(f"theirs {n}", named, as_json=True)
        assert result.exit_code == 0, _said(result)
        assert json.loads(result.stdout)["detail"].strip() == detail


def _checkout(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path.resolve()


@pytest.mark.parametrize("agent_id", ["claude-code", "codex"])
def test_every_launch_names_its_agent_its_tree_over_any_the_binding_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, agent_id: str
) -> None:
    """``aisquare launch`` and ``team spawn --exec`` (``launch_identity``), for an Anthropic
    slot's agent as for a Kimi one's and for Codex: its checkout. A value the role's binding or
    the shell set (here ``/``) is written over; a launch in the home names none."""
    checkout = _checkout(tmp_path / "repo")
    monkeypatch.chdir(checkout)
    selected = agent_launch.resolve("coder", agent=agent_id, cwd=checkout)
    env = {**os.environ, AGENT_TREE_ENV: "/"}
    agent_launch.launch_identity(env, selected, None)
    assert env[AGENT_TREE_ENV] == str(checkout)
    assert store_broker.agent_tree(env) == (checkout,)

    monkeypatch.chdir(Path.home())
    env = {**os.environ, AGENT_TREE_ENV: "/"}
    agent_launch.launch_identity(env, selected, None)
    assert env[AGENT_TREE_ENV] == "" and store_broker.agent_tree(env) == ()


def test_accounts_run_names_the_agent_it_opens_its_tree(
    fake_home: Path, runner: CliRunner, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``accounts run <slot>`` opens Claude Code on the slot, its board rules with it: its board
    commands keep to its tree as a launch's do."""
    _installed(monkeypatch)
    core.create_account()
    checkout = _checkout(tmp_path / "repo")
    monkeypatch.chdir(checkout)
    captured: dict[str, Any] = {}
    monkeypatch.setattr(accounts_cli, "_exec", lambda b, argv, env: captured.update(env=env))
    monkeypatch.setenv("AISQUARE_ROLE", "manager")  # a manager's shell's, not this agent's
    monkeypatch.setenv(MANAGER_DIR_ENV, str(tmp_path / "projects" / "p" / "manager"))
    result = runner.invoke(app, ["accounts", "run", "2"])
    assert result.exit_code == 0, result.output
    assert captured["env"][AGENT_TREE_ENV] == str(checkout)
    assert MANAGER_DIR_ENV not in captured["env"], "no role's launch: no manager folder"


def test_no_child_rlx_starts_inherits_an_agents_tree() -> None:
    """A tmux server an agent's shell starts hands its environment to every window, a person's
    shell among them: the tree goes, as the launch's identity does, and an agent the window
    starts names its own."""
    env = {
        "PATH": os.environ["PATH"],
        AGENT_TREE_ENV: "/var/tmp/tree",
        MANAGER_DIR_ENV: "/var/tmp/h/projects/p/manager",
    }
    for child in (spawn.untraced_env(env), spawn.tmux_client_env(env)):
        assert AGENT_TREE_ENV not in child and MANAGER_DIR_ENV not in child


# --- #104: a manager reads its own state folder too ---------------------------------------
#
# The manager protocol keeps contracts in files and passes them by path, in the manager's own
# state folder, ``<rlx home>/projects/<project id>/manager``: outside its checkout, so #103
# refused them. A manager's launch names that folder (``MANAGER_DIR_ENV``), and a board command
# a manager runs reads there and in its tree, nowhere else.


@pytest.fixture
def manager(agent: Agent, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The agent as a manager's launch leaves it: its role, and its own state folder as its
    cycle names it (``team.own_state_dir``, which the launch asks)."""
    monkeypatch.setenv("AISQUARE_ROLE", "manager")
    found = team.own_state_dir("manager", agent.tree, None)
    assert found is not None
    folder = found.resolve()
    folder.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv(MANAGER_DIR_ENV, str(folder))
    return folder


def test_a_managers_launch_names_its_own_folder_and_no_other_launch_does(
    work: Path,  # noqa: F811
) -> None:
    """``launch_identity`` for a manager (a numbered seat too) names its project's manager
    folder, over one the shell or a binding set; for any other role, none."""
    selected = agent_launch.resolve("coder", agent="claude-code", cwd=work)
    folder = (paths.project_data_dir(team_project(work).id) / "manager").resolve()
    for role in ("manager", "manager2"):
        env = {**os.environ, "AISQUARE_ROLE": role, MANAGER_DIR_ENV: "/"}
        agent_launch.launch_identity(env, selected, None)
        assert env[MANAGER_DIR_ENV] == str(folder), role
    for role in ("coder", "tester", "reviewer"):
        env = {**os.environ, "AISQUARE_ROLE": role, MANAGER_DIR_ENV: str(folder)}
        agent_launch.launch_identity(env, selected, None)
        assert MANAGER_DIR_ENV not in env, role


@POSIX_READS
def test_a_manager_reads_a_contract_from_its_own_folder(agent: Agent, manager: Path) -> None:
    contract = manager / "task-104.md"
    contract.write_text("objective: from the manager's folder\n", encoding="utf-8")
    result = _add("from the folder", contract, as_json=True)
    assert result.exit_code == 0, _said(result)
    assert json.loads(result.stdout)["detail"].strip() == "objective: from the manager's folder"
    brief = agent.tree / "brief.md"
    brief.write_text("objective: from the tree\n", encoding="utf-8")
    assert _add("from the tree", brief, as_json=True).exit_code == 0


@POSIX_READS
def test_a_manager_reads_its_folder_spelled_through_the_legacy_home_link(
    agent: Agent, manager: Path
) -> None:
    """K1R of #824, MAJOR 2: the 0.10.2.1 home move leaves ``~/.aisquare`` a link to the rlx
    home beside it (``home_migration``), and a manager writes its contracts' paths that way:
    ``~/.aisquare/projects/<id>/manager/<file>`` is its own folder, read as such. The home's
    root by the same link is still refused."""
    home = paths.aisquare_home().resolve()
    legacy = home.parent / ".aisquare"
    legacy.symlink_to(home, target_is_directory=True)
    contract = manager / "contract.md"
    contract.write_text("objective: by the old name\n", encoding="utf-8")
    result = _add("by the link", legacy / contract.relative_to(home), as_json=True)
    assert result.exit_code == 0, _said(result)
    assert json.loads(result.stdout)["detail"].strip() == "objective: by the old name"
    (home / "contract.md").write_text("objective: the home's\n", encoding="utf-8")
    refused = _add("the home's", legacy / "contract.md")
    assert refused.exit_code != 0 and REFUSED in _said(refused), _said(refused)
    assert "objective:" not in _said(refused)


@POSIX_READS
def test_an_agents_detail_file_spelled_through_a_link_to_its_tree_is_read(
    agent: Agent, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """K1R of #824, MAJOR 2: a shell whose logical ``pwd`` reached the tree through a link (a
    symlinked cwd), and a path given from it, is the agent's own tree, read as such; so is
    ``/var`` on macOS, a link to ``/private/var``."""
    brief = agent.tree / "docs" / "brief.md"
    brief.parent.mkdir()
    brief.write_text("objective: x\n", encoding="utf-8")
    linked = tmp_path / "linked"
    linked.symlink_to(agent.tree, target_is_directory=True)
    monkeypatch.chdir(linked)
    names: list[Path | str] = [linked / "docs" / "brief.md", "docs/brief.md"]
    if agent.tree.is_relative_to("/private/var"):
        names.append(Path("/var") / brief.relative_to("/private/var"))
    for n, named in enumerate(names):
        result = _add(f"linked {n}", named, as_json=True)
        assert result.exit_code == 0, (named, _said(result))
        assert json.loads(result.stdout)["detail"].strip() == "objective: x"


@POSIX_READS
def test_no_link_of_the_way_to_the_tree_leads_out_of_it(agent: Agent, tmp_path: Path) -> None:
    """K1R of #824, MAJOR 2: following the links of the way to the tree lets nothing outside
    it in. The slot's key by a link of the way to its directory, by one to above the tree, by
    a ``..`` from the symlinked tree, by a link in the tree whose target is spelled through a
    link of the way, and a link that loops: each refused, with no byte of the key kept."""
    (tmp_path / "out").symlink_to(agent.key.parent, target_is_directory=True)
    (tmp_path / "up").symlink_to(tmp_path, target_is_directory=True)
    (tmp_path / "linked").symlink_to(agent.tree, target_is_directory=True)
    (tmp_path / "loop").symlink_to(tmp_path / "loop")
    inner = agent.tree / "notes.md"
    inner.symlink_to(tmp_path / "up" / agent.key.relative_to(tmp_path))
    for n, named in enumerate(
        (
            tmp_path / "out" / agent.key.name,
            tmp_path / "up" / agent.key.relative_to(tmp_path),
            tmp_path / "linked" / ".." / agent.key.relative_to(tmp_path),
            inner,
            tmp_path / "loop" / "x.md",
        )
    ):
        result = _add(f"leak {n}", named)
        assert result.exit_code != 0, (named, _said(result))
        assert REFUSED in _said(result) and FAKE not in _said(result), (named, _said(result))
    assert not any(title.startswith("leak") for title in _titles())
    assert FAKE.encode() not in _store_bytes()


def test_a_manager_reads_nothing_else_outside_its_tree(agent: Agent, manager: Path) -> None:
    """Another project's manager folder, a file at the rlx home's root, the slot's key, a link
    in its own folder to the key, and a ``..`` from its folder into another project's: each
    refused, saying where it may read, with no byte of any of them kept."""
    other = paths.project_data_dir("prj_another") / "manager" / "contract.md"
    other.parent.mkdir(parents=True)
    other.write_text("objective: another project's\n", encoding="utf-8")
    at_root = paths.aisquare_home() / "contract.md"
    at_root.write_text("objective: the home's\n", encoding="utf-8")
    link = manager / "key.md"
    link.symlink_to(agent.key)
    climbing = manager / os.path.relpath(other, manager)
    assert ".." in climbing.parts
    for n, named in enumerate((other, at_root, agent.key, link, climbing)):
        result = _add(f"out {n}", named)
        said = _said(result)
        assert result.exit_code != 0, said
        where = WINDOWS_HOW if sys.platform == "win32" else f"this agent's tree or {manager}"
        assert REFUSED in said and where in said, said
        assert FAKE not in said and "objective:" not in said, said
    assert not any(title.startswith("out") for title in _titles())
    assert FAKE.encode() not in _store_bytes()


@POSIX_READS
@pytest.mark.parametrize("role", ["coder", "tester", "reviewer", ""])
def test_no_other_roles_command_reads_the_managers_folder(
    agent: Agent, manager: Path, monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    """The folder named, by a launch or by hand, and the command's role not a manager's: it
    reads in its tree alone. A manager's numbered seat is a manager."""
    contract = manager / "contract.md"
    contract.write_text("objective: the manager's\n", encoding="utf-8")
    monkeypatch.setenv("AISQUARE_ROLE", role)
    refused = _add("not mine", contract)
    assert refused.exit_code != 0 and REFUSED in _said(refused), _said(refused)
    monkeypatch.setenv("AISQUARE_ROLE", "manager2")
    assert _add("a seat", contract, as_json=True).exit_code == 0


def test_a_folder_named_by_hand_counts_only_if_it_is_a_managers_folder(
    agent: Agent, manager: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``AISQUARE_MANAGER_DIR`` set by hand (which Claude Code asks about first) to the slot's
    directory, the rlx home, its ``projects`` or a folder of a project that is not ``manager``:
    no folder, so nothing there is read."""
    home = paths.aisquare_home().resolve()
    elsewhere = home / "projects" / "prj_x" / "keys"
    elsewhere.mkdir(parents=True)
    (elsewhere / "c.md").write_text("objective: x\n", encoding="utf-8")
    (home / "c.md").write_text("objective: x\n", encoding="utf-8")
    for named, read in (
        (agent.key.parent, agent.key),
        (home, home / "c.md"),
        (home / "projects", home / "c.md"),
        (elsewhere, elsewhere / "c.md"),
        (manager.parent / ".." / "prj_x" / "manager", elsewhere / "c.md"),
    ):
        monkeypatch.setenv(MANAGER_DIR_ENV, str(named))
        assert store_broker.manager_folder() == (), named
        result = _add("by hand", read)
        assert result.exit_code != 0 and REFUSED in _said(result), (named, _said(result))
        assert FAKE not in _said(result)


def test_on_windows_an_agents_refusal_names_detail_alone(
    agent: Agent, manager: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On native Windows an agent's command reads no file by name (#103's walk is POSIX's, and
    no rlx agent runs there): a file in its tree, in its manager folder, or outside both is
    refused, pointing at ``--detail``, never at a place it cannot read either."""
    monkeypatch.setattr(sys, "platform", "win32")
    brief = agent.tree / "brief.md"
    brief.write_text("objective: x\n", encoding="utf-8")
    contract = manager / "contract.md"
    contract.write_text("objective: y\n", encoding="utf-8")
    for named in (brief, contract, agent.key):
        result = _add("on windows", named)
        said = _said(result)
        assert result.exit_code != 0, said
        assert WINDOWS_HOW in said and "write the file in" not in said, said
        assert FAKE not in said and "objective:" not in said, said
    assert not any(title == "on windows" for title in _titles())
