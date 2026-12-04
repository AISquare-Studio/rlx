"""Claude Code's own Bash sandbox, for a session on another provider's account (task #98, KIMI H3).

On an Anthropic account the fleet runs Claude Code in ``auto`` mode, whose reviewer, on
Anthropic's own server, approves the commands no rule allows. Behind another provider that
reviewer never answers (``claude_modes``), so the session runs in ``acceptEdits``, where each
such command waits for a person. Claude Code's sandbox is the ``workspace:auto`` intent
enforced on the machine instead: a Bash command it confines runs without asking
(``autoAllowBashIfSandboxed``), within what :func:`settings` names, and one it cannot confine
asks as before.

Measured on Claude Code 2.1.335 (2026-12-03, a loopback stub, a throwaway home): with the
sandbox on where bubblewrap and socat are missing, a write no rule allows still asks ("This
command requires approval"): auto-allow approves no command the sandbox does not hold, so the
fallback is the acceptEdits the session would run anyway. ``failIfUnavailable`` there makes
Claude Code exit at startup, so it is left off and :func:`support` decides before the launch,
on what Claude Code's own check needs (its sandboxing page): bubblewrap and socat on Linux and
WSL 2, nothing on macOS; never on WSL 1 or native Windows. Installed is not enough: where
bubblewrap cannot make the sandbox (a kernel or policy that refuses it unprivileged
namespaces), Claude Code still runs each command through it, without asking, and every one
fails. Nor is bubblewrap making one: inside it Claude Code's ``apply-seccomp`` makes a nested
user namespace, which Ubuntu's AppArmor restriction on unprivileged user namespaces refuses
("write /proc/self/setgroups (nested userns is capability-restricted …): Permission denied",
CI's ubuntu-latest on PR #772, where bubblewrap alone succeeds). So on Linux bubblewrap is asked
to make the sandbox and, in it, a plain process to make that nested namespace
(:data:`PROBE_ARGS`, :data:`NESTED_USERNS`); what refuses is the reason given. On Ubuntu it
takes two switches, measured there: the sysctl that restricts unprivileged user namespaces
(:data:`USERNS_RESTRICTION`), and AppArmor's ``bwrap-userns-restrict`` profile
(:data:`BWRAP_PROFILE`), which confines what bubblewrap starts to a profile with no
capabilities whatever the sysctl says. With both lifted Claude Code's sandbox ran the native
test there; with the sysctl alone the nested namespace was still refused.

**What a sandboxed command may write**: its working directory and the per-user temp
directory, Claude Code's own grant, which keeps ``.git/hooks``, ``.git/config``, the worktree's
``.git`` file and the shell's dotfiles there from it; and nothing of the repository's git
directory (:func:`git_dir`, denied by name in a main checkout, where Claude Code's grant would
take it in). That directory is every agent's: its ``refs/heads/fleet/<codename>`` holds every
fleet branch of the project, a linked worktree's on ``feature`` sits in ``refs/heads`` beside
``main``, and its object store holds every commit. A grant of the branch's ref directory let a
sandboxed ``git update-ref`` move a sibling's branch, unasked (the tester's B1 on PR #772); a
grant of ``objects`` let a sandboxed ``rm`` take ``master``'s commit, after which ``git log``
said "bad object master" (measured in bubblewrap 0.6.1, 2026-12-03). A grant of the branch's
ref file alone cannot serve a commit: git writes ``<ref>.lock`` beside it and renames it over,
which takes the directory ("cannot lock ref 'HEAD': Unable to create '….lock': Read-only file
system", the same run). A ref directory of each agent's own would need every fleet branch
renamed, and the objects would still be shared. So a commit, a branch move or a fetch fails in the
sandbox, and its retry outside it asks (``allowUnsandboxedCommands`` stays on), as on any
account in ``acceptEdits``.

**What it may not read** (:func:`credential_stores`, ``filesystem.denyRead``): the stores of a
login or a key on this machine that exist at the launch. Every Claude Code and Codex home, the
plain ones and rlx's slots (the root of the slots, so a slot added later is in it too), each
slot's ``kimi-code.key`` with it; rlx's own credentials, keys and tokens; and the home's
well-known stores (:data:`CREDENTIAL_FILES`: gh, ssh, the cloud CLIs, git's and netrc). Claude
Code reads a slot's key through its ``apiKeyHelper``, which it runs itself, outside the sandbox.
The variables that carry a token (:data:`CREDENTIAL_VARS`) are unset for sandboxed commands
(``credentials.envVars``). Without these a sandboxed ``cat`` of a slot's key, or of the plain
claude's ``.credentials.json``, ran unasked and put it in the model's context on another
provider's server (the tester's B2).

**What runs outside it** (``excludedCommands``): rlx's board commands
(``claude_provider.BOARD_COMMANDS``, under each name a printed command starts with). They
write rlx's store, outside the worktree, so they run unsandboxed through Claude Code's
permission flow, where the slot's own rules allow exactly them (``claude_provider.board_rules``)
and nothing more. In a chained call every command must be one of them, or the whole call stays
sandboxed (Claude Code's sandboxing page). Run outside the sandbox, one would read what it
cannot: so the launch names its tree (:data:`TREE_ENV`), and ``task add --detail-file`` reads
only a file of that tree, as a Codex broker's command does (``services.store_broker``). Codex
reaches the store through rlx's broker instead, because its sandbox is the agent's for good
(``capabilities.sandboxes_tools``, read wherever rlx starts a hook or a child of it); this one
is a launch's, and Claude Code exempts a command itself.

**The network**: none (``network.allowedDomains`` empty, so Claude Code's proxy lets nothing
through). A push, a fetch, a ``gh`` call or an install fails in the sandbox, and its retry
outside it asks, unless a rule of yours allows it: so what leaves the machine with a login
is a person's to approve, whatever login the machine holds where the sandbox cannot see (a
keychain), and the remote's destructive commands ask even where your rules allow the rest
(``claude_modes.ASKED_FIRST``).
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

LINUX_TOOLS: tuple[tuple[str, str], ...] = (("bwrap", "bubblewrap"), ("socat", "socat"))
"""What Claude Code's sandbox runs on Linux and WSL 2: each command, and the package that has it."""

CREDENTIAL_FILES: tuple[str, ...] = (
    ".claude",
    ".claude.json",
    ".codex",
    ".kimi",
    ".kimi-code",
    ".config/rlx-dev",
    ".config/gh",
    ".ssh",
    ".gnupg",
    ".aws",
    ".config/gcloud",
    ".azure",
    ".kube",
    ".docker/config.json",
    ".netrc",
    ".git-credentials",
    ".config/git/credentials",
    ".npmrc",
    ".pypirc",
)
"""The home's stores of a login, a key or a token, by their place under it: the plain Claude
Code's and Codex's, the Kimi CLI's, rlx's dev key, gh's, ssh's and gpg's, the cloud CLIs',
docker's, git's and netrc's, and the package registries'."""

CREDENTIAL_VARS: tuple[str, ...] = (
    "GH_TOKEN",
    "GITHUB_TOKEN",
    "GH_ENTERPRISE_TOKEN",
    "GITHUB_ENTERPRISE_TOKEN",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "OPENAI_API_KEY",
    "KIMI_API_KEY",
    "MOONSHOT_API_KEY",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "NPM_TOKEN",
)
"""The variables that carry a token, unset for sandboxed commands: what a shell exports, which
the launch otherwise hands on (Anthropic's logins are left out of it already,
``claude_provider.launch_drops``; here too, should one come back)."""

TREE_ENV: Final = "AISQUARE_SANDBOX_TREE"
"""Set in a sandboxed session's environment to its working tree: a board command, run outside
the sandbox, reads a file a person names only there (``task add --detail-file``)."""

SANDBOX_DOCS: Final = (
    "https://github.com/AISquare-Studio/rlx/blob/main/docs/kimi-code.md#claude-codes-sandbox"
)
"""Where the sandbox, and what lifting Ubuntu's restriction costs, is set out for the owner."""

INSTALLERS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("debian", "ubuntu"), "sudo apt-get install -y"),
    (("fedora", "rhel", "centos"), "sudo dnf install -y"),
    (("arch",), "sudo pacman -S --needed"),
    (("alpine",), "sudo apk add"),
    (("suse", "opensuse"), "sudo zypper install -y"),
)
"""Each family of Linux (``/etc/os-release``'s ``ID`` and ``ID_LIKE``) and its install line."""

PROBE_ARGS: tuple[str, ...] = (
    "--ro-bind", "/", "/",
    "--dev", "/dev",
    "--proc", "/proc",
    "--unshare-net",
    "--unshare-pid",
    "--die-with-parent",
    "--",
)  # fmt: skip
"""bubblewrap's arguments for a sandbox as Claude Code's is made: a read-only root, its own
network (loopback only) and its own processes; :data:`NESTED_USERNS` is run in it."""

NESTED_USERNS: Final = """\
import ctypes, os
libc = ctypes.CDLL(None, use_errno=True)
if libc.unshare(0x10000000) != 0:  # CLONE_NEWUSER
    raise SystemExit("unshare(CLONE_NEWUSER): " + os.strerror(ctypes.get_errno()))
try:
    with open("/proc/self/setgroups", "w") as setgroups:
        setgroups.write("deny")
except OSError as exc:
    raise SystemExit(f"write /proc/self/setgroups: {exc.strerror}")
"""
"""What Claude Code's ``apply-seccomp`` does first inside bubblewrap, by a process no AppArmor
profile names, as it is: a user namespace of its own, and its ``setgroups`` written."""

SOCAT_ARGS: tuple[str, ...] = ("-V",)
"""What socat is asked to prove it runs: its version, which loads every library it links (a
socat whose ``libwrap0`` is missing is found by ``which`` and cannot start; Claude Code's
sandbox then fails to make its bridge sockets and every command asks: the tester's S3)."""

USERNS_RESTRICTION: Final = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
"""Ubuntu's switch (23.10 and later): ``1`` refuses unprivileged user namespaces to every
program its AppArmor profiles do not name."""

BWRAP_PROFILE: Final = Path("/etc/apparmor.d/bwrap-userns-restrict")
"""Ubuntu's AppArmor profile for bubblewrap (25.04 and later): what bubblewrap starts runs
under a profile with no capabilities, so no nested user namespace can be set up in it."""

APPARMOR_CAUTION: Final = (
    "lifting that lowers, for every program on this machine, a protection against kernel "
    f"exploits: it is yours to weigh, not rlx's, and {SANDBOX_DOCS} says what it takes"
)
"""Said with Ubuntu's refusal, in place of a command to run (the tester's S2): the lines that
lift it are in the docs, beside what they cost."""

OS_RELEASE: Final = Path("/etc/os-release")
KERNEL_RELEASE: Final = Path("/proc/sys/kernel/osrelease")

Which = Callable[[str], str | None]
Read = Callable[[Path], str | None]
Git = Callable[[Sequence[str], Path], str | None]
Probe = Callable[[str], str | None]


@dataclass(frozen=True)
class Support:
    """Whether Claude Code's sandbox can run here; where not, ``reason`` says why as a person
    reads it, and ``fix`` is the command that makes it run, where one does and is rlx's to
    give (an install line; never a line that lowers a protection of the machine's)."""

    ok: bool
    reason: str = ""
    fix: str = ""


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def probe_argv(bwrap: str) -> list[str]:
    """``bwrap`` making the sandbox :data:`PROBE_ARGS` names, :data:`NESTED_USERNS` run in it."""
    return [bwrap, *PROBE_ARGS, sys.executable, "-I", "-c", NESTED_USERNS]


def _refusal(argv: Sequence[str]) -> str | None:
    """``None`` when ``argv`` runs and exits 0; else why not, its first line said."""
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return str(exc) or type(exc).__name__
    if done.returncode == 0:
        return None
    said = (done.stderr or done.stdout).strip().splitlines()
    return said[0].strip() if said else f"it exited {done.returncode}"


def _probe(bwrap: str) -> str | None:
    """``None`` when :func:`probe_argv` succeeds; else why not, as bubblewrap or the nested
    namespace says it (its first line)."""
    return _refusal(probe_argv(bwrap))


def _socat_runs(socat: str) -> str | None:
    """``None`` when ``socat`` starts (:data:`SOCAT_ARGS`); else why not."""
    return _refusal([socat, *SOCAT_ARGS])


def support(
    *,
    platform: str | None = None,
    which: Which = shutil.which,
    read: Read = _read,
    probe: Probe = _probe,
    runs: Probe = _socat_runs,
) -> Support:
    """Whether Claude Code's sandbox can run on this machine (:class:`Support`): on Linux,
    bubblewrap and socat installed, socat starting, and bubblewrap making the sandbox."""
    system = sys.platform if platform is None else platform
    if system == "darwin":
        return Support(True)  # Seatbelt, part of macOS
    if not system.startswith("linux"):
        return Support(
            False, "Claude Code runs its commands unsandboxed on native Windows", "run rlx in WSL 2"
        )
    kernel = read(KERNEL_RELEASE) or ""
    if "Microsoft" in kernel and "WSL2" not in kernel:
        return Support(False, "WSL 1 has no sandbox for Claude Code", "run rlx in WSL 2")
    found = {command: which(command) for command, _ in LINUX_TOOLS}
    missing = [package for command, package in LINUX_TOOLS if found[command] is None]
    if missing:
        are = "is" if len(missing) == 1 else "are"
        return Support(
            False, f"{' and '.join(missing)} {are} not installed", install_line(missing, read)
        )
    socat, bwrap = found["socat"], found["bwrap"]
    broken = runs(socat) if socat is not None else None
    if broken is not None:
        return Support(
            False, f"socat is installed and cannot run: {broken}", install_line(["socat"], read)
        )
    refused = probe(bwrap) if bwrap is not None else None
    if refused is None:
        return Support(True)
    reason = f"bubblewrap cannot make a sandbox here: {refused}"
    switches = [
        name
        for applies, name in (
            (
                (read(USERNS_RESTRICTION) or "").strip() == "1",
                "kernel.apparmor_restrict_unprivileged_userns=1",
            ),
            (read(BWRAP_PROFILE) is not None, f"the {BWRAP_PROFILE.name} profile"),
        )
        if applies
    ]
    if switches:
        return Support(
            False,
            f"{reason} (Ubuntu's AppArmor restricts user namespaces: "
            f"{' and '.join(switches)}; {APPARMOR_CAUTION})",
        )
    return Support(False, reason)


def install_line(packages: Sequence[str], read: Read = _read) -> str:
    """The command that installs ``packages`` on this Linux, by its family; a plain sentence
    where the family is not one :data:`INSTALLERS` knows."""
    fields: dict[str, str] = {}
    for line in (read(OS_RELEASE) or "").splitlines():
        name, _, value = line.partition("=")
        fields[name.strip()] = value.strip().strip("\"'").lower()
    family = {fields.get("ID", ""), *fields.get("ID_LIKE", "").split()}
    for names, command in INSTALLERS:
        if family.intersection(names):
            return f"{command} {' '.join(packages)}"
    return f"install {' and '.join(packages)} with your package manager"


def _git(args: Sequence[str], cwd: Path) -> str | None:
    from aisquare.core.spawn import git_env
    from aisquare.core.workspace import git_argv

    try:
        done = subprocess.run(
            git_argv(*args),
            cwd=cwd,
            env=git_env(),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def git_dir(cwd: Path, *, git: Git = _git) -> Path | None:
    """The repository's git directory ``cwd`` is in (its common one: a linked worktree's own is
    inside it), as a real path; ``None`` outside a repository. No sandboxed command writes it
    (the module's notes)."""
    found = git(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd)
    if not found:
        return None
    # Real paths: on macOS /var/tmp is /private/var/tmp, and a rule may be matched on either.
    there = Path(found.splitlines()[0]).resolve()
    return there if there.is_dir() else None


def credential_stores(home: Path | None = None) -> list[str]:
    """Every store of a login, a key or a token on this machine that exists now, as a real
    path, none twice: the home's (:data:`CREDENTIAL_FILES`), every agent's plain home and the
    root of its slots (Claude Code's ``.claude.json`` beside its plain home too), and rlx's own
    (its credentials, its keys, its cached sign-ins, Remote's token and push keys)."""
    from aisquare.core import claude_accounts as accounts
    from aisquare.core import paths

    base = Path.home() if home is None else home
    named: list[Path] = [base / place for place in CREDENTIAL_FILES]
    for agent in accounts.account_agents():
        plain = accounts.default_account(agent=agent)
        named += [plain.config_dir, accounts.accounts_root(agent)]
    named += [
        accounts.claude_json_path(accounts.default_account()),
        paths.credentials_path(),
        paths.explainability_key_path(),
        paths.oidc_cache_dir(),
        paths.remote_state_path(),
        paths.remote_push_path(),
    ]
    found: list[str] = []
    for path in named:
        if not (path.exists() or path.is_symlink()):
            continue
        real = str(path.resolve())
        if real not in found:
            found.append(real)
    return found


def excluded_commands() -> list[str]:
    """rlx's board commands as ``excludedCommands`` patterns: each alone and with its
    arguments (``aisquare task``, ``aisquare task *``), under every printed name."""
    from aisquare.core import program
    from aisquare.core.agent_adapters.claude_provider import BOARD_COMMANDS

    return [
        pattern
        for word in program.PRINTED
        for command in BOARD_COMMANDS
        for pattern in (f"{word} {command}", f"{word} {command} *")
    ]


def settings(cwd: Path, *, git: Git = _git, stores: Sequence[str] | None = None) -> dict[str, Any]:
    """The ``--settings`` layer that sandboxes a session's Bash in ``cwd`` (the module's notes):
    the repository's git directory never written (:func:`git_dir`), the credential stores
    never read (``stores``, :func:`credential_stores` when not given), the token variables
    unset (:data:`CREDENTIAL_VARS`), and rlx's board commands run outside it."""
    filesystem: dict[str, list[str]] = {}
    repository = git_dir(cwd, git=git)
    if repository is not None:
        filesystem["denyWrite"] = [str(repository)]
    unread = [
        store
        for store in (credential_stores() if stores is None else stores)
        if not _holds(store, cwd)
    ]
    if unread:
        filesystem["denyRead"] = unread
    sandbox: dict[str, Any] = {
        "enabled": True,
        "autoAllowBashIfSandboxed": True,
        "excludedCommands": excluded_commands(),
        "network": {"allowedDomains": []},
        "credentials": {"envVars": [{"name": name, "mode": "deny"} for name in CREDENTIAL_VARS]},
    }
    if filesystem:
        sandbox["filesystem"] = filesystem
    return {"sandbox": sandbox}


def _holds(store: str, cwd: Path) -> bool:
    """Whether ``store`` is ``cwd`` or holds it: a store over the working tree is not denied,
    which would take the tree from its own commands (a project kept under ``~/.claude``)."""
    try:
        Path(cwd).resolve().relative_to(Path(store))
    except ValueError:
        return False
    return True
