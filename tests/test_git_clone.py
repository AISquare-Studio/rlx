"""``services.git_clone``: the clone behind the sidebar's + ▸ *Clone from GitHub* (#95, the
owner's sandbox feedback F on 0.10.2).

Every clone here is real git cloning a LOCAL bare repository: no network and no GitHub. An
attempt's ``url`` is that repository's path, and the two attempts stand in for SSH and HTTPS.
A repository holding a path no checkout writes (``.git``) fails after git has made the folder
and fetched into it, as a dropped connection can: the partial folder. The SSH attempts run git
against a stand-in ssh (:func:`stand_in_ssh`), a script that writes down its arguments and
refuses, at a host that is never resolved; held, it is a connection that hangs, for a cancel.
git runs as rlx runs every git (``core.workspace.git_argv``): no hook of anyone's runs.

What git says differs by its version and platform (a missing repository "does not exist" on
macOS's git, "Could not read from remote repository." on Windows' 2.56), so these tests read
what rlx does with git's words, not the words.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest

from aisquare.core.spawn import git_env
from aisquare.services import git_clone
from aisquare.services.git_clone import (
    Attempt,
    CloneOutcome,
    CloneRefused,
    Cloning,
    Repo,
    clone_env,
    parse_repo,
)

GIT = shutil.which("git")
pytestmark = pytest.mark.skipif(GIT is None, reason="git is not installed")


# --- local bare repositories, and a stand-in ssh -----------------------------------------


def _git(*args: str, cwd: Path | None = None, given: str | None = None) -> str:
    """git for building the fixtures: no background maintenance (it outlives a commit)."""
    assert GIT is not None
    done = subprocess.run(
        [
            GIT,
            "-c",
            "gc.auto=0",
            "-c",
            "maintenance.auto=false",
            "-c",
            "user.name=rlx tests",
            "-c",
            "user.email=tests@example.com",
            "-c",
            "init.defaultBranch=main",
            *args,
        ],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        input=given,
        env=git_env(),
    )
    return done.stdout.strip()


def bare_repo(tmp_path: Path, name: str, files: Mapping[str, str]) -> Path:
    """A bare repository ``<name>.git`` under ``tmp_path`` whose one commit holds ``files``."""
    work = tmp_path / f"{name}-work"
    _git("init", "-q", str(work))
    for relative, text in files.items():
        (work / relative).write_text(text, encoding="utf-8")
    _git("add", ".", cwd=work)
    _git("commit", "-q", "-m", "one", cwd=work)
    bare = tmp_path / f"{name}.git"
    _git("clone", "-q", "--bare", str(work), str(bare))
    return bare


def with_config(env: Mapping[str, str], *pairs: tuple[str, str]) -> dict[str, str]:
    """``env`` with git config ``pairs`` added through ``GIT_CONFIG_*`` (after any it has)."""
    out = dict(env)
    count = int(out.get("GIT_CONFIG_COUNT") or 0)
    for key, value in pairs:
        out[f"GIT_CONFIG_KEY_{count}"] = key
        out[f"GIT_CONFIG_VALUE_{count}"] = value
        count += 1
    out["GIT_CONFIG_COUNT"] = str(count)
    return out


def unreadable_repo(tmp_path: Path, name: str) -> Path:
    """A bare repository ``<name>.git`` whose commit holds a file named ``.git``, which no
    checkout writes: its clone fetches, then fails, leaving the folder it made."""
    bare = tmp_path / f"{name}.git"
    _git("init", "-q", "--bare", str(bare))
    blob = _git("hash-object", "-w", "--stdin", cwd=bare, given="partial\n")
    tree = _git("mktree", cwd=bare, given=f"100644 blob {blob}\t.git\n100644 blob {blob}\ta.txt\n")
    commit = _git("commit-tree", tree, "-m", "one", cwd=bare)
    _git("update-ref", "refs/heads/main", commit, cwd=bare)
    _git("symbolic-ref", "HEAD", "refs/heads/main", cwd=bare)
    return bare


@dataclass(frozen=True)
class StandInSsh:
    """:func:`stand_in_ssh`: its command line, where it writes each run's arguments, and (held)
    the file it makes as it starts and the one it waits for."""

    command: str
    record: Path
    started: Path
    release: Path

    def env(self, *, hold: bool = False, stubborn: bool = False) -> dict[str, str]:
        """What the stand-in reads: where to write, (``hold``) to wait for :attr:`release`, and
        (``stubborn``) to ignore SIGTERM while it waits, holding git's stderr open."""
        names = {"RLX_TEST_SSH_ARGS": str(self.record)}
        if hold:
            names |= {
                "RLX_TEST_SSH_STARTED": str(self.started),
                "RLX_TEST_SSH_RELEASE": str(self.release),
            }
        if stubborn:
            names["RLX_TEST_SSH_STUBBORN"] = "1"
        return names

    def runs(self) -> list[list[str]]:
        if not self.record.exists():
            return []
        return [json.loads(line) for line in self.record.read_text(encoding="utf-8").splitlines()]


def stand_in_ssh(tmp_path: Path) -> StandInSsh:
    """An ssh for git to start (as ``GIT_SSH_COMMAND``'s program): it writes its arguments down,
    then refuses as ssh does (255). Held, it first makes a file and waits for another: a
    connection that hangs. It never touches the network.

    git first asks it ``-G`` (which kind of ssh it is), with its output thrown away; that
    answers at once, as OpenSSH's does, so a hold is the connection itself, whose stderr is
    git's: the pipe rlx reads."""
    script = tmp_path / "stand_in_ssh.py"
    script.write_text(
        "import json, os, signal, sys, time\n"
        "if os.environ.get('RLX_TEST_SSH_STUBBORN'):\n"
        "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "with open(os.environ['RLX_TEST_SSH_ARGS'], 'a', encoding='utf-8') as out:\n"
        "    out.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "if '-G' in sys.argv[1:]:\n"
        "    sys.exit(0)\n"
        "started = os.environ.get('RLX_TEST_SSH_STARTED')\n"
        "if started:\n"
        "    open(started, 'w').close()\n"
        "    deadline = time.monotonic() + 120  # never longer than a run\n"
        "    while not os.path.exists(os.environ['RLX_TEST_SSH_RELEASE']):\n"
        "        if time.monotonic() > deadline:\n"
        "            break\n"
        "        time.sleep(0.05)\n"
        "sys.exit(255)\n",
        encoding="utf-8",
    )
    command = f'"{Path(sys.executable).as_posix()}" "{script.as_posix()}"'
    return StandInSsh(
        command, tmp_path / "ssh-args.jsonl", tmp_path / "ssh-started", tmp_path / "ssh-release"
    )


def wait_for(done: Callable[[], object], what: str, timeout: float = 30.0) -> None:
    """A bounded poll on ``done`` itself; fails naming ``what`` when it never holds."""
    deadline = time.monotonic() + timeout
    while not done():
        if time.monotonic() > deadline:
            pytest.fail(f"never: {what}")
        time.sleep(0.02)


def clone(
    target: Path, tried: Sequence[Attempt], env: Mapping[str, str] | None = None
) -> tuple[CloneOutcome, list[str]]:
    said: list[str] = []
    outcome = Cloning(target, tried, say=said.append, env=env or clone_env()).run()
    return outcome, said


# --- what is pasted ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("pasted", "repo"),
    [
        ("octo/hello", Repo("octo", "hello")),
        ("  octo/hello.git  ", Repo("octo", "hello")),
        ("github.com/octo/hello", Repo("octo", "hello")),
        ("https://github.com/octo/hello", Repo("octo", "hello")),
        ("https://github.com/octo/hello.git", Repo("octo", "hello")),
        ("https://github.com/octo/hello/tree/main/src", Repo("octo", "hello")),
        ("http://GitHub.com/octo/hello/", Repo("octo", "hello")),
        ("git@github.com:octo/hello.git", Repo("octo", "hello")),
        ("git@github.com:octo/hello", Repo("octo", "hello")),
        ("ssh://git@github.com/octo/hello.git", Repo("octo", "hello")),
        ("https://ghe.example.com/team/tool.git", Repo("team", "tool", "ghe.example.com")),
        ("octo/my_repo.v2", Repo("octo", "my_repo.v2")),
        ("git@gitlab.com:acme/widget.git", Repo("acme", "widget", "gitlab.com")),
    ],
)
def test_a_paste_is_read_as_its_repository(pasted: str, repo: Repo) -> None:
    assert parse_repo(pasted) == repo


@pytest.mark.parametrize(
    "pasted",
    [
        "",
        "hello",
        "octo/",
        "octo hello/x",
        "-upload-pack=touch/x",
        "octo/-x",
        "../etc",
        "octo/..",
        "octo/.git",
        "ftp://github.com/octo/hello",
        "file:///tmp/octo/hello",
        "ext::sh -c touch% /tmp/x",
        "https://github.com/octo",
        "https://github.com:8443/octo/hello",
        "git@github.com:octo",
        "https://exa_mple.com/octo/hello",
    ],
)
def test_anything_else_is_refused_in_plain_words(pasted: str) -> None:
    with pytest.raises(CloneRefused) as refused:
        parse_repo(pasted)
    assert str(refused.value) == git_clone.PASTE_HINT


def test_the_one_tip_fits_the_host_and_names_no_command() -> None:
    """Another host's link is cloned too (GitLab, a GitHub Enterprise host), so the tip names
    the host the clone was from, never GitHub for another's; and no command (R13)."""
    on_github = git_clone.tip(Repo("octo", "hello").host)
    on_gitlab = git_clone.tip(parse_repo("git@gitlab.com:acme/widget.git").host)

    assert on_github == (
        "Tip: add an SSH key to your account on GitHub, or sign in to GitHub with its CLI."
    )
    assert on_gitlab == (
        "Tip: add an SSH key to your account on gitlab.com, or sign in to gitlab.com with its CLI."
    )
    for said in (on_github, on_gitlab):
        for command in ("gh ", "git ", "glab", "ssh-keygen", "ssh-add", "auth login", "`"):
            assert command not in said, command


def test_ssh_is_tried_first_then_https() -> None:
    tried = git_clone.attempts(Repo("octo", "hello"))
    assert tried == [
        Attempt("SSH", "git@github.com:octo/hello.git"),
        Attempt("HTTPS", "https://github.com/octo/hello.git"),
    ]


def test_the_target_is_the_repositorys_name_in_the_folder_picked(tmp_path: Path) -> None:
    assert git_clone.target_folder(tmp_path, Repo("octo", "hello")) == tmp_path / "hello"


def test_a_non_empty_target_is_refused_and_an_empty_one_is_not(tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()
    (tmp_path / "full").mkdir()
    (tmp_path / "full" / "notes.txt").write_text("mine", encoding="utf-8")
    (tmp_path / "a-file").write_text("", encoding="utf-8")

    assert git_clone.target_refusal(tmp_path / "new") is None
    assert git_clone.target_refusal(tmp_path / "empty") is None
    full = git_clone.target_refusal(tmp_path / "full")
    assert full == f"{tmp_path / 'full'} already exists and is not empty: pick another folder"
    assert "is not a folder" in str(git_clone.target_refusal(tmp_path / "a-file"))
    assert git_clone.target_refusal(tmp_path / "nowhere" / "new") == (
        f"{tmp_path / 'nowhere'} is not a folder"
    )


# --- never a prompt, never a loosened check ---------------------------------------------------


def test_the_environment_asks_nothing_and_keeps_host_key_checking() -> None:
    env = clone_env(
        {
            "PATH": os.environ.get("PATH", ""),
            "GIT_ASKPASS": "/Applications/Some.app/askpass",
            "SSH_ASKPASS": "/usr/libexec/ssh-askpass",
            "GIT_DIR": "/elsewhere/.git",
        },
        ssh_command="ssh -i ~/.ssh/work",
    )

    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_ASKPASS"] == "", "set and empty: git asks no askpass program"
    assert env["SSH_ASKPASS_REQUIRE"] == "never"
    assert env["GCM_INTERACTIVE"] == "never"
    assert "GIT_DIR" not in env
    assert env["GIT_SSH_COMMAND"] == "ssh -i ~/.ssh/work -o BatchMode=yes -o ConnectTimeout=15"
    for loosened in ("StrictHostKeyChecking", "UserKnownHostsFile", "GlobalKnownHostsFile"):
        assert loosened not in env["GIT_SSH_COMMAND"]


def test_the_persons_own_ssh_command_is_kept(tmp_path: Path) -> None:
    # The test's own home (conftest's), and no system config: only what each case sets.
    base = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_SSH", "GIT_CONFIG"))}
    base |= {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    named = base | {"GIT_SSH_COMMAND": "ssh -F ~/.ssh/cfg"}
    configured = with_config(base, ("core.sshCommand", "ssh -i ~/.ssh/work"))

    assert git_clone.own_ssh_command(tmp_path, named) == "ssh -F ~/.ssh/cfg"
    assert git_clone.own_ssh_command(tmp_path, configured) == "ssh -i ~/.ssh/work"
    assert git_clone.own_ssh_command(tmp_path, base) == "ssh"


def test_ssh_runs_in_batch_mode_and_its_failure_falls_back_to_https(tmp_path: Path) -> None:
    """git against a stand-in ssh (no host is ever resolved): every ssh git starts has
    BatchMode=yes after the person's command and nothing that loosens host-key checking; its
    refusal falls back to the HTTPS attempt (here the local bare repository)."""
    bare = bare_repo(tmp_path, "https-side", {"README.md": "over https\n"})
    ssh = stand_in_ssh(tmp_path)
    env = clone_env(ssh_command=ssh.command) | ssh.env()
    target = tmp_path / "out" / "hello"
    target.parent.mkdir()

    outcome, said = clone(
        target,
        [Attempt("SSH", "git@example.invalid:octo/hello.git"), Attempt("HTTPS", str(bare))],
        env,
    )

    started = ssh.runs()
    assert started, "git never started the ssh it was given"
    for argv in started:
        assert argv[:4] == ["-o", "BatchMode=yes", "-o", "ConnectTimeout=15"], argv
        assert not any("StrictHostKeyChecking" in arg or "KnownHostsFile" in arg for arg in argv)
    assert outcome.ok and outcome.way == "HTTPS", outcome
    assert (target / "README.md").read_text(encoding="utf-8") == "over https\n"
    assert said[0] == "Trying SSH: git@example.invalid:octo/hello.git"
    assert f"SSH did not work; trying HTTPS: {bare}" in said


# --- the clone --------------------------------------------------------------------------------


def test_the_first_way_that_works_clones_and_no_other_is_tried(tmp_path: Path) -> None:
    bare = bare_repo(tmp_path, "ssh-side", {"README.md": "over ssh\n"})
    target = tmp_path / "hello"

    outcome, said = clone(target, [Attempt("SSH", str(bare)), Attempt("HTTPS", "unused")])

    assert outcome == CloneOutcome(target, way="SSH")
    assert (target / "README.md").read_text(encoding="utf-8") == "over ssh\n"
    assert said[0] == f"Trying SSH: {bare}" and said[-1] == f"Cloned into {target}"
    assert not any("HTTPS" in line for line in said)


def test_an_ssh_attempts_partial_folder_is_removed_before_https(tmp_path: Path) -> None:
    """The SSH attempt fails after git made the folder and fetched into it (its checkout
    refuses a path); that folder is removed, and HTTPS then clones into a clean one. git's
    advice on the failure ("retry with 'git restore …'") is not passed on: the app names no
    command (R13)."""
    ssh_side = unreadable_repo(tmp_path, "ssh-side")
    https_side = bare_repo(tmp_path, "https-side", {"from-https.txt": "whole\n"})
    target = tmp_path / "hello"

    outcome, said = clone(
        target, [Attempt("SSH", str(ssh_side)), Attempt("HTTPS", str(https_side))]
    )

    assert any("checkout failed" in line for line in said), "SSH left a partial folder"
    assert outcome.ok and outcome.way == "HTTPS", outcome
    assert outcome.failures == (("SSH", "fatal: unable to checkout working tree"),)
    assert sorted(path.name for path in target.iterdir()) == [".git", "from-https.txt"]
    assert f"SSH did not work; trying HTTPS: {https_side}" in said
    assert not [line for line in said if "'git " in line or line.startswith("hint:")], said


def test_both_ways_failing_leaves_nothing_and_says_what_git_said(tmp_path: Path) -> None:
    """Each failure keeps git's own last ``fatal:`` line, which the log heard too: whatever
    this git's words for a missing repository are."""
    target = tmp_path / "hello"

    outcome, said = clone(
        target,
        [Attempt("SSH", str(tmp_path / "no-ssh.git")), Attempt("HTTPS", str(tmp_path / "no.git"))],
    )

    assert not outcome.ok and not outcome.cancelled
    assert outcome.exhausted
    assert outcome.error == "Could not clone it over SSH or HTTPS."
    assert [way for way, _ in outcome.failures] == ["SSH", "HTTPS"]
    for _, last in outcome.failures:
        assert last.startswith("fatal: ") and len(last) > len("fatal: "), outcome.failures
        assert last in said, (last, said)
    assert said.index(outcome.failures[0][1]) < said.index(
        f"SSH did not work; trying HTTPS: {tmp_path / 'no.git'}"
    ), "SSH's reason is its own, heard before HTTPS was tried"
    assert not target.exists(), "no partial folder is left"


def test_a_folder_the_person_made_empty_stays_empty_after_both_fail(tmp_path: Path) -> None:
    broken = unreadable_repo(tmp_path, "ssh-side")
    target = tmp_path / "hello"
    target.mkdir()

    outcome, said = clone(target, [Attempt("SSH", str(broken)), Attempt("HTTPS", str(broken))])

    assert outcome.exhausted
    assert sum("checkout failed" in line for line in said) == 2, "each left a partial folder"
    assert target.is_dir() and list(target.iterdir()) == [], "kept, and emptied again"


def test_a_non_empty_target_is_refused_before_git_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "hello"
    target.mkdir()
    (target / "mine.txt").write_text("keep me", encoding="utf-8")
    started: list[Sequence[str]] = []

    def start(argv: Sequence[str], *args: object) -> subprocess.Popen[bytes]:
        started.append(argv)
        raise AssertionError("git ran for a refused target")

    monkeypatch.setattr(git_clone, "_start", start)

    outcome, said = clone(target, [Attempt("SSH", "x"), Attempt("HTTPS", "y")])

    assert outcome.error == f"{target} already exists and is not empty: pick another folder"
    assert started == [] and said == []
    assert (target / "mine.txt").read_text(encoding="utf-8") == "keep me"


def test_no_git_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def start(argv: Sequence[str], *args: object) -> subprocess.Popen[bytes]:
        raise FileNotFoundError(2, "No such file or directory", argv[0])

    monkeypatch.setattr(git_clone, "_start", start)

    outcome, said = clone(tmp_path / "hello", [Attempt("SSH", "x"), Attempt("HTTPS", "y")])

    assert outcome.error == git_clone.NO_GIT and not outcome.exhausted
    assert said == ["Trying SSH: x"], "and HTTPS is not tried with no git to try it"


def test_progress_is_heard_as_git_redraws_it(tmp_path: Path) -> None:
    bare = bare_repo(tmp_path, "ssh-side", {"README.md": "hi\n"})
    progress: list[str] = []
    said: list[str] = []

    outcome = Cloning(
        tmp_path / "hello",
        [Attempt("SSH", bare.as_uri())],  # file://: git's own transport, which reports progress
        say=said.append,
        progress=progress.append,
        env=clone_env(),
    ).run()

    assert outcome.ok
    assert any("objects" in text for text in progress + said), (progress, said)


def test_a_listener_that_raises_stops_neither_the_clone_nor_its_clean_up(tmp_path: Path) -> None:
    """The app's listeners raise once it has quit (no loop to call on, its widgets gone): the
    clone goes on, removes SSH's partial folder, and HTTPS still clones into a clean one."""
    ssh_side = unreadable_repo(tmp_path, "ssh-side")
    https_side = bare_repo(tmp_path, "https-side", {"from-https.txt": "whole\n"})
    target = tmp_path / "hello"
    heard: list[str] = []

    def gone(text: str) -> None:
        heard.append(text)
        raise RuntimeError("App is not running")

    outcome = Cloning(
        target,
        [Attempt("SSH", str(ssh_side)), Attempt("HTTPS", str(https_side))],
        say=gone,
        progress=gone,
        env=clone_env(),
    ).run()

    assert outcome.ok and outcome.way == "HTTPS", outcome
    assert sorted(path.name for path in target.iterdir()) == [".git", "from-https.txt"]
    assert heard == [f"Trying SSH: {ssh_side}"], "told once, then never again"


def test_the_segments_split_progress_from_lines() -> None:
    import io

    stream = io.BytesIO(b"Cloning into 'x'...\nReceiving: 10%\rReceiving: 100%, done.\nhint: no\n")

    assert list(git_clone._segments(stream)) == [
        ("Cloning into 'x'...", False),
        ("Receiving: 10%", True),
        ("Receiving: 100%, done.", False),
        ("hint: no", False),
    ]


# --- cancel -----------------------------------------------------------------------------------


def test_a_cancel_ends_the_clone_removes_its_folder_and_tries_nothing_more(
    tmp_path: Path,
) -> None:
    """The SSH attempt hangs (its ssh, held, waits for a file nobody makes); the cancel ends
    git and the ssh with it, nothing is left at the target, and HTTPS is never tried."""
    https_side = bare_repo(tmp_path, "https-side", {"b.txt": "b\n"})
    ssh = stand_in_ssh(tmp_path)
    env = clone_env(ssh_command=ssh.command) | ssh.env(hold=True)
    target = tmp_path / "hello"
    said: list[str] = []
    cloning = Cloning(
        target,
        [Attempt("SSH", "git@example.invalid:octo/hello.git"), Attempt("HTTPS", str(https_side))],
        say=said.append,
        env=env,
    )
    ended: list[CloneOutcome] = []
    runner = threading.Thread(target=lambda: ended.append(cloning.run()), daemon=True)
    runner.start()
    try:
        wait_for(ssh.started.exists, "git started the ssh, which hangs")
        cloning.cancel()
        runner.join(timeout=30)
        ended_by_the_cancel = not runner.is_alive()
    finally:
        ssh.release.touch()  # whatever still waits ends
        runner.join(timeout=30)

    assert ended_by_the_cancel, "the cancel did not end git: it ran on until its ssh was let go"
    (outcome,) = ended
    assert outcome.cancelled and not outcome.ok and outcome.left is None
    assert not target.exists(), "nothing is left at the target"
    assert not any("HTTPS" in line for line in said), said


def test_a_cancel_before_the_first_attempt_starts_nothing(tmp_path: Path) -> None:
    said: list[str] = []
    cloning = Cloning(tmp_path / "hello", [Attempt("SSH", "x")], say=said.append, env=clone_env())

    cloning.cancel()
    outcome = cloning.run()

    assert outcome.cancelled and said == []
    assert not (tmp_path / "hello").exists()


posix_only = pytest.mark.skipif(
    sys.platform == "win32", reason="process groups and signals: POSIX (Windows: taskkill /F)"
)


def held_clone(
    tmp_path: Path, env: Mapping[str, str]
) -> tuple[Cloning, threading.Thread, list[CloneOutcome]]:
    """A clone whose SSH attempt hangs on the stand-in, on a thread of its own (not started),
    and the list its outcome goes to."""
    https_side = bare_repo(tmp_path, "https-side", {"b.txt": "b\n"})
    cloning = Cloning(
        tmp_path / "hello",
        [Attempt("SSH", "git@example.invalid:octo/hello.git"), Attempt("HTTPS", str(https_side))],
        say=lambda _line: None,
        env=env,
    )
    ended: list[CloneOutcome] = []
    runner = threading.Thread(target=lambda: ended.append(cloning.run()), daemon=True)
    return cloning, runner, ended


@posix_only
def test_a_cancel_kills_what_ignores_it_after_the_grace_whatever_holds_gits_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reviewer's NIT 1 on round 1: a process of the clone's that ignores SIGTERM (here the
    ssh) and holds git's stderr open kept the read, so the kill, which waited for that read,
    never came. The kill is on a timer now: the clone ends at the grace, the ssh with it."""
    monkeypatch.setattr(git_clone, "CANCEL_GRACE", 0.3)
    ssh = stand_in_ssh(tmp_path)
    env = clone_env(ssh_command=ssh.command) | ssh.env(hold=True, stubborn=True)
    cloning, runner, ended = held_clone(tmp_path, env)
    runner.start()
    try:
        wait_for(ssh.started.exists, "git started the ssh, which hangs and ignores SIGTERM")
        cloning.cancel()
        runner.join(timeout=20)
        ended_by_the_cancel = not runner.is_alive()
    finally:
        ssh.release.touch()
        runner.join(timeout=30)

    assert ended_by_the_cancel, "the cancel's kill never came: the clone ran until ssh let go"
    (outcome,) = ended
    assert outcome.cancelled and outcome.left is None
    assert not (tmp_path / "hello").exists()


def test_a_clone_killed_outright_leaves_a_folder_that_rlx_removes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reviewer's m1 on round 1: asked to end (SIGTERM), git removes its own half-made
    folder, so a cancel that removed nothing passed. Killed outright (the grace's SIGKILL, or
    Windows' taskkill /F) git removes nothing: rlx does."""
    if sys.platform == "win32":  # an `if`, not a skipif: mypy's platform check reads only this
        pytest.skip("process groups and signals: POSIX (Windows' cancel is taskkill /F)")

    def kill_outright(self: Cloning, process: subprocess.Popen[bytes], *, kill: bool) -> None:
        os.killpg(process.pid, signal.SIGKILL)

    monkeypatch.setattr(Cloning, "_end", kill_outright)
    ssh = stand_in_ssh(tmp_path)
    env = clone_env(ssh_command=ssh.command) | ssh.env(hold=True)
    cloning, runner, ended = held_clone(tmp_path, env)
    target = tmp_path / "hello"
    runner.start()
    try:
        wait_for(ssh.started.exists, "git started the ssh, which hangs")
        made = (target / ".git").is_dir()
        cloning.cancel()
        runner.join(timeout=20)
        ended_by_the_cancel = not runner.is_alive()
    finally:
        ssh.release.touch()
        runner.join(timeout=30)

    assert made, "git had made its folder before it was killed"
    assert ended_by_the_cancel
    (outcome,) = ended
    assert outcome.cancelled and outcome.left is None
    assert not target.exists(), "the folder git left, removed by rlx"
