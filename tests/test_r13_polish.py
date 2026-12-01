"""R13 polish the delta validator found (#6402, task #97): what the app shows names no command.

- N1: the Clone log said git's stderr verbatim, so an ssh that could not start showed rlx's own
  ssh command, its flags and its ``Key=value`` options (``ssh -o BatchMode=yes …: /usr/bin/ssh:
  Operation not permitted``). In the app such a line is said in rlx's words now; git's own
  detail that names nothing is kept; at a shell every line stays whole. Round 2 (the tester's
  m1 on #733): what git quotes (a path, a repository's name) is read as a name, so a
  repository or a folder called ``your.coolRepo``, ``j.smithJr``, ``Work -X`` or ``a=b`` is
  shown whole; and a line is never cut to its level word alone (``fatal``, ``git``).
- N2: App settings ▸ Start at login could toast "the login item no longer sets TMUX_TMPDIR,
  CLAUDE_CONFIG_DIR: …". In the app it names what the item no longer keeps (its tmux folder,
  its Claude Code folder, …); at a shell the variables stay. No real launchctl runs.
- N3: in a named home, Welcome's step 3 asked to "connect Claude Code (step 2)" where step 2
  offers only this home's own account; and the Doctor's ok row read "Claude Code connected (…
  belongs to another rlx home …, so this home leaves it alone)". Both say it plainly now.

The clones are real git against local paths and stand-in ssh programs: no network, no GitHub.
"""

from __future__ import annotations

import dataclasses
import re
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

from aisquare.cli.ui.views import welcome
from aisquare.cli.ui.views.doctor import names_a_command
from aisquare.core import agents as agent_core
from aisquare.core import program as prog
from aisquare.core import spawn
from aisquare.core.spawn import git_env
from aisquare.models import CheckStatus
from aisquare.services import agents as agents_service
from aisquare.services import diagnostics, first_run, git_clone, service_login
from aisquare.services.git_clone import Attempt, CloneOutcome, Cloning, clone_env
from tests.test_git_clone import with_config
from tests.test_named_home_connect import (  # noqa: F401 — fixtures, by name
    CLAUDE,
    _hooks_run,
    claude_on_path,
    default_home,
    in_app,
    live_claude,
    other_install,
)
from tests.test_named_home_launch_env import SANDBOX, named  # noqa: F401 — `named`: a fixture

SSH_COMMAND = f"ssh {git_clone.SSH_OPTIONS}"
"""What rlx adds to the person's ``ssh`` for every SSH attempt (``clone_env``)."""

VARIABLE = re.compile(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b")
"""An environment variable's name, as a shell writes it: ``TMUX_TMPDIR``, ``CODEX_HOME``."""

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def _app_safe(line: str) -> bool:
    """Whether ``line`` is fit for the app: no command (the Doctor's net, which sweeps asq's
    strings), and no flag, key or ``Key=value`` outside git's quoted names (the clone's own)."""
    return not names_a_command(line) and not git_clone._names_something(line)


def _clone(
    target: Path, tried: Sequence[Attempt], env: dict[str, str], *, app: bool
) -> tuple[CloneOutcome, list[str]]:
    """One clone, heard as the app's log hears it (``app``) or as a shell would."""
    said: list[str] = []
    if app:
        prog.enter_app()
    try:
        outcome = Cloning(target, tried, say=said.append, env=env).run()
    finally:
        if app:
            prog.leave_app()
    return outcome, said


def _stand_in_ssh(tmp_path: Path, says: str) -> str:
    """An ssh for git to start that answers ``-G`` (git's question of which ssh it is) and
    otherwise writes ``says`` to stderr and refuses, as ssh does (255). Never the network."""
    script = tmp_path / "stand_in_ssh.py"
    script.write_text(
        "import sys\n"
        "if '-G' in sys.argv[1:]:\n"
        "    sys.exit(0)\n"
        f"sys.stderr.write({says!r} + '\\n')\n"
        "sys.exit(255)\n",
        encoding="utf-8",
    )
    return f'"{Path(sys.executable).as_posix()}" "{script.as_posix()}"'


# --- N1: the Clone log ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "said"),
    [
        # The validator's line: the shell that runs ssh for git, which could not start it.
        (
            f"{SSH_COMMAND}: /usr/bin/ssh: Operation not permitted",
            "SSH could not start: /usr/bin/ssh: Operation not permitted",
        ),
        # bash's and dash's shapes of the same, with where in the line it was.
        (
            f"{SSH_COMMAND}: line 1: /opt/nossh: No such file or directory",
            "SSH could not start: /opt/nossh: No such file or directory",
        ),
        (f"{SSH_COMMAND}: 1: nossh: not found", "SSH could not start: nossh: not found"),
        # git's own, when it runs the command itself.
        (
            f"error: cannot run {SSH_COMMAND}: No such file or directory",
            "SSH could not start: No such file or directory",
        ),
        # A setting's key, and nothing but a command: what names nothing is kept, or git said more.
        ("error: invalid key: core.sshCommand", "error: invalid key"),
        ("ssh -o BatchMode=yes", git_clone.GIT_SAID_MORE),
        # A bad core.sshCommand in git's config, quoted: never cut to git's level word alone.
        (
            "fatal: bad config variable 'core.sshCommand' in file '/home/me/.gitconfig' at line 3",
            git_clone.GIT_SAID_MORE,
        ),
        # The tester's n1 on #733: a quoted command, a quoted flag, a host-key fix.
        (
            "git: 'credential-manager' is not a git command. See 'git --help'.",
            git_clone.GIT_SAID_MORE,
        ),
        ('plink: unknown option "-o"', git_clone.GIT_SAID_MORE),
        ("  ssh-keygen -f '/home/me/.ssh/known_hosts' -R 'github.com'", git_clone.GIT_SAID_MORE),
    ],
)
def test_a_line_that_names_a_command_is_said_in_rlx_words(line: str, said: str) -> None:
    assert not _app_safe(line), "the case names something, or it tests nothing"

    assert git_clone.said_in_the_app(line, SSH_COMMAND) == said
    assert _app_safe(said), said


@pytest.mark.parametrize(
    "line",
    [
        "ssh: connect to host github.com port 22: Connection refused",
        "git@github.com: Permission denied (publickey).",
        "Host key verification failed.",
        "remote: Repository not found.",
        "fatal: repository 'https://github.com/octo/missing.git/' not found",
        "fatal: Could not read from remote repository.",
        "fatal: could not read Username for 'https://github.com': terminal prompts disabled",
        "Cloning into '/home/me/code/my-repo'...",
        "remote: Please see https://github.com/settings/tokens?type=beta for more information.",
        "ssh: Could not resolve hostname url.example.com: nodename nor servname provided",
        # The tester's m1 on #733: repositories and folders whose names look like a key, a
        # flag or a Key=value, quoted as git quotes them, and not (a file git could not write).
        "Cloning into '/home/me/octo/your.coolRepo'...",
        "fatal: '/srv/bare/octo/your.coolRepo.git' does not appear to be a git repository",
        "Cloning into '/home/me/my.coolRepo'...",
        "Cloning into '/Users/j.smithJr/code/hello'...",
        "Cloning into '/home/me/Work -X files/hello'...",
        "Cloning into '/home/me/notes a=b and more/hello'...",
        "fatal: destination path '/tmp/r.dxUc/hello' already exists and is not an empty directory.",
        "error: unable to create file your.coolRepo.md: File name too long",
        "error: unable to create file Work -X/a.txt: Permission denied",
        "error: unable to create file a=b/notes.txt: Permission denied",
    ],
)
def test_gits_own_words_that_name_nothing_are_kept_whole(line: str) -> None:
    assert git_clone.said_in_the_app(line, SSH_COMMAND) == line


@needs_git
@pytest.mark.skipif(sys.platform == "win32", reason="a file's exec bit is POSIX's")
def test_an_ssh_that_cannot_start_is_said_in_rlx_words_in_the_app_and_whole_at_a_shell(
    tmp_path: Path,
) -> None:
    """The validator's case: the ssh git is given cannot start (here a file that may not be
    run). The shell that runs it says so, naming rlx's ssh command, flags and options first."""
    cannot = tmp_path / "ssh"
    cannot.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    cannot.chmod(0o644)
    env = clone_env(ssh_command=cannot.as_posix())
    tried = [Attempt("SSH", "git@example.invalid:octo/hello.git")]
    (tmp_path / "out").mkdir()

    shell, at_a_shell = _clone(tmp_path / "out" / "hello", tried, env, app=False)
    app, in_the_app = _clone(tmp_path / "out" / "hello", tried, env, app=True)

    assert any("BatchMode=yes" in line for line in at_a_shell), at_a_shell
    assert [line for line in in_the_app if not _app_safe(line)] == [], in_the_app
    assert any(line.startswith("SSH could not start") for line in in_the_app), in_the_app
    assert not app.ok and app.failures and _app_safe(app.failures[0][1]), app.failures
    assert not shell.ok and "BatchMode=yes" in " ".join(at_a_shell)


@needs_git
def test_a_refused_host_and_a_missing_repository_say_gits_own_words_in_the_app(
    tmp_path: Path,
) -> None:
    """What names nothing is the same in the app as at a shell: ssh's refusal of a host, and
    git's words for a repository that is not there (whatever this git's words are)."""
    refused = "ssh: connect to host example.invalid port 22: Connection refused"
    env = clone_env(ssh_command=_stand_in_ssh(tmp_path, refused))
    tried = [
        Attempt("SSH", "git@example.invalid:octo/hello.git"),
        Attempt("HTTPS", str(tmp_path / "missing.git")),
    ]

    _shell, at_a_shell = _clone(tmp_path / "hello", tried, env, app=False)
    outcome, in_the_app = _clone(tmp_path / "hello", tried, env, app=True)

    assert refused in in_the_app, in_the_app
    assert in_the_app == at_a_shell
    assert outcome.exhausted and [way for way, _ in outcome.failures] == ["SSH", "HTTPS"]
    assert all(last in in_the_app for _, last in outcome.failures), outcome.failures


@needs_git
def test_folders_and_repositories_named_like_a_setting_are_shown_whole_in_the_app(
    tmp_path: Path,
) -> None:
    """Real git, with a missing ``your.coolRepo`` cloned into folders named ``j.smithJr``,
    ``Work -X files`` and ``a=b`` (the tester's m1 on #733): every line git says names them,
    and the app says each as git does."""
    parent = tmp_path / "j.smithJr" / "Work -X files" / "a=b"
    parent.mkdir(parents=True)
    tried = [
        Attempt("SSH", str(tmp_path / "octo" / "your.coolRepo.git")),
        Attempt("HTTPS", str(tmp_path / "octo" / "my.coolRepo.git")),
    ]

    _shell, at_a_shell = _clone(parent / "your.coolRepo", tried, clone_env(), app=False)
    outcome, in_the_app = _clone(parent / "your.coolRepo", tried, clone_env(), app=True)

    assert in_the_app == at_a_shell
    assert git_clone.GIT_SAID_MORE not in in_the_app
    assert any("your.coolRepo" in line for line in in_the_app if line.startswith("fatal")), (
        in_the_app
    )
    assert outcome.exhausted and all(len(last) > len("fatal: ") for _, last in outcome.failures)


@needs_git
@pytest.mark.skipif(sys.platform == "win32", reason="POSIX's sh says why; Windows' git differs")
def test_a_core_ssh_command_that_names_no_program_is_said_in_rlx_words(tmp_path: Path) -> None:
    """git's ``core.sshCommand`` names a program that is not there: rlx keeps the person's ssh
    command (``own_ssh_command``), and the shell that runs it for git cannot."""
    configured = with_config(git_env(), ("core.sshCommand", "nossh-rlx-test"))
    command = git_clone.own_ssh_command(tmp_path, configured)
    env = clone_env(ssh_command=command)
    tried = [Attempt("SSH", "git@example.invalid:octo/hello.git")]

    _shell, at_a_shell = _clone(tmp_path / "hello", tried, env, app=False)
    _app, in_the_app = _clone(tmp_path / "hello", tried, env, app=True)

    assert command == "nossh-rlx-test"
    assert any("BatchMode=yes" in line for line in at_a_shell), at_a_shell
    assert [line for line in in_the_app if not _app_safe(line)] == [], in_the_app
    started = [line for line in in_the_app if line.startswith("SSH could not start")]
    assert started and "nossh-rlx-test" in started[0], in_the_app


# --- N2: the Start-at-login note --------------------------------------------------------------


def test_every_place_is_said_without_its_variable() -> None:
    for name in spawn.place_env_vars():
        said = service_login.place_words(name)
        assert said != service_login.place_words("NOT_A_PLACE"), name
        assert VARIABLE.search(said) is None, (name, said)


def test_the_no_longer_kept_note_names_folders_in_the_app_and_variables_at_a_shell(
    named: Path,  # noqa: F811 — pytest resolves fixtures by NAME, so the import must keep it
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An install from a shell without the tmux folder and Codex's home: App settings' toast
    says what the login item no longer keeps; ``rlx service install`` names the variables."""

    def dropped(*, app: bool) -> tuple[str, ...]:
        for name in ("CODEX_HOME", "TMUX_TMPDIR"):
            monkeypatch.setenv(name, SANDBOX[name])
        service_login.register_at_login()  # the item holds every place
        monkeypatch.delenv("CODEX_HOME")
        monkeypatch.delenv("TMUX_TMPDIR")
        if app:
            prog.enter_app()
        try:
            return service_login.register_at_login().notes
        finally:
            if app:
                prog.leave_app()

    at_a_shell = dropped(app=False)
    in_the_app = dropped(app=True)

    assert (
        "the login item no longer sets TMUX_TMPDIR, CODEX_HOME: this rlx was started without them"
        in at_a_shell
    ), at_a_shell
    assert (
        "the login item no longer keeps its tmux folder and its Codex folder: this rlx was "
        "started without them" in in_the_app
    ), in_the_app
    assert [note for note in in_the_app if VARIABLE.search(note)] == [], in_the_app


# --- N3: the named home's words around connect ------------------------------------------------


def test_welcome_step_three_asks_for_what_step_two_offers_in_a_named_home(
    live_claude: Path,  # noqa: F811 — pytest resolves fixtures by NAME, so the import must keep it
    other_install: Path,  # noqa: F811 — pytest resolves fixtures by NAME, so the import must keep it
    in_app: None,  # noqa: F811 — pytest resolves fixtures by NAME, so the import must keep it
) -> None:
    _hooks_run(live_claude / "settings.json", other_install, drop=("Stop",))  # not connected
    state = first_run.probe_claude(sign_in=False, which=lambda _name: "/opt/claude")
    assert state.other_home and not state.connected
    page = welcome.WelcomeView()

    page.claude = state
    other_homes = page._waiting_for()
    page.claude = dataclasses.replace(state, other_home=False, refused=None)
    its_own = page._waiting_for()

    step_two = agents_service.add_own_account(CLAUDE, app=True)
    assert other_homes == (
        f"The fleet can start once you pick a project (step 1) and {step_two} (step 2)."
    )
    assert "connect Claude Code" not in other_homes
    assert not names_a_command(other_homes)
    assert "connect Claude Code (step 2)" in its_own, "a folder of this home's own: unchanged"


def test_the_doctor_ok_row_says_plainly_whose_the_dir_is(
    live_claude: Path,  # noqa: F811 — pytest resolves fixtures by NAME, so the import must keep it
    default_home: Path,  # noqa: F811 — pytest resolves fixtures by NAME, so the import must keep it
) -> None:
    """Another home's folder alone: the row names it as that home's, and calls nothing
    connected. Beside a folder of this home's own, that one is connected and the other said
    apart, and the count is of this home's own."""
    held = (
        f"{live_claude} holds the hooks of another rlx home (the one at {default_home}), "
        "which this home leaves alone"
    )

    alone = diagnostics._check_claude_code()
    own = live_claude.parent / ".claude-own"
    own.mkdir()
    agents_service.connect(CLAUDE, own)
    beside = diagnostics._check_claude_code()

    assert alone.status is CheckStatus.ok, alone
    assert alone.detail.endswith(f": {held}"), alone.detail
    assert "connected" not in alone.detail and "belongs to" not in alone.detail
    assert beside.status is CheckStatus.ok, beside
    assert f" connected (all lifecycle hooks installed; {held})" in beside.detail, beside.detail
    assert "config dirs" not in beside.detail, "one folder is this home's"
    assert agent_core.other_home(CLAUDE, own) is None
