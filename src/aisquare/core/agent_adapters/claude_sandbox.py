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

**What a sandboxed command may write** (:func:`writes`): its working directory and the per-user
temp directory, Claude Code's own grant, which keeps ``.git/hooks``, ``.git/config``, the
worktree's ``.git`` file and the shell's dotfiles there from it; and in a linked worktree, what
a commit writes in the repository's git directory, by name: the object store, the worktree's
own git directory, and its branch's ref directory and reflog directory. Never the repository's
``config`` or ``hooks``, nor the worktree's ``commondir``, ``gitdir`` or ``config.worktree``:
a command that could write those would choose what git runs, outside the sandbox, for the
next person or agent in that tree. Only paths that exist are named (on Linux one that does not
has no effect, Claude Code's docs); a branch whose directory is missing commits by asking.

**What runs outside it** (``excludedCommands``): rlx's board commands
(``claude_provider.BOARD_COMMANDS``, under each name a printed command starts with). They
write rlx's store, outside the worktree, so they run unsandboxed through Claude Code's
permission flow, where the slot's own rules allow exactly them (``claude_provider.board_rules``)
and nothing more. In a chained call every command must be one of them, or the whole call stays
sandboxed (Claude Code's sandboxing page). Codex reaches the store through rlx's broker instead
(``services.store_broker``), because its sandbox is the agent's for good
(``capabilities.sandboxes_tools``, read wherever rlx starts a hook or a child of it); this one
is a launch's, and Claude Code exempts a command itself.

**The network it may reach** (:data:`NETWORK_HOSTS`): GitHub's, for ``gh`` and a push over
HTTPS. Another host asks. A push over SSH does not leave the sandbox, and its retry outside it
asks too: ``allowUnsandboxedCommands`` is left on, so a command the sandbox refuses can still
run where a person, or the slot's own rules, allow it, as on any account.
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

NETWORK_HOSTS: tuple[str, ...] = ("github.com", "api.github.com")
"""The hosts a sandboxed command may reach without asking: ``gh`` and a push over HTTPS."""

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

USERNS_RESTRICTION: Final = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
"""Ubuntu's switch (23.10 and later): ``1`` refuses unprivileged user namespaces to every
program its AppArmor profiles do not name."""

LIFT_RESTRICTION: Final = "sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0"

BWRAP_PROFILE: Final = Path("/etc/apparmor.d/bwrap-userns-restrict")
"""Ubuntu's AppArmor profile for bubblewrap (25.04 and later): what bubblewrap starts runs
under a profile with no capabilities, so no nested user namespace can be set up in it."""

UNLOAD_BWRAP_PROFILE: Final = f"sudo apparmor_parser -R {BWRAP_PROFILE}"

OS_RELEASE: Final = Path("/etc/os-release")
KERNEL_RELEASE: Final = Path("/proc/sys/kernel/osrelease")

Which = Callable[[str], str | None]
Read = Callable[[Path], str | None]
Git = Callable[[Sequence[str], Path], str | None]
Probe = Callable[[str], str | None]


@dataclass(frozen=True)
class Support:
    """Whether Claude Code's sandbox can run here; where not, ``reason`` says why as a person
    reads it, and ``fix`` is the line that makes it run, where one does."""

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


def _probe(bwrap: str) -> str | None:
    """``None`` when :func:`probe_argv` succeeds; else why not, as bubblewrap or the nested
    namespace says it (its first line)."""
    try:
        done = subprocess.run(
            probe_argv(bwrap), capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return str(exc) or type(exc).__name__
    if done.returncode == 0:
        return None
    said = (done.stderr or done.stdout).strip().splitlines()
    return said[0].strip() if said else f"it exited {done.returncode}"


def support(
    *,
    platform: str | None = None,
    which: Which = shutil.which,
    read: Read = _read,
    probe: Probe = _probe,
) -> Support:
    """Whether Claude Code's sandbox can run on this machine (:class:`Support`)."""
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
    bwrap = found["bwrap"]
    refused = probe(bwrap) if bwrap is not None else None
    if refused is None:
        return Support(True)
    reason = f"bubblewrap cannot make a sandbox here: {refused}"
    lifts = [
        line
        for applies, line in (
            ((read(USERNS_RESTRICTION) or "").strip() == "1", LIFT_RESTRICTION),
            (read(BWRAP_PROFILE) is not None, UNLOAD_BWRAP_PROFILE),
        )
        if applies
    ]
    if lifts:
        return Support(
            False, f"{reason} (Ubuntu's AppArmor restricts user namespaces)", " && ".join(lifts)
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


def writes(cwd: Path, *, git: Git = _git) -> tuple[list[str], list[str]]:
    """What a sandboxed command in ``cwd`` may write beyond Claude Code's own grant, and what it
    may not within that: in a linked worktree, the paths a commit writes in the repository's git
    directory, and the worktree's pointers and config there. Nothing outside a linked worktree,
    whose git directory is in its working tree; only paths that exist (see the module's notes)."""
    found = git(["rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir"], cwd)
    lines = (found or "").splitlines()
    if len(lines) != 2:
        return [], []
    # Real paths: on macOS /var/tmp is /private/var/tmp, and a rule may be matched on either.
    own, common = (Path(line).resolve() for line in lines)
    if own == common:
        return [], []
    allow = [common / "objects", own]
    branch = git(["symbolic-ref", "-q", "HEAD"], cwd)
    if branch and branch.startswith("refs/heads/"):
        holder = Path(branch).parent
        allow += [common / holder, common / "logs" / holder]
    deny = [own / "commondir", own / "gitdir", own / "config.worktree"]
    return [str(path) for path in allow if path.is_dir()], [str(path) for path in deny]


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


def settings(cwd: Path, *, git: Git = _git) -> dict[str, Any]:
    """The ``--settings`` layer that sandboxes a session's Bash in ``cwd`` (the module's notes)."""
    allow, deny = writes(cwd, git=git)
    filesystem: dict[str, list[str]] = {}
    if allow:
        filesystem["allowWrite"] = allow
    if deny:
        filesystem["denyWrite"] = deny
    sandbox: dict[str, Any] = {
        "enabled": True,
        "autoAllowBashIfSandboxed": True,
        "excludedCommands": excluded_commands(),
        "network": {"allowedDomains": list(NETWORK_HOSTS)},
    }
    if filesystem:
        sandbox["filesystem"] = filesystem
    return {"sandbox": sandbox}
