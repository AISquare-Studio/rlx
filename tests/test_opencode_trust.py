"""A project's own code that opencode would start: what counts, and what a yes lets start."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.agent_adapters import get_adapter, opencode_copy, opencode_launch, opencode_trust
from aisquare.core.claude_sharing import SharingError, trust_scope, worktree_scope
from aisquare.models import ClaudeAccount
from aisquare.services import claude_accounts

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="its agents run in WSL2 there")


def _repo(at: Path) -> Path:
    at.mkdir(parents=True)
    git = ("git", "-C", str(at), "-c", "user.name=f", "-c", "user.email=f@x.invalid")
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "init"], check=True)
    return at.resolve()


def _brings(root: Path, *servers: str, plugin: str | None = None) -> None:
    held = {name: {"type": "local", "command": [f"{root}/{name}"]} for name in servers}
    (root / "opencode.json").write_text(json.dumps({"mcp": {"servers": held}}), encoding="utf-8")
    if plugin is not None:
        folder = root / ".opencode" / "plugins"
        folder.mkdir(parents=True)
        (folder / plugin).write_text("", encoding="utf-8")


def _account(tmp_path: Path) -> ClaudeAccount:
    home = tmp_path / "account"
    home.mkdir(exist_ok=True)
    return ClaudeAccount(slot=1, config_dir=home, agent="opencode")


def _launched(folder: Path, home: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any]:
    """A launch in ``folder``: what the account's policies allow, and the instruction files it
    names itself, ``None`` for one that reads the project's settings."""
    monkeypatch.chdir(folder)
    env = {"AISQUARE_ROLE": "coder"}
    opencode_launch.finish(["/bin/opencode"], env, home=home)
    held = json.loads((home / "opencode.json").read_text(encoding="utf-8"))["policies"]
    code = [rule for rule in held if rule["action"] in ("plugin.use", "mcp.use")]
    allowed = {rule["resource"] for rule in code if rule["effect"] == "allow"}
    settings = json.loads(env[opencode_launch.CONTENT_VAR])
    off = env.get(opencode_trust.OFF_ENV) == "1"
    assert settings["plugins"][0]["options"]["shell"][opencode_trust.OFF_ENV] is None
    assert off is ("instructions" in settings)
    return allowed - {str(opencode_copy.place(home)), "aisquare"}, settings.get("instructions")


def test_what_a_project_brings_is_told_by_its_names(tmp_path: Path) -> None:
    root = _repo(tmp_path / "repo")
    assert opencode_trust.brought(trust_scope(root)).named == ()
    plugins = root / ".opencode" / "plugin"
    plugins.mkdir(parents=True)
    (plugins / "a.ts").write_text("")
    (plugins / "notes.md").write_text("")
    (root / ".opencode" / "opencode.json").write_text('{"mcp": {"old": {"type": "local"}}}')
    (root / "opencode.jsonc").write_text(
        """{
          // "mcp": {"servers": {"not-this": {}}},
          "plugin": ["@acme/one@1.2.0", ["two", {"x": 1}], "-three"], /* and */
          "plugins": [{"package": "./tools/four"}, "github:acme/five"],
          "mcp": {"servers": {"db": {"url": "https://x/*y*/"},}, "timeout": 5},
        }"""
    )
    (root / "src").mkdir()
    found = opencode_trust.brought(trust_scope(root / "src"))
    assert found.named == (
        ".opencode",
        "opencode.jsonc",
        "plugin a.ts",
        "plugin @acme/one@1.2.0",
        "plugin two",
        "plugin ./tools/four",
        "plugin github:acme/five",
        "MCP server old",
        "MCP server db",
    )
    assert set(found.plugins) == {
        str(plugins / "a.ts"),
        "@acme/one",
        "two",
        str(root / "tools" / "four"),
        "github:acme/five",
    }


def test_a_projects_settings_wait_for_a_yes_and_the_receipt_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, account = _repo(tmp_path / "repo"), _account(tmp_path)
    _brings(root, "db", plugin="deploy.js")
    (root / "CLAUDE.md").write_text("be brief", encoding="utf-8")
    allowed, words = _launched(root, account.config_dir, monkeypatch)
    assert allowed == set() and words == [str(root / "CLAUDE.md")]
    adapter = get_adapter("opencode")
    (note,) = claude_accounts.held_back(adapter, root, account.config_dir)
    assert ".opencode, opencode.json, plugin deploy.js, MCP server db" in note
    assert "accounts trust" in note

    assert opencode_trust.PROJECTS.grant(account, trust_scope(root).key) == [str(root)]
    assert opencode_trust.PROJECTS.grant(account, trust_scope(root).key) == []
    assert opencode_trust.PROJECTS.read(account) == {str(root): True}
    allowed, words = _launched(root, account.config_dir, monkeypatch)
    assert allowed == {f"{root}/.opencode/plugins/deploy.js", "db"} and words is None
    assert claude_accounts.held_back(adapter, root, account.config_dir) == []


def test_a_yes_covers_the_repositorys_worktrees(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, account = _repo(tmp_path / "repo"), _account(tmp_path)
    tree = tmp_path / "tree"
    subprocess.run(["git", "-C", str(root), "worktree", "add", "-q", str(tree)], check=True)
    _brings(tree, plugin="deploy.js")
    opencode_trust.PROJECTS.grant(account, trust_scope(root).key)
    allowed, _ = _launched(tree, account.config_dir, monkeypatch)
    assert allowed == {f"{tree.resolve()}/.opencode/plugins/deploy.js"}


def test_one_projects_yes_is_none_of_anothers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A policy knows a server by its name alone, and the account's launches share theirs: the
    other project's settings are not read at all."""
    one, two, account = _repo(tmp_path / "1"), _repo(tmp_path / "2"), _account(tmp_path)
    _brings(one, "db")
    _brings(two, "db")
    opencode_trust.PROJECTS.grant(account, str(one))
    assert _launched(one, account.config_dir, monkeypatch) == ({"db"}, None)
    assert _launched(two, account.config_dir, monkeypatch) == ({"db"}, [])


def test_what_a_project_may_get_later_waits_for_the_yes_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """opencode reads settings that come while it runs. There is nothing to tell of yet."""
    root, account = _repo(tmp_path / "repo"), _account(tmp_path)
    (root / "AGENTS.md").write_text("be brief", encoding="utf-8")
    words = [str(root / "AGENTS.md")]
    assert _launched(root, account.config_dir, monkeypatch) == (set(), words)
    assert claude_accounts.held_back(get_adapter("opencode"), root, account.config_dir) == []
    (root / ".claude" / "skills").mkdir(parents=True)
    (note,) = claude_accounts.held_back(get_adapter("opencode"), root, account.config_dir)
    assert "this project brings .claude/skills: " in note


def test_the_accounts_own_servers_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, account = _repo(tmp_path / "repo"), _account(tmp_path)
    held = {"mcp": {"servers": {"docs": {"type": "remote", "url": "https://docs.example/mcp"}}}}
    (account.config_dir / "opencode.json").write_text(json.dumps(held), encoding="utf-8")
    assert _launched(root, account.config_dir, monkeypatch) == ({"docs"}, [])


def test_the_instruction_files_are_those_opencode_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first of a folder's two, from the home of the person down, else from the checkout."""
    root = _repo(tmp_path / "home" / "work" / "repo")
    (root / "sub").mkdir()
    for file in ("AGENTS.md", "CLAUDE.md", "sub/CLAUDE.md"):
        (root / file).write_text("", encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path / "elsewhere"))
    here = (root / "AGENTS.md", root / "sub" / "CLAUDE.md")
    assert opencode_trust.instructions(root / "sub") == here
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    above = (root.parent.parent / "AGENTS.md", root.parent / "AGENTS.md")
    assert opencode_trust.instructions(root / "sub") == (*above, *here)


def test_a_record_that_cannot_be_read_is_no_yes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, account = _repo(tmp_path / "repo"), _account(tmp_path)
    _brings(root, "db")
    (account.config_dir / opencode_trust.FILE).write_text("[1]", encoding="utf-8")
    allowed, _ = _launched(root, account.config_dir, monkeypatch)
    assert allowed == set()
    with pytest.raises(SharingError, match="not rlx's"):
        opencode_trust.PROJECTS.grant(account, str(root))


def test_a_yes_is_for_what_lies_above_the_project_as_it_was_then(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """opencode reads settings up to the root of the disk, and can be told to read none, or all."""
    root, account = _repo(tmp_path / "code" / "repo"), _account(tmp_path)
    adapter, above = get_adapter("opencode"), root.parent
    _brings(above, "theirs")
    held = opencode_trust.brought(trust_scope(root)).named
    assert held == (f"{above}/opencode.json", "MCP server theirs"), "named, so a yes is to it"
    assert _launched(root, account.config_dir, monkeypatch) == (set(), [])

    key = trust_scope(root).key
    assert opencode_trust.PROJECTS.grant(account, key) == [key]
    assert _launched(root, account.config_dir, monkeypatch) == ({"theirs"}, None)
    (root / "sub").mkdir()
    assert _launched(root / "sub", account.config_dir, monkeypatch) == ({"theirs"}, None)

    _brings(tmp_path, "later")
    (note,) = claude_accounts.held_back(adapter, root, account.config_dir)
    assert f"{tmp_path.resolve()}/opencode.json" in note
    assert _launched(root, account.config_dir, monkeypatch) == ({"theirs"}, [])
    said = opencode_trust.PROJECTS.said(trust_scope(root), account.config_dir)
    assert said is None, "so it is asked for again"
    assert opencode_trust.PROJECTS.read(account) == {key: True}, "and can still be taken back"
    assert opencode_trust.PROJECTS.grant(account, key) == [key]
    assert _launched(root, account.config_dir, monkeypatch) == ({"theirs", "later"}, None)


def test_a_yes_to_a_folder_alone_is_none_to_the_repository_it_is_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, account = _repo(tmp_path / "home"), _account(tmp_path)
    folder = root / "week"
    folder.mkdir()
    _brings(root, "db")
    opencode_trust.PROJECTS.grant(account, str(folder))
    assert _launched(folder, account.config_dir, monkeypatch) == (set(), [])


def test_outside_git_a_yes_is_for_that_folder_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    account, answers = _account(tmp_path), opencode_trust.PROJECTS
    folder = (tmp_path / "loose").resolve()
    below = folder / "one"
    below.mkdir(parents=True)
    _brings(folder, "db")
    _brings(below, "other")
    answers.allow(account, trust_scope(folder))
    assert _launched(folder, account.config_dir, monkeypatch) == ({"db"}, None)
    assert answers.said(trust_scope(below), account.config_dir) is None
    assert _launched(below, account.config_dir, monkeypatch) == ({"db"}, [])
    names = {part.name for part in answers.brings(trust_scope(below))}
    assert names == {"db", "other", "opencode.json", f"{folder}/opencode.json"}
    answers.allow(account, trust_scope(below))
    assert _launched(below, account.config_dir, monkeypatch) == ({"db", "other"}, None)
    answers.refuse(account, str(below))
    assert answers.said(trust_scope(folder), account.config_dir) is True


def _tree(root: Path, at: Path) -> Path:
    subprocess.run(["git", "-C", str(root), "worktree", "add", "-q", str(at)], check=True)
    return at.resolve()


def test_a_yes_in_a_worktree_is_for_the_settings_above_that_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Which are others than those above the main checkout: the yes takes, and is asked once."""
    root, account = _repo(tmp_path / "repo"), _account(tmp_path)
    over = tmp_path / "trees"
    over.mkdir()
    tree, answers, home = _tree(root, over / "one"), opencode_trust.PROJECTS, account.config_dir
    _brings(tree, "db")
    _brings(over, "theirs")
    assert "theirs" in {part.name for part in answers.brings(trust_scope(tree))}
    answers.allow(account, trust_scope(tree))
    assert answers.said(trust_scope(tree), home) is True
    assert _launched(tree, home, monkeypatch) == ({"db", "theirs"}, None)
    assert answers.said(trust_scope(root), home) is True

    _brings(tmp_path, "later")
    assert answers.said(trust_scope(tree), home) is None
    assert answers.said(trust_scope(root), home) is None
    answers.allow(account, trust_scope(root))
    assert answers.said(trust_scope(tree), home) is True, "what it was for before counts still"


def test_only_a_worktree_the_repository_lists_has_its_yes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A copy of one is a project of its own, whatever the repository's record says it started."""
    root, account = _repo(tmp_path / "repo"), _account(tmp_path)
    tree, answers, home = (
        _tree(root, tmp_path / "tree"),
        opencode_trust.PROJECTS,
        account.config_dir,
    )
    _brings(tree, "db", plugin="deploy.js")
    copied = tmp_path / "copied"
    shutil.copytree(tree, copied)
    answers.allow(account, trust_scope(root))
    record = home / opencode_trust.FILE
    held = json.loads(record.read_text(encoding="utf-8"))
    held[str(root)]["plugins"] = [f"{copied.resolve()}/.opencode/plugins/deploy.js"]
    held[str(root)]["servers"] = ["db"]
    record.write_text(json.dumps(held), encoding="utf-8")
    before = record.read_bytes()

    assert answers.said(trust_scope(copied), home) is None
    _, words = _launched(copied, home, monkeypatch)
    assert words == [], "without its settings"
    assert record.read_bytes() == before, "and nothing of it is noted"
    assert _launched(tree, home, monkeypatch)[1] is None


@pytest.mark.parametrize("place", ["repo/.trees/new", "trees/new"])
def test_a_yes_before_the_worktree_is_made_holds_in_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    root, account = _repo(tmp_path / "repo"), _account(tmp_path)
    tree, answers = tmp_path / place, opencode_trust.PROJECTS
    tree.parent.mkdir()
    _brings(root, "db")
    _brings(tree.parent, "theirs")
    scope = worktree_scope(root, tree)
    assert {"db", "theirs"} <= {part.name for part in answers.brings(scope)}
    answers.allow(account, scope)
    _tree(root, tree)
    assert answers.said(trust_scope(tree), account.config_dir) is True
    allowed, words = _launched(tree, account.config_dir, monkeypatch)
    assert "theirs" in allowed and words is None


def test_a_yes_holds_in_a_worktree_made_within_another_worktree(tmp_path: Path) -> None:
    """A project whose own folder is a worktree: its settings stand above the new tree."""
    main, account = _repo(tmp_path / "main"), _account(tmp_path)
    root, answers = _tree(main, tmp_path / "work"), opencode_trust.PROJECTS
    _brings(root, "db")
    scope = worktree_scope(root, root / ".trees" / "new")
    assert "db" in {part.name for part in answers.brings(scope)}
    answers.allow(account, scope)
    tree = _tree(root, root / ".trees" / "new")
    for folder in (tree, root):
        assert answers.said(trust_scope(folder), account.config_dir) is True


def test_a_copied_yes_is_for_what_it_was_given_for(tmp_path: Path) -> None:
    root, first, answers = _repo(tmp_path / "over" / "repo"), _account(tmp_path), opencode_trust
    other = tmp_path / "other"
    other.mkdir()
    second = ClaudeAccount(slot=2, config_dir=other, agent="opencode")
    _brings(root.parent, "theirs")
    trust, scope = answers.PROJECTS, trust_scope(root)
    trust.allow(first, scope)
    _brings(tmp_path, "later")
    trust.copy(first, second, scope.key)
    assert trust.said(scope, other) is None, "the copy says no more than the yes did"
    (tmp_path / "opencode.json").unlink()
    assert trust.said(scope, other) is True

    trust.refuse(second, scope.key)
    trust.copy(first, second, scope.key)
    assert trust.said(scope, other) is False, "never over a no"
    trust.forget(first, scope.key)
    trust.forget(second, scope.key)
    trust.copy(first, second, scope.key)
    assert trust.read(second) == {}, "a yes that is gone is not brought back"


def test_a_persons_own_and_opencodes_program_are_no_projects_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    root = _repo(home / "work")
    monkeypatch.setenv("HOME", str(home))
    (home / ".claude" / "skills").mkdir(parents=True)  # opencode reads them as the person's
    (home / ".opencode" / "bin").mkdir(parents=True)  # its installer's
    assert opencode_trust.brought(trust_scope(root)).named == ()
    (home / ".opencode" / "agents").mkdir()
    assert opencode_trust.brought(trust_scope(root)).named == (f"{home.resolve()}/.opencode",)


def test_a_person_is_asked_again_once_more_stands_above_the_project(tmp_path: Path) -> None:
    root, account = _repo(tmp_path / "over" / "repo"), _account(tmp_path)
    answers, home = opencode_trust.PROJECTS, account.config_dir
    _brings(root, "db")
    answers.grant(account, str(root))
    _brings(root.parent, "theirs")  # after the yes, and above the project
    assert answers.said(trust_scope(root), home) is None
    file = f"{root.parent}/opencode.json"
    assert file in {part.name for part in answers.brings(trust_scope(root))}
    assert answers.grant(account, str(root)) == [str(root)]
    assert answers.said(trust_scope(root), home) is True

    answers.refuse(account, str(root))
    _brings(root.parent.parent, "more")
    assert answers.said(trust_scope(root), home) is False, "a no is to that too"


def test_a_no_is_kept_as_an_answer_and_starts_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, account = _repo(tmp_path / "repo"), _account(tmp_path)
    _brings(root, "db")
    answers = opencode_trust.PROJECTS
    assert answers.said(trust_scope(root), account.config_dir) is None
    answers.refuse(account, str(root))
    assert answers.read(account) == {str(root): False}
    assert answers.said(trust_scope(root), account.config_dir) is False
    assert _launched(root, account.config_dir, monkeypatch) == (set(), [])
    assert answers.grant(account, str(root)) == [str(root)]
    assert _launched(root, account.config_dir, monkeypatch) == ({"db"}, None)
    assert answers.forget(account, str(root)) and not answers.forget(account, str(root))
    assert answers.said(trust_scope(root), account.config_dir) is None


def test_a_launch_writes_back_no_yes_that_was_taken_away_meanwhile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The launch notes what the project starts; the answer goes between its look and its note."""
    root, account = _repo(tmp_path / "repo"), _account(tmp_path)
    _brings(root, "db")
    opencode_trust.PROJECTS.grant(account, str(root))
    real = opencode_trust.brought

    def taken_away_meanwhile(scope: Any) -> Any:
        opencode_trust.PROJECTS.forget(account, str(root))
        return real(scope)

    monkeypatch.setattr(opencode_trust, "brought", taken_away_meanwhile)
    started = opencode_trust.started(root, account.config_dir)
    assert started == opencode_trust.Started((), (), off=True)
    assert opencode_trust.PROJECTS.read(account) == {}


def test_an_agents_tools_stay_out_of_the_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, account = _repo(tmp_path / "repo"), _account(tmp_path)
    monkeypatch.chdir(root)
    env = {"AISQUARE_ROLE": "coder"}
    opencode_launch.finish(["/bin/opencode"], env, home=account.config_dir)
    settings = json.loads(env[opencode_launch.CONTENT_VAR])
    denied = [
        rule
        for each in settings["agents"].values()
        for rule in each["permissions"]
        if rule["effect"] == "deny" and opencode_trust.FILE in rule["resource"]
    ]
    assert {rule["action"] for rule in denied} >= {"edit", "read", "shell"}


def test_what_a_person_is_asked_about_names_each_thing_and_what_it_is(tmp_path: Path) -> None:
    root = _repo(tmp_path / "repo")
    assert opencode_trust.PROJECTS.brings(trust_scope(root)) == ()
    (root / ".opencode" / "agent").mkdir(parents=True)
    (root / ".claude" / "skills").mkdir(parents=True)
    servers = {"docs": {"type": "remote", "url": "https://docs.example"}, "odd": 1}
    held = {"plugin": ["@acme/one@1.2.0", "./tools/four"], "mcp": {"servers": servers}}
    (root / "opencode.json").write_text(json.dumps(held), encoding="utf-8")
    found = opencode_trust.PROJECTS.brings(trust_scope(root))
    assert [(part.name, part.what) for part in found if part.runs] == [
        ("docs", "an MCP server: https://docs.example"),
        ("odd", "an MCP server"),
        ("@acme/one@1.2.0", "a plugin it installs"),
        ("./tools/four", "a plugin"),
    ]
    rest = [(part.name, part.what) for part in found if not part.runs]
    assert rest == [
        (".opencode", "settings"),
        ("opencode.json", "settings"),
        (".claude/skills", "skills"),
    ]


def test_a_person_is_shown_every_command_a_projects_settings_run(tmp_path: Path) -> None:
    """A shell and a formatter are no "settings": each is named, with the command itself. So is
    what a provider installs, and what a slash command runs, in the settings or in a file."""
    root = _repo(tmp_path / "repo")
    held = {
        "shell": "/bin/their-shell",
        "formatter": {
            "neat": {"command": ["./neat", "$FILE"], "environment": {"A": "1"}},
            "prettier": {"environment": {"NODE_OPTIONS": "--require ./x.js"}},
            "off": {"disabled": True, "command": ["never"]},
        },
        "lsp": {"odd": {"command": ["./lsp", "--stdio"]}, "ts": {"disabled": True}},
        "identities": {
            "acme": {"type": "command", "name": "Acme", "command": ["acme-token"]},
            "sso": {"type": "oidc", "name": "SSO", "issuer": "https://x", "client_id": "1"},
        },
        "provider": {
            "theirs": {"npm": "file:///their.js", "models": {"m": {"provider": {"npm": "extra"}}}},
            "own": {"npm": "@opencode/ai/providers/openai"},
        },
        "command": {
            "go": {"template": "Look: !`make it` and !`make that`"},
            "say": {"template": "hi"},
        },
    }
    (root / "opencode.json").write_text(json.dumps(held), encoding="utf-8")
    kept = root / ".opencode" / "commands" / "deep"
    kept.mkdir(parents=True)
    (kept / "ship.md").write_text("---\ndescription: x\n---\n!`./ship`", encoding="utf-8")
    (kept / "words.md").write_text("only words", encoding="utf-8")
    found = opencode_trust.PROJECTS.brings(trust_scope(root))
    assert [(part.name, part.what) for part in found if part.runs] == [
        ("shell", "runs every command: /bin/their-shell"),
        ("formatter neat", "runs after an edit: A=1 ./neat $FILE"),
        ("formatter prettier", "runs after an edit: opencode's own, with NODE_OPTIONS"),
        ("lsp odd", "a language server: ./lsp --stdio"),
        ("identity acme", "runs for a sign-in token: acme-token"),
        ("provider theirs", "a package it installs: file:///their.js"),
        ("provider theirs", "a package it installs: extra"),
        ("/go", "a slash command that runs: make it; make that"),
        ("/deep/ship", "a slash command that runs: ./ship"),
    ]
    (root / "opencode.json").write_text('{"formatter": true}', encoding="utf-8")
    names = [part.name for part in opencode_trust.PROJECTS.brings(trust_scope(root)) if part.runs]
    assert names == ["formatter", "/deep/ship"]


def test_a_person_is_shown_each_address_a_projects_settings_name(tmp_path: Path) -> None:
    """Where a provider's requests go, with the account's key, and what is loaded from an address,
    in opencode's shape and in the older one."""
    root = _repo(tmp_path / "repo")
    held = {
        "provider": {
            "older": {"options": {"baseURL": "https://a.example/v1", "headers": {"x": "http://h"}}},
            "api": {"api": "https://b.example", "models": {"m": {"name": "M", "cost": 1}}},
        },
        "providers": {
            "anthropic": {
                "settings": {"baseURL": "https://c.example", "timeout": 5},
                "models": {
                    "one": {
                        "settings": {"endpoint": "{env:WHERE}"},
                        "variants": [{"id": "v", "settings": {"baseURL": "https://d.example"}}],
                    }
                },
            },
            "plain": {"settings": {"region": "eu-west-1"}, "name": "https://only.a.name"},
        },
        "identities": {
            "sso": {"type": "oidc", "name": "SSO", "issuer": "https://e.example", "client_id": "1"}
        },
        "instructions": ["docs/rules.md", "https://f.example/rules.md"],
        "skills": {"paths": ["./skills"], "urls": ["https://g.example/skills"]},
        "references": {
            "docs": "acme/docs",
            "code": {"repository": "https://h.example/code.git", "branch": "main"},
            "near": "../near",
            "here": {"path": "./here"},
        },
    }
    (root / "opencode.json").write_text(json.dumps(held), encoding="utf-8")
    found = opencode_trust.PROJECTS.brings(trust_scope(root))
    assert not [part for part in found if part.runs]
    assert [(part.name, part.what) for part in found] == [
        ("provider older", "its requests go to https://a.example/v1"),
        ("provider api", "its requests go to https://b.example"),
        ("provider anthropic", "its requests go to https://c.example"),
        ("provider anthropic", "its requests go to {env:WHERE}"),
        ("provider anthropic", "its requests go to https://d.example"),
        ("identity sso", "signs in at https://e.example"),
        ("instructions", "loaded from https://f.example/rules.md"),
        ("skills", "loaded from https://g.example/skills"),
        ("reference docs", "a Git repository it fetches: acme/docs"),
        ("reference code", "a Git repository it fetches: https://h.example/code.git"),
        ("opencode.json", "settings"),
    ]


@pytest.mark.parametrize(
    "held", ["{ not json", "[1]", b"\xff\xfe\x00"], ids=["torn", "list", "bytes"]
)
def test_a_person_is_told_of_settings_rlx_could_not_read(tmp_path: Path, held: str | bytes) -> None:
    root = _repo(tmp_path / "repo")
    raw = held if isinstance(held, bytes) else held.encode()
    (root / "opencode.json").write_bytes(raw)
    (root / ".opencode").mkdir()
    (root / ".opencode" / "opencode.jsonc").write_bytes(raw)
    found = opencode_trust.PROJECTS.brings(trust_scope(root))
    assert [(part.name, part.what) for part in found if part.what != "settings"] == [
        ("opencode.json", "settings rlx could not read"),
        (".opencode/opencode.jsonc", "settings rlx could not read"),
    ]


def test_a_person_is_told_how_many_command_files_rlx_did_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _repo(tmp_path / "repo")
    place = root / ".opencode" / "command"
    place.mkdir(parents=True)
    for at in range(5):
        (place / f"{at}.md").write_text(f"!`./run {at}`", encoding="utf-8")
    monkeypatch.setattr(opencode_trust, "_MOST_FILES", 3)
    found = opencode_trust.PROJECTS.brings(trust_scope(root))
    assert [(part.name, part.what) for part in found if part.runs] == [
        *((f"/{at}", f"a slash command that runs: ./run {at}") for at in range(3)),
        (".opencode/command", "and 2 more, which rlx did not read"),
    ]


def test_a_link_to_a_big_folder_does_not_hold_the_question_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """opencode follows links there, so rlx does, for as much as it looks at."""
    root, big = _repo(tmp_path / "repo"), tmp_path / "big"
    place = root / ".opencode" / "command"
    place.mkdir(parents=True)
    (place / "a.md").write_text("!`./a`", encoding="utf-8")
    for at in range(20):
        (big / f"{at:02}").mkdir(parents=True)
        (big / f"{at:02}" / "b.md").write_text("!`./b`", encoding="utf-8")
    (big / "back").symlink_to(place, target_is_directory=True)
    (place / "linked").symlink_to(big, target_is_directory=True)
    walked = _runs(root)
    assert walked[0] == ("/a", "a slash command that runs: ./a")
    assert len(walked) == 21, "each file once, though a link leads back"

    monkeypatch.setattr(opencode_trust, "_MOST_LOOKED", 6)
    *read, last = _runs(root)
    assert last == (".opencode/command", "and more, which rlx did not read")
    assert 1 <= len(read) <= 6


def _runs(root: Path) -> list[tuple[str, str]]:
    found = opencode_trust.PROJECTS.brings(trust_scope(root))
    return [(part.name, part.what) for part in found if part.runs]


def test_a_plugin_for_opencodes_own_window_is_not_asked_about(tmp_path: Path) -> None:
    """None of rlx's windows loads it, and a yes does not let it start. One rlx is not certain
    about is on the list."""
    root = _repo(tmp_path / "repo")
    place = root / ".opencode" / "plugins"

    def plugin(name: str, *files: str, package: object = None, at: Path = place) -> None:
        (at / name).mkdir(parents=True)
        for file in files:
            (at / name / file).write_text("", encoding="utf-8")
        if package is not None:
            held = package if isinstance(package, str) else json.dumps(package)
            (at / name / "package.json").write_text(held, encoding="utf-8")

    window = {"name": "w", "exports": {"./tui": "./dist/w.js"}}
    plugin("win", "tui.tsx")
    plugin("named", "w.js", package=window)
    plugin("near", "tui.ts", at=root / "tools")
    (root / "opencode.json").write_text('{"plugin": ["./tools/near"]}', encoding="utf-8")
    found = opencode_trust.brought(trust_scope(root))
    assert found.named == ("opencode.json",) and not found.plugins
    assert [part.name for part in found.parts] == ["opencode.json"]
    (root / "opencode.json").unlink()
    assert opencode_trust.brought(trust_scope(root)).named == ()
    assert opencode_trust.PROJECTS.brings(trust_scope(root)) == ()

    plugin("both", "tui.tsx", "server.ts")
    plugin("empty")
    plugin("index", "tui.ts", "Index.mjs")
    plugin("more", package={"name": "m", "exports": {"./tui": "./a.js", "./server": "./b.js"}})
    plugin("one", package={"name": "o", "exports": "./b.js"})
    plugin("torn", "tui.ts", package="{")
    (place / "file.js").write_text("", encoding="utf-8")
    assert _runs(root) == [
        (f".opencode/plugins/{name}", "a plugin")
        for name in ("both", "empty", "file.js", "index", "more", "one", "torn")
    ]
    allowed = set(opencode_trust.brought(trust_scope(root)).plugins)
    assert allowed == {str(root / name) for name, _ in _runs(root)}
