"""A Kimi agent works unattended where the machine can sandbox (task #98, KIMI H3).

On a Kimi Code-backed slot Claude Code's auto mode stalls (its check is Anthropic's server), so
a launch runs in acceptEdits (``claude_modes``). The ``workspace:auto`` intent there is Claude
Code's own Bash sandbox (``claude_sandbox``): its commands run without asking, confined to the
worktree, the git metadata a commit writes and GitHub; rlx's board commands run outside it,
allowed by the slot's own rules. Where the sandbox cannot run, the launch stays in acceptEdits
and says why with the install line, and so does the doctor. Every launch on the slot has auto
mode locked away (``claude_modes.GUARD``). An Anthropic slot's launch is as it was.

The real Claude Code in that sandbox: ``tests/test_claude_native_kimi_fleet.py``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import claude_accounts as core
from aisquare.core import program
from aisquare.core.agent_adapters import claude_modes, claude_provider, claude_sandbox
from aisquare.core.config import REVIEWER_ARGS
from aisquare.models import CheckStatus
from aisquare.services import account_provider, diagnostics
from tests.test_kimi_fleet import (  # noqa: F401 - fixtures, by name
    _kimi,
    _launch,
    _said,
    launched,
)
from tests.test_one_priority_order_across_agents import (  # noqa: F401 - fixture, by name
    _claude,
    machine,
)

MISSING = claude_sandbox.Support(
    False, "bubblewrap and socat are not installed", "sudo apt-get install -y bubblewrap socat"
)


def _tools(*present: str) -> Any:
    return lambda command: f"/usr/bin/{command}" if command in present else None


def _files(**by_path: str) -> Any:
    return lambda path: by_path.get(str(path))


# --- where the sandbox runs --------------------------------------------------------------


@pytest.mark.parametrize(
    ("platform", "present", "kernel", "release", "expected"),
    [
        ("darwin", (), None, None, claude_sandbox.Support(True)),
        ("linux", ("bwrap", "socat"), "6.8.0-generic", None, claude_sandbox.Support(True)),
        (
            "linux",
            ("bwrap", "socat"),
            "6.18.33.2-microsoft-standard-WSL2",
            None,
            claude_sandbox.Support(True),
        ),
        (
            "linux",
            ("bwrap",),
            "6.8.0",
            "ID=ubuntu\nID_LIKE=debian\n",
            claude_sandbox.Support(
                False, "socat is not installed", "sudo apt-get install -y socat"
            ),
        ),
        (
            "linux",
            (),
            "6.8.0",
            'ID="fedora"\n',
            claude_sandbox.Support(
                False,
                "bubblewrap and socat are not installed",
                "sudo dnf install -y bubblewrap socat",
            ),
        ),
        (
            "linux",
            (),
            "6.8.0",
            "ID=endeavouros\nID_LIKE=arch\n",
            claude_sandbox.Support(
                False,
                "bubblewrap and socat are not installed",
                "sudo pacman -S --needed bubblewrap socat",
            ),
        ),
        (
            "linux",
            ("socat",),
            "6.8.0",
            "ID=nixos\n",
            claude_sandbox.Support(
                False,
                "bubblewrap is not installed",
                "install bubblewrap with your package manager",
            ),
        ),
        (
            "linux",
            ("bwrap", "socat"),
            "4.4.0-19041-Microsoft",
            None,
            claude_sandbox.Support(
                False, "WSL 1 has no sandbox for Claude Code", "run rlx in WSL 2"
            ),
        ),
        (
            "win32",
            ("bwrap", "socat"),
            None,
            None,
            claude_sandbox.Support(
                False,
                "Claude Code runs its commands unsandboxed on native Windows",
                "run rlx in WSL 2",
            ),
        ),
    ],
    ids=[
        "macos",
        "linux",
        "wsl2",
        "no-socat",
        "fedora",
        "arch-like",
        "unknown-linux",
        "wsl1",
        "windows",
    ],
)
def test_the_sandbox_runs_where_claude_codes_own_check_would(
    platform: str,
    present: tuple[str, ...],
    kernel: str | None,
    release: str | None,
    expected: claude_sandbox.Support,
) -> None:
    """macOS always (Seatbelt); Linux and WSL 2 with bubblewrap and socat, the line that
    installs what is missing by the distribution's family; never WSL 1 or native Windows.
    bubblewrap is asked to make a sandbox only where it is all that is left to know."""
    read = _files(
        **{
            str(claude_sandbox.KERNEL_RELEASE): kernel or "",
            str(claude_sandbox.OS_RELEASE): release or "",
        }
    )
    asked: list[str] = []

    def makes_one(bwrap: str) -> None:
        asked.append(bwrap)

    found = claude_sandbox.support(
        platform=platform, which=_tools(*present), read=read, probe=makes_one
    )

    assert found == expected
    assert asked == (["/usr/bin/bwrap"] if expected.ok and platform == "linux" else [])


def test_bubblewrap_that_cannot_make_the_sandbox_is_no_sandbox_and_says_why() -> None:
    """Installed is not enough: where bubblewrap cannot make the sandbox, Claude Code would
    still run every command through it, unasked, and each would fail (CI's Ubuntu runner on
    #772). Its own complaint is the reason; there is no line to name as the fix."""
    found = claude_sandbox.support(
        platform="linux",
        which=_tools("bwrap", "socat"),
        read=_files(**{str(claude_sandbox.KERNEL_RELEASE): "6.8.0-1017-azure"}),
        probe=lambda bwrap: "bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted",
    )

    assert found == claude_sandbox.Support(
        False,
        "bubblewrap cannot make a sandbox here: bwrap: loopback: Failed RTM_NEWADDR: "
        "Operation not permitted",
    )


@pytest.mark.parametrize(
    ("restricted", "profile", "fix"),
    [
        (
            "1\n",
            "profile bwrap /usr/bin/bwrap {}",
            "sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 && "
            "sudo apparmor_parser -R /etc/apparmor.d/bwrap-userns-restrict",
        ),
        ("1\n", None, "sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0"),
        (
            "0\n",
            "profile bwrap /usr/bin/bwrap {}",
            "sudo apparmor_parser -R /etc/apparmor.d/bwrap-userns-restrict",
        ),
    ],
    ids=["both", "sysctl-only", "profile-only"],
)
def test_where_ubuntu_restricts_user_namespaces_the_fix_lifts_what_this_machine_has(
    restricted: str, profile: str | None, fix: str
) -> None:
    """CI's ubuntu-latest on #772: bubblewrap made its sandbox, and Claude Code's
    ``apply-seccomp`` inside it could not make its nested user namespace. It took both of
    Ubuntu's switches to run there: the sysctl alone left the nested namespace refused, by
    AppArmor's profile for bubblewrap. The fix names each this machine has on."""
    nested = "write /proc/self/setgroups: Permission denied"
    files = {
        str(claude_sandbox.KERNEL_RELEASE): "6.17.0-1004-azure",
        str(claude_sandbox.USERNS_RESTRICTION): restricted,
    }
    if profile is not None:
        files[str(claude_sandbox.BWRAP_PROFILE)] = profile

    found = claude_sandbox.support(
        platform="linux",
        which=_tools("bwrap", "socat"),
        read=_files(**files),
        probe=lambda _: nested,
    )

    assert found == claude_sandbox.Support(
        False,
        f"bubblewrap cannot make a sandbox here: {nested} (Ubuntu's AppArmor restricts user "
        "namespaces)",
        fix,
    )


@pytest.mark.skipif(os.name == "nt", reason="a stand-in bwrap is a POSIX shell script")
def test_bubblewraps_answer_is_read_from_the_sandbox_it_is_asked_to_make(tmp_path: Path) -> None:
    """``_probe`` runs bubblewrap with :data:`claude_sandbox.PROBE_ARGS`: nothing when it makes
    the sandbox; else its first line, its exit status when it says nothing, and the error
    when it cannot be run at all."""
    seen = tmp_path / "argv"

    def stand_in(name: str, body: str) -> str:
        script = tmp_path / name
        script.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{seen}"\n{body}\n', encoding="utf-8")
        script.chmod(0o755)
        return str(script)

    makes = stand_in("makes", "exit 0")
    assert claude_sandbox._probe(makes) is None
    asked = claude_sandbox.probe_argv(makes)[1:]
    assert seen.read_text(encoding="utf-8") == "".join(f"{word}\n" for word in asked)
    assert asked[: len(claude_sandbox.PROBE_ARGS)] == list(claude_sandbox.PROBE_ARGS)
    assert asked[-4:] == [sys.executable, "-I", "-c", claude_sandbox.NESTED_USERNS]
    refuses = stand_in("refuses", "echo 'bwrap: setting up uid map: Permission denied' >&2\nexit 1")
    assert claude_sandbox._probe(refuses) == "bwrap: setting up uid map: Permission denied"
    assert claude_sandbox._probe(stand_in("quiet", "exit 3")) == "it exited 3"
    gone = claude_sandbox._probe(str(tmp_path / "no-such-bwrap"))
    assert gone is not None and "no-such-bwrap" in gone


# --- what a sandboxed command may write -------------------------------------------------


def _git(*args: str, cwd: Path) -> str:
    done = subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


@pytest.fixture
def worktree(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A repository with one commit, and a linked worktree on ``fleet/codename/task``, as the
    fleet makes one: ``(repository, worktree, its git directory)``."""
    repo = (tmp_path / "repo").resolve()
    repo.mkdir()
    _git("init", "-q", "-b", "main", cwd=repo)
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    _git("add", "a.txt", cwd=repo)
    _git("commit", "-qm", "a", cwd=repo)
    tree = (tmp_path / "wt").resolve()
    _git("worktree", "add", "-q", "-b", "fleet/codename/task", str(tree), cwd=repo)
    return repo, tree, Path(_git("rev-parse", "--path-format=absolute", "--git-dir", cwd=tree))


def test_a_linked_worktree_may_write_what_a_commit_writes_and_not_what_chooses_what_git_runs(
    worktree: tuple[Path, Path, Path],
) -> None:
    """The object store, its own git directory, and its branch's ref and reflog directories;
    never the repository's config or hooks (not named), nor its pointers and own config."""
    repo, tree, own = worktree
    common = repo / ".git"

    allow, deny = claude_sandbox.writes(tree)

    assert allow == [
        str(common / "objects"),
        str(own),
        str(common / "refs" / "heads" / "fleet" / "codename"),
        str(common / "logs" / "refs" / "heads" / "fleet" / "codename"),
    ]
    assert deny == [str(own / "commondir"), str(own / "gitdir"), str(own / "config.worktree")]
    assert not any(
        path in (str(common), str(common / "config"), str(common / "hooks")) for path in allow
    )


def test_a_main_checkout_a_detached_head_and_no_repository_add_only_what_they_need(
    worktree: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    """A main checkout's git directory is in its tree, which Claude Code's own grant covers
    (and keeps its hooks and config from); a detached worktree moves no branch; outside a
    repository there is nothing to add."""
    repo, tree, own = worktree
    assert claude_sandbox.writes(repo) == ([], [])
    _git("checkout", "-q", "--detach", cwd=tree)
    allow, _ = claude_sandbox.writes(tree)
    assert allow == [str(repo / ".git" / "objects"), str(own)]
    loose = tmp_path / "loose"
    loose.mkdir()
    assert claude_sandbox.writes(loose) == ([], [])


def test_a_branch_directory_that_is_not_there_is_not_named(
    worktree: tuple[Path, Path, Path],
) -> None:
    """Claude Code ignores a path that does not exist (on Linux), so naming one grants nothing
    and says something false: a branch whose refs are packed commits by asking instead."""
    repo, tree, own = worktree
    _git("pack-refs", "--all", cwd=repo)  # its loose ref, and the directory, pruned
    gone = repo / ".git" / "refs" / "heads" / "fleet" / "codename"
    assert not gone.exists()

    allow, _ = claude_sandbox.writes(tree)

    assert str(gone) not in allow and str(own) in allow


def test_where_git_cannot_answer_the_sandbox_is_given_its_tree_and_nothing_more(
    tmp_path: Path,
) -> None:
    """Outside a repository, or where git cannot run there at all, no git path is named and the
    layer is the sandbox with Claude Code's own grant alone; a file that cannot be read is
    read as nothing, so the machine is judged on what it does have."""
    loose = tmp_path / "loose"
    loose.mkdir()

    assert claude_sandbox.writes(tmp_path / "gone") == ([], [])
    layer = claude_sandbox.settings(loose)
    assert "filesystem" not in layer["sandbox"] and layer["sandbox"]["enabled"] is True
    assert claude_sandbox._read(tmp_path / "gone") is None
    (loose / "release").write_text("ID=debian\n", encoding="utf-8")
    assert claude_sandbox._read(loose / "release") == "ID=debian\n"


def test_the_commands_left_out_of_the_sandbox_are_exactly_those_the_slots_rules_allow() -> None:
    """Each of H1's board rules (``Bash(<word> <command>:*)``) has its two patterns, and no
    pattern exists without a rule: a command run outside the sandbox that no rule allowed would
    ask, and a rule with no pattern would leave a board call failing on the store inside it."""
    rules = claude_provider.board_rules()
    patterns = claude_sandbox.excluded_commands()

    stems = [rule.removeprefix("Bash(").removesuffix(":*)") for rule in rules]
    assert patterns == [form for stem in stems for form in (stem, f"{stem} *")]
    assert {stem.split()[0] for stem in stems} == set(program.PRINTED)


# --- one --settings, merged -------------------------------------------------------------


def test_the_layer_is_merged_into_the_one_settings_claude_code_reads(tmp_path: Path) -> None:
    """Claude Code reads the last ``--settings`` (a second replaces the first, measured on
    2.1.335), so the layer joins it: inline, ``=``-joined, or a file read and passed inline;
    lists gain what the layer adds, other values are the layer's. None is added after a ``--``,
    and a file that holds no object is not replaced: the caller says so."""
    layer = {"permissions": {"disableAutoMode": "disable", "allow": ["Bash(b)"]}}

    assert claude_modes.with_settings(["claude", "--", "--settings", "{}"], layer) == [
        "claude",
        "--settings",
        json.dumps(layer),
        "--",
        "--settings",
        "{}",
    ]
    inline = [
        "claude",
        "--settings",
        '{"x": 1}',
        "--settings",
        '{"permissions": {"allow": ["Bash(a)"], "disableAutoMode": "x"}}',
    ]
    out = claude_modes.with_settings(inline, layer)
    assert out is not None and out[:3] == inline[:3]
    assert json.loads(out[4]) == {
        "permissions": {"allow": ["Bash(a)", "Bash(b)"], "disableAutoMode": "disable"}
    }
    joined = claude_modes.with_settings(["claude", '--settings={"y": [1]}'], {"y": [1, 2]})
    assert joined == ["claude", '--settings={"y": [1, 2]}']
    file = tmp_path / "s.json"
    file.write_text('{"z": {"k": true}}', encoding="utf-8")
    from_file = claude_modes.with_settings(["claude", "--settings", str(file)], layer)
    assert from_file is not None and json.loads(from_file[2]) == {"z": {"k": True}, **layer}
    file.write_text("[1]", encoding="utf-8")
    assert claude_modes.with_settings(["claude", "--settings", str(file)], layer) is None
    assert (
        claude_modes.with_settings(["claude", "--settings", str(tmp_path / "gone")], layer) is None
    )


# --- the launch -------------------------------------------------------------------------


def _settings_of(argv: list[str]) -> dict[str, Any]:
    """The one ``--settings`` a launch passes, parsed."""
    values = [argv[at + 1] for at, word in enumerate(argv) if word == "--settings"]
    assert len(values) == 1, argv
    found = json.loads(values[0])
    assert isinstance(found, dict)
    return found


def _sandbox_here(monkeypatch: pytest.MonkeyPatch, answer: claude_sandbox.Support) -> None:
    monkeypatch.setattr(claude_sandbox, "support", lambda: answer)


def test_a_kimi_coder_in_its_worktree_runs_its_shell_commands_in_claude_codes_sandbox(
    launched: Mock,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    worktree: tuple[Path, Path, Path],
) -> None:
    """``workspace:auto`` on a Kimi slot, where the machine can sandbox: acceptEdits, auto
    mode locked away, and the sandbox, in the one ``--settings`` the launch passes (rlx's own
    keys kept in it): auto-allow on, the board commands outside it, GitHub's hosts, the
    worktree's git paths. One dim line says so."""
    _sandbox_here(monkeypatch, claude_sandbox.Support(True))
    kimi = _kimi(_claude("kimi@example.com"))
    _, tree, own = worktree
    monkeypatch.chdir(tree)

    result = _launch(kimi)

    assert result.exit_code == 0, _said(result)
    argv = launched.call_args.args[1]
    assert argv[argv.index("--permission-mode") + 1] == "acceptEdits"
    settings = _settings_of(argv)
    assert settings["skillListingMaxDescChars"] == 1, "rlx's own key, kept in the one settings"
    assert settings["permissions"] == {"disableAutoMode": "disable"}
    sandbox = settings["sandbox"]
    assert sandbox["enabled"] is True and sandbox["autoAllowBashIfSandboxed"] is True
    assert "failIfUnavailable" not in sandbox and "allowUnsandboxedCommands" not in sandbox
    assert sandbox["excludedCommands"] == claude_sandbox.excluded_commands()
    assert sandbox["network"] == {"allowedDomains": ["github.com", "api.github.com"]}
    assert sandbox["filesystem"]["allowWrite"] == claude_sandbox.writes(tree)[0]
    assert str(own) in sandbox["filesystem"]["allowWrite"]
    assert (
        "launching in acceptEdits mode instead, its shell commands in Claude Code's sandbox: "
        "they run without asking, confined to this worktree"
    ) in " ".join(_said(result).split())


def test_where_the_sandbox_cannot_run_the_launch_stays_in_accept_edits_and_says_how_to_get_it(
    launched: Mock,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    worktree: tuple[Path, Path, Path],
) -> None:
    _sandbox_here(monkeypatch, MISSING)
    kimi = _kimi(_claude("kimi@example.com"))
    monkeypatch.chdir(worktree[1])

    result = _launch(kimi)

    assert result.exit_code == 0, _said(result)
    argv = launched.call_args.args[1]
    assert argv[argv.index("--permission-mode") + 1] == "acceptEdits"
    settings = _settings_of(argv)
    assert "sandbox" not in settings and settings["permissions"] == {"disableAutoMode": "disable"}
    said = " ".join(_said(result).split())
    assert (
        "launching in acceptEdits mode instead; Claude Code's sandbox cannot run here (bubblewrap "
        "and socat are not installed: sudo apt-get install -y bubblewrap socat), so a command no "
        "rule allows asks"
    ) in said
    assert str(result.output).count("Claude Code's sandbox") == 1, "one line"


def test_the_launchs_install_line_is_shell_advice() -> None:
    """The note's command is a shell's: with asq up it says why, and names nothing to type."""
    routed = Mock(spec=account_provider.Routed)
    routed.where.return_value = "account 8 runs on Kimi Code (api.kimi.ai)"
    missing = claude_sandbox.Support(
        False, "socat is not installed", "sudo apt-get install -y socat"
    )

    at_a_shell = account_provider.auto_mode_note(routed, missing)
    program.enter_app()
    try:
        in_asq = account_provider.auto_mode_note(routed, missing)
    finally:
        program.leave_app()

    assert "(socat is not installed: sudo apt-get install -y socat)" in at_a_shell
    assert "(socat is not installed)" in in_asq and "sudo" not in in_asq


def test_only_workspace_auto_is_sandboxed_a_named_mode_and_the_reviewers_seat_are_not(
    launched: Mock,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    worktree: tuple[Path, Path, Path],
) -> None:
    """A mode named on the line is the person's: kept, unsandboxed, auto still locked away. The
    reviewer's read-only seat would be given the worktree to write by the sandbox: it keeps
    acceptEdits and its denial of the editing tools."""
    _sandbox_here(monkeypatch, claude_sandbox.Support(True))
    kimi = _kimi(_claude("kimi@example.com"))
    monkeypatch.chdir(worktree[1])

    named = _launch(kimi, "--", "--permission-mode", "plan")
    named_argv = launched.call_args.args[1]
    reviewer = CliRunner().invoke(app, ["launch", "reviewer", "--account", str(kimi.slot)])
    reviewer_argv = launched.call_args.args[1]

    assert named.exit_code == 0 and reviewer.exit_code == 0, _said(named) + _said(reviewer)
    assert named_argv[named_argv.index("--permission-mode") + 1] == "plan"
    assert "sandbox" not in _settings_of(named_argv)
    assert _settings_of(named_argv)["permissions"] == {"disableAutoMode": "disable"}
    assert "sandbox" not in _settings_of(reviewer_argv)
    assert reviewer_argv[reviewer_argv.index("--permission-mode") + 1] == "acceptEdits"
    assert claude_modes.read_only(reviewer_argv) and not claude_modes.read_only(named_argv)
    assert claude_modes.read_only(["claude", *REVIEWER_ARGS])
    assert claude_modes.read_only(["claude", "--disallowed-tools", "Write,Edit"])
    assert not claude_modes.read_only(
        ["claude", "--disallowedTools=Edit", "--", "--disallowedTools=Write"]
    )


def test_an_anthropic_slots_launch_is_as_it_was(
    launched: Mock,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    worktree: tuple[Path, Path, Path],
) -> None:
    """No sandbox, no lock on auto mode, the role's own auto mode: the machine's sandbox
    changes nothing for an account of Anthropic's."""
    _sandbox_here(monkeypatch, claude_sandbox.Support(True))
    anthropic = _claude("anthropic@example.com")
    monkeypatch.chdir(worktree[1])

    result = _launch(anthropic)

    assert result.exit_code == 0, _said(result)
    argv = launched.call_args.args[1]
    assert "--permission-mode" not in argv
    settings = _settings_of(argv)
    assert settings == {"skillListingMaxDescChars": 1}
    assert "sandbox" not in _said(result)


def test_a_settings_file_rlx_cannot_merge_into_is_kept_and_said(
    machine: Path,  # noqa: F811
    tmp_path: Path,
) -> None:
    routed = account_provider.of_account(_kimi(core.create_account()))
    odd = tmp_path / "odd.json"
    odd.write_text("[]", encoding="utf-8")
    argv = ["claude", "--settings", str(odd)]

    out, note = account_provider.off_server_checks(argv, routed, cwd=tmp_path)

    assert out == ["claude", "--permission-mode", "acceptEdits", "--settings", str(odd)]
    assert note is not None and "holds no JSON object rlx can add to" in note


# --- the doctor -------------------------------------------------------------------------


def test_the_doctor_says_whether_kimi_agents_run_sandboxed_only_where_there_is_a_kimi_slot(
    machine: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _claude("anthropic@example.com")
    _sandbox_here(monkeypatch, MISSING)
    assert diagnostics._check_kimi_sandbox() is None

    _kimi(_claude("kimi@example.com"))
    warned = diagnostics._check_kimi_sandbox()
    refused = "bubblewrap cannot make a sandbox here: bwrap: setting up uid map: Permission denied"
    _sandbox_here(monkeypatch, claude_sandbox.Support(False, refused))
    unmade = diagnostics._check_kimi_sandbox()
    _sandbox_here(monkeypatch, claude_sandbox.Support(True))
    fine = diagnostics._check_kimi_sandbox()

    assert warned is not None and warned.status is CheckStatus.warn
    assert warned.fix == "sudo apt-get install -y bubblewrap socat"
    assert "bubblewrap and socat are not installed" in warned.detail
    assert unmade is not None and unmade.status is CheckStatus.warn
    assert refused in unmade.detail and unmade.fix is None
    assert fine is not None and fine.status is CheckStatus.ok
    assert "confined to its worktree" in fine.detail
