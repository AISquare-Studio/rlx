"""IN1: the installer asks for the Mac (or Linux) password once, hidden, then installs the rest.

THE CAUSE, read in Homebrew's own installer (Homebrew/install's install.sh at HEAD
fd85e988, 2026-12-03). install.sh runs it as `bash <file>` and its stdin is this
script's: under `curl … | sh` that is the pipe, not a terminal. So Homebrew decides
"Running in non-interactive mode because `stdin` is not a TTY" (NONINTERACTIVE=1), and
its `have_sudo_access` then checks with `sudo -n` alone (`sudo -n -l mkdir`), which never
asks. With nothing cached that fails, and the install stops: "Insufficient permissions to
install Homebrew to /opt/homebrew" ("Need sudo access" in older releases). A fresh
MacBook got no Homebrew, and with it no tmux, gh, git or Node.

So `sudo_once` opens sudo first, ONCE, before the first step that needs it. It prints one
plain line that says why, then shows sudo's own hidden prompt (`sudo -v` on /dev/tty). It
keeps sudo open with a loop tied to the installer, and closes it however the run ends.
The password never passes through the script.

Everything here runs STAND-INS. There is a `sudo` that records each call and the
environment it got. It keeps its "cache" as a file, asks on the terminal with echo off as
sudo does, and never runs the command it is given. There is also a Homebrew installer that
is true to the cause above. Nothing here runs the real sudo, the real Homebrew installer
or a real package manager: every PATH is narrowed to a scratch directory, and
`BREW_PREFIXES` points the installer's look for `brew` at the stand-in's.

The prompts need a real terminal, so those runs go through a pty (`at_a_terminal`), in the
`curl … | sh` shape: stdin is a pipe and /dev/tty is the terminal. A holding shell stands in
for the person's own shell. It keeps the session alive after the installer exits, so the
check for anything left behind is not masked by the SIGHUP a session leader's exit would
send.
"""

from __future__ import annotations

import os
import re
import select
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

import pytest

if sys.platform == "win32":  # pragma: no cover - the POSIX installer's own tests
    pytest.skip("install.sh is a POSIX shell script", allow_module_level=True)

from tests.real_tools import real_tool
from tests.test_install_script_functions import SCRIPT, SH, base_path, sh

#: The stand-in sudo's password. Only the test, the stand-in's own state file and the
#: keys typed at the terminal may ever hold it.
PASSWORD = "correct-horse-7Qx-battery"
STTY = shutil.which("stty") or "/bin/stty"
PS = shutil.which("ps") or "/bin/ps"

#: The two shells install.sh meets most: dash (Ubuntu's and Debian's /bin/sh) and bash
#: started as sh (macOS's /bin/sh). The keep-alive ended under one and hung under the
#: other (review of #754), so every test of it runs under both.
SHELLS = {"dash": shutil.which("dash"), "bash-as-sh": shutil.which("bash")}


def _shell(name: str) -> str:
    found = SHELLS[name]
    if found is None:
        pytest.skip(f"no {name} on this machine")
    return found


MAC_WHY = "Homebrew needs your Mac password once to install. rlx never sees or keeps it."
APT_WHY = "apt needs your password once to install packages. rlx never sees or keeps it."
#: The tail of the Chrome DevTools extra's question, unique to it, under --no-agent.
EXTRA_QUESTION = "(--no-agent: not registered with Claude Code)? [y/N]"
FLAGS = "--no-project --no-agent --offline --force"

_DOCTOR_PAYLOAD = (
    '[{"name": "home", "status": "ok", "detail": "ok", "fix": null},'
    '{"name": "brain", "status": "warn", "detail": "no brain CLI found", "fix": "optional"}]'
)

_SUDO = r"""#!/bin/sh
# Stand-in sudo. It records each call and the environment it was given, keeps its
# cache as a file, asks for a password on the terminal as sudo does (echo off),
# and NEVER runs the command it is handed: it only records it. A call is recorded
# before it is answered; how a `-n` call was answered is recorded apart
# (sudo-answers). `answers-slowly` holds its answers that many seconds, as a
# loaded machine does.
state='@STATE@'
printf '%s\n' "$*" >>"$state/sudo-calls"
env >>"$state/sudo-env"
[ ! -f "$state/answers-slowly" ] || sleep "$(cat "$state/answers-slowly")"
cached() { [ -f "$state/cached" ]; }
ask() {
    cached && return 0
    if ! (true <>/dev/tty) 2>/dev/null; then
        echo 'sudo: a terminal is required to read the password' >&2
        return 1
    fi
    exec 3<>/dev/tty
    trap '@STTY@ echo <&3; printf "\n" >&3; exit 130' INT
    @STTY@ -echo <&3
    tries=0
    while [ "$tries" -lt 3 ]; do
        printf 'Password:' >&3
        if ! IFS= read -r typed <&3; then
            @STTY@ echo <&3
            return 1
        fi
        printf '\n' >&3
        if [ "$typed" = "$(cat "$state/password")" ]; then
            @STTY@ echo <&3
            if [ -f "$state/refused-after-password" ]; then
                printf 'tester is not in the sudoers file.\n' >&3
                return 1
            fi
            : >"$state/cached"
            return 0
        fi
        printf 'Sorry, try again.\n' >&3
        tries=$((tries + 1))
    done
    @STTY@ echo <&3
    printf 'sudo: 3 incorrect password attempts\n' >&3
    return 1
}
case "$1" in
    -k)
        rm -f "$state/cached"
        exit 0
        ;;
    -v)
        ask
        exit $?
        ;;
    -n)
        if [ "$2" = -l ] && [ -f "$state/not-admin" ]; then
            echo 'Sorry, user tester may not run sudo on box.' >&2
            exit 1
        fi
        if ! cached; then
            printf 'refused %s\n' "$*" >>"$state/sudo-answers"
            echo 'sudo: a password is required' >&2
            exit 1
        fi
        printf 'accepted %s\n' "$*" >>"$state/sudo-answers"
        ;;
    *)
        ask || exit 1
        ;;
esac
for word in "$@"; do
    if [ "$word" = tee ]; then
        cat >/dev/null
        break
    fi
done
exit 0
"""

_HOMEBREW = r"""#!/bin/bash
# Stand-in for Homebrew's installer, true to the part IN1 is about: with no terminal
# on stdin (or CI set) it runs NONINTERACTIVE, and then it checks sudo with
# `sudo -n` alone and stops without it.
state='@STATE@'
if [[ -z "${NONINTERACTIVE-}" ]]; then
    if [[ -n "${CI-}" || ! -t 0 ]]; then
        NONINTERACTIVE=1
    fi
fi
printf 'NONINTERACTIVE=%s\n' "${NONINTERACTIVE-}" >>"$state/homebrew-calls"
env >"$state/homebrew-env"
if [[ -f "$state/homebrew-must-fail" ]]; then
    echo 'stand-in: this install.sh looks for brew where a real one may be' >&2
    exit 1
fi
if [[ -n "${NONINTERACTIVE-}" ]]; then
    if ! sudo -n -l mkdir >/dev/null 2>&1; then
        echo 'Insufficient permissions to install Homebrew to "/opt/homebrew".' >&2
        exit 1
    fi
else
    sudo -v || exit 1
fi
mkdir -p '@PREFIX@/bin'
cat >'@PREFIX@/bin/brew' <<'BREW'
#!/bin/sh
state='@STATE@'
printf '%s\n' "$*" >>"$state/brew-calls"
env >>"$state/brew-env"
if [ "$1 $2" = "install tmux" ]; then
    if [ -f "$state/brew-waits-for-a-refresh" ]; then
        tries=0
        until grep -q -x -e '-n -v' "$state/sudo-calls" || [ "$tries" -ge 20 ]; do
            tries=$((tries + 1))
            sleep 1
        done
        grep -q -x -e '-n -v' "$state/sudo-calls" && : >"$state/brew-saw-a-refresh"
    fi
    if [ -f "$state/brew-blocks" ]; then
        printf 'BREW-RUNNING\n' >/dev/tty
        read -r _ </dev/tty
    fi
fi
exit 0
BREW
chmod +x '@PREFIX@/bin/brew'
exit 0
"""


@dataclass
class Machine:
    """A stand-in machine: a narrowed PATH and the state its stand-ins record."""

    bin: Path
    state: Path
    prefix: Path
    home: Path
    path: str
    #: The sh the installer runs under, and the one first on its PATH, which the
    #: keep-alive's `sh -c` starts.
    shell: str = SH

    def read(self, name: str) -> str:
        file = self.state / name
        return file.read_text(encoding="utf-8") if file.exists() else ""

    def lines(self, name: str) -> list[str]:
        return self.read(name).splitlines()

    @property
    def calls(self) -> list[str]:
        """Every call the stand-in sudo got, argv joined, in order."""
        return self.lines("sudo-calls")

    @property
    def answers(self) -> list[str]:
        """How the stand-in sudo answered each `-n` call, "accepted" or "refused", in order."""
        return self.lines("sudo-answers")

    @property
    def asked(self) -> list[str]:
        """The calls that could ask for a password: anything without -n but -k."""
        return [call for call in self.calls if not call.startswith("-n ") and call != "-k"]


@pytest.fixture(scope="module")
def source_text() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def machine(
    tmp_path: Path,
    kernel: str = "macos",
    *,
    cached: bool = False,
    admin: bool = True,
    current: bool = False,
    shell: str | None = None,
    groups: str | None = None,
) -> Machine:
    """A Mac or Linux box of stand-ins, with nothing of the real system reachable.

    `cached`: sudo is already open. `admin`: the account may use sudo, and when not, sudo
    says so without a password. `current`: tmux, gh and git are already there (and on the
    Mac, Homebrew), so nothing needs rights. `shell`: the sh it all runs under (`SHELLS`),
    else this machine's. `groups`: what `id -Gn` says, else what `admin` implies.
    """
    root = tmp_path / "box"
    bin_dir = root / "bin"
    state = root / "state"
    prefix = root / "brew-prefix"
    home = root / "home"
    for directory in (bin_dir, state, home):
        directory.mkdir(parents=True)
    (state / "password").write_text(PASSWORD + "\n", encoding="utf-8")
    if groups is None:
        groups = "staff admin" if admin else "staff"
    (state / "groups").write_text(groups + "\n", encoding="utf-8")
    if not admin:
        (state / "not-admin").write_text("", encoding="utf-8")
    if cached:
        (state / "cached").write_text("", encoding="utf-8")
    if "BREW_PREFIXES" not in SCRIPT.read_text(encoding="utf-8"):
        # An install.sh that cannot be pointed at the stand-in's prefix (rc/0.10.3's)
        # looks in /opt/homebrew and /usr/local once Homebrew's installer succeeds,
        # and the machine running the tests may have a real brew there. So its
        # stand-in Homebrew always fails, and no run can get that far.
        (state / "homebrew-must-fail").write_text("", encoding="utf-8")

    def fill(text: str) -> str:
        return (
            text.replace("@STATE@", str(state))
            .replace("@PREFIX@", str(prefix))
            .replace("@STTY@", STTY)
        )

    _write(bin_dir / "sudo", fill(_SUDO))
    homebrew = root / "homebrew-install.sh"
    homebrew.write_text(fill(_HOMEBREW), encoding="utf-8")
    _write(
        bin_dir / "curl",
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$*\" >>'{state}/curl-calls'\n"
        'case "$*" in\n'
        f"    *Homebrew/install*) cat '{homebrew}' ;;\n"
        "    *githubcli-archive-keyring.gpg*) echo 'stand-in key' ;;\n"
        "    *) exit 22 ;;\n"
        "esac\n",
    )
    _write(
        bin_dir / "id",
        "#!/bin/sh\n"
        'case "$1" in\n'
        "    -u) echo 501 ;;\n"
        "    -un) echo tester ;;\n"
        f"    -Gn) cat '{state}/groups' ;;\n"
        "    -gn) echo staff ;;\n"
        "    *) echo 'uid=501(tester) gid=20(staff)' ;;\n"
        "esac\n",
    )
    name, arch = ("Darwin", "arm64") if kernel == "macos" else ("Linux", "x86_64")
    _write(
        bin_dir / "uname",
        f'#!/bin/sh\ncase "$1" in\n    -m) echo {arch} ;;\n    *) echo {name} ;;\nesac\n',
    )
    _write(
        bin_dir / "uv",
        '#!/bin/sh\ncase "$1" in --version) echo "uv 0.12.3 (stub)" ;; esac\nexit 0\n',
    )
    _write(
        bin_dir / "aisquare",
        "#!/bin/sh\n"
        'case "$1" in\n'
        '  --version) echo "aisquare 0.6.0" ;;\n'
        "  --json) printf '%s' '" + _DOCTOR_PAYLOAD + "' ;;\n"
        "esac\nexit 0\n",
    )
    if kernel == "linux":
        _write(bin_dir / "apt-get", f"#!/bin/sh\nprintf '%s\\n' \"$*\" >>'{state}/apt-calls'\n")
    if current:
        _write(bin_dir / "tmux", "#!/bin/sh\necho 'tmux 3.6a'\n")
        _write(bin_dir / "gh", "#!/bin/sh\necho 'gh version 2.97.0 (2026-07-31)'\n")
        _write(bin_dir / "git", "#!/bin/sh\necho 'git version 2.50.1'\n")
        if kernel == "macos":
            _write(bin_dir / "brew", f"#!/bin/sh\nprintf '%s\\n' \"$*\" >>'{state}/brew-calls'\n")
    # The real tools the stand-ins and the keep-alive are written in terms of: `ps` is how
    # it reads its parent where there is no /proc (macOS).
    for tool in ("bash", "sleep", "ps"):
        found = real_tool(tool)
        assert found, f"{tool} is needed on the machine running these tests"
        (bin_dir / tool).symlink_to(found)
    path = f"{bin_dir}:{base_path(tmp_path)}"
    if shell is None:
        return Machine(bin_dir, state, prefix, home, path)
    # Named sh, so bash starts as sh does (its POSIX mode), and first on PATH, so the
    # keep-alive's `sh -c` is this shell too.
    (bin_dir / "sh").symlink_to(shell)
    return Machine(bin_dir, state, prefix, home, path, shell=str(bin_dir / "sh"))


# ---------------------------------------------------------------------------
# at a terminal: a pty, in the `curl … | sh` shape
# ---------------------------------------------------------------------------


@dataclass
class Terminal:
    output: str
    status: int | None  # the installer's exit status, as the shell above it saw it
    left_behind: list[str]  # processes of the run still alive once the installer exited
    unanswered: list[str]  # the prompts expected and never seen


def _group(pgid: int) -> list[str]:
    """`ps` lines of the processes in process group `pgid`, but for its leader."""
    # Every process's command line, any of which may not be UTF-8 (#7460 NIT 2).
    listing = subprocess.run(
        [PS, "-A", "-o", "pid=,pgid=,command="],
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    ).stdout
    found = []
    for line in listing.splitlines():
        fields = line.split(None, 2)
        if len(fields) >= 2 and fields[1] == str(pgid) and fields[0] != str(pgid):
            found.append(line.strip())
    return found


def _left_behind(pgid: int, within: float = 10.0) -> list[str]:
    """What is still in the group, polled for up to `within` seconds on the condition
    itself: a process that was told to stop is given time to go, and one that is not going
    stays listed. A shorter `within` than a sleep's length catches that sleep left behind."""
    deadline = time.monotonic() + within
    found = _group(pgid)
    while found and time.monotonic() < deadline:
        time.sleep(0.1)
        found = _group(pgid)
    return found


def at_a_terminal(
    snippet: str,
    box: Machine,
    *,
    answers: Sequence[tuple[str, bytes]] = (),
    at_most: Mapping[str, int] | None = None,
    timeout: float = 60.0,
) -> Terminal:
    """Run install.sh (as a library, then `snippet`) at a real terminal.

    `answers` are (what to wait for, what to type) pairs, in order: each waits for its
    text after the previous one's, so a password is typed only once sudo has turned echo
    off and printed its prompt. `at_most` caps how often a text may appear (0: never), and
    the run stops as soon as one is exceeded, so a prompt that should not come fails at
    once instead of waiting for an answer.
    """
    assert sys.platform != "win32"
    import pty

    holder = 'trap : INT\n"$1" -c "$2"\necho "INSTALLER-EXITED $?"\nread -r _hold || true\n'
    installer = f'. "{SCRIPT}"\n{snippet}\n'
    environment = dict(os.environ)
    environment.update(
        {
            "PATH": box.path,
            "HOME": str(box.home),
            "NO_COLOR": "1",
            "AISQUARE_INSTALL_LIB": "1",
            "AISQUARE_INSTALL_VERSION": "",
            "AISQUARE_INSTALL_NO_HANDOFF": "1",
        }
    )
    hold_read, hold_write = os.pipe()
    pid, master = pty.fork()
    if pid == 0:  # child: the session leader, as a person's shell is
        try:
            os.close(hold_write)
            os.dup2(hold_read, 0)  # stdin is a pipe, as under `curl … | sh`
            os.close(hold_read)
            argv = [box.shell, "-c", holder, "holder", box.shell, installer]
            os.execve(box.shell, argv, environment)
        finally:  # pragma: no cover - only reached if exec fails
            os._exit(127)
    os.close(hold_read)

    raw = b""
    pending = list(answers)
    searched = 0
    status: int | None = None
    over = ""
    deadline = time.monotonic() + timeout
    try:
        while status is None and not over:
            text = raw.decode(errors="replace")
            while pending:
                expect, send = pending[0]
                at = text.find(expect, searched)
                if at < 0:
                    break
                searched = at + len(expect)
                os.write(master, send)
                pending.pop(0)
            for limited, most in (at_most or {}).items():
                if text.count(limited) > most:
                    over = limited
            exited = re.search(r"INSTALLER-EXITED (\d+)", text)
            if exited:
                status = int(exited.group(1))
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0 or over:
                break
            ready, _, _ = select.select([master], [], [], min(remaining, 1.0))
            if ready:
                try:
                    chunk = os.read(master, 4096)
                except OSError:  # EIO on Linux once the terminal's last writer is gone
                    break
                if not chunk:
                    break
                raw += chunk
        left = _left_behind(pid) if status is not None else []
    finally:
        if status is None:  # stopped early or timed out: stop the whole run
            with suppress(ProcessLookupError):
                os.killpg(pid, signal.SIGKILL)
        os.close(hold_write)  # lets the holding shell end
        end = time.monotonic() + 10
        while time.monotonic() < end:
            ready, _, _ = select.select([master], [], [], 0.5)
            if not ready:
                continue
            try:
                chunk = os.read(master, 4096)
            except OSError:
                break
            if not chunk:
                break
            raw += chunk
        os.waitpid(pid, 0)
        os.close(master)
    output = raw.decode(errors="replace")
    assert not over, f"{over!r} appeared more often than allowed:\n{output}"
    return Terminal(output, status, left, [expect for expect, _ in pending])


def whole_run(box: Machine, *flags: str, before: str = "") -> str:
    """The snippet for a whole install, pointed at the stand-in Homebrew's prefix."""
    return (
        "SUDO_REFRESH_SECONDS=1\n"
        f"BREW_PREFIXES='{box.prefix}'\n"
        f"{before}"
        f"main {FLAGS} {' '.join(flags)}\n"
    )


#: A Linux run of the System class alone: what needs rights is tmux, gh and git.
LINUX_SYSTEM = (
    "SUDO_REFRESH_SECONDS=1\n"
    "OS=linux\n"
    "pkg_manager\n"
    "TMUX_ACTION=install\n"
    "GH_ACTION=install\n"
    "GIT_ACTION=install\n"
    "install_tmux\n"
    "install_gh\n"
    "install_git\n"
    'printf "AFTER state=%s\\n" "$SUDO_STATE"\n'
    "sudo_done\n"
)


def _in_order(output: str, *texts: str) -> bool:
    at = 0
    for text in texts:
        found = output.find(text, at)
        if found < 0:
            return False
        at = found + len(text)
    return True


# ---------------------------------------------------------------------------
# (a) one prompt, then everything that needs rights, then sudo dropped
# ---------------------------------------------------------------------------


def test_a_mac_without_homebrew_asks_once_then_installs_homebrew_and_the_rest(
    tmp_path: Path,
) -> None:
    """(a) on a Mac. The sequence: `sudo -n true` fails, one line says why, sudo's own
    prompt asks ONCE, the keep-alive refreshes, Homebrew's installer runs NONINTERACTIVE with
    sudo open, the brew installs follow with no second prompt, and `sudo -k` ends it. Fails
    on rc/0.10.3: Homebrew ran with nothing cached and stopped, and nothing ever asked."""
    box = machine(tmp_path, "macos")
    (box.state / "brew-waits-for-a-refresh").write_text("", encoding="utf-8")
    run = at_a_terminal(
        whole_run(box),
        box,
        answers=[
            ("Install Homebrew?", b"y\n"),
            ("Password:", PASSWORD.encode() + b"\n"),
            (EXTRA_QUESTION, b"n\n"),
        ],
        at_most={"Password:": 1},
    )

    assert not run.unanswered, f"never asked: {run.unanswered}\n{run.output}"
    assert run.status == 0, run.output
    assert _in_order(run.output, MAC_WHY, "Password:", "Installing Homebrew"), run.output
    assert box.calls[0] == "-n true", box.calls
    assert box.asked == ["-v"], f"asked more than once: {box.calls}"
    assert box.calls.index("-n true") < box.calls.index("-v") < box.calls.index("-n -l mkdir")
    assert box.calls[-1] == "-k", f"sudo was not dropped at the end: {box.calls}"
    assert box.lines("homebrew-calls") == ["NONINTERACTIVE=1"]
    assert {"install tmux", "install gh", "install git"} <= set(box.lines("brew-calls"))
    assert (box.state / "brew-saw-a-refresh").exists(), (
        f"the keep-alive never refreshed while brew ran: {box.calls}"
    )
    assert "-n -v" in box.calls
    assert run.left_behind == [], f"left running after the install: {run.left_behind}"


def test_a_linux_box_asks_once_before_the_first_apt_command_and_never_again(
    tmp_path: Path,
) -> None:
    """(a) through apt. Every elevated command after the one prompt runs `sudo -n` (it never
    asks) and is still printed as "(sudo) <command>". Fails on rc/0.10.3: each command was a
    plain `sudo <command>`, with no line saying why, and any of them could ask again."""
    box = machine(tmp_path, "linux")
    run = at_a_terminal(
        LINUX_SYSTEM,
        box,
        answers=[("Password:", PASSWORD.encode() + b"\n")],
        at_most={"Password:": 1},
    )

    assert not run.unanswered, run.output
    assert run.status == 0, run.output
    assert "AFTER state=ok" in run.output, run.output  # open through all three, then closed
    assert _in_order(run.output, APT_WHY, "Password:", "(sudo) apt-get install -y tmux"), run.output
    assert box.calls[0] == "-n true", box.calls
    assert box.asked == ["-v"], f"asked more than once: {box.calls}"
    installs = [
        call
        for call in box.calls
        if call.startswith("-n apt-get install") and call.split()[-1] in {"tmux", "gh", "git"}
    ]
    assert installs == [
        "-n apt-get install -y tmux",
        "-n apt-get install -y gh",
        "-n apt-get install -y git",
    ], box.calls
    assert box.calls.index("-v") < box.calls.index("-n apt-get update")
    assert box.calls[-1] == "-k", box.calls
    assert run.left_behind == [], run.left_behind


# ---------------------------------------------------------------------------
# (b) already open, (c) nothing needs rights: no prompt
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kernel", ["macos", "linux"])
def test_sudo_already_open_is_used_without_a_prompt_and_still_dropped(
    tmp_path: Path, kernel: str
) -> None:
    """(b) A cache from a moment ago (or NOPASSWD, as on CI): no line, no prompt. It is kept
    open for the run all the same and dropped at the end."""
    box = machine(tmp_path, kernel, cached=True)
    if kernel == "macos":
        snippet = whole_run(box)
        answers = [("Install Homebrew?", b"y\n"), (EXTRA_QUESTION, b"n\n")]
    else:
        snippet, answers = LINUX_SYSTEM, []
    run = at_a_terminal(snippet, box, answers=answers, at_most={"Password:": 0})

    assert not run.unanswered, run.output
    assert run.status == 0, run.output
    assert MAC_WHY not in run.output and APT_WHY not in run.output, run.output
    assert box.calls[0] == "-n true", box.calls
    assert box.asked == [], f"something could have asked: {box.calls}"
    assert box.calls[-1] == "-k", box.calls
    if kernel == "macos":
        assert box.lines("homebrew-calls") == ["NONINTERACTIVE=1"]
    assert run.left_behind == [], run.left_behind


@pytest.mark.parametrize("kernel", ["macos", "linux"])
def test_nothing_that_needs_rights_means_no_prompt_and_no_sudo_at_all(
    tmp_path: Path, kernel: str
) -> None:
    """(c) Homebrew there (on the Mac) and tmux, gh and git current: sudo is never called."""
    box = machine(tmp_path, kernel, current=True)
    run = at_a_terminal(
        whole_run(box), box, answers=[(EXTRA_QUESTION, b"n\n")], at_most={"Password:": 0}
    )

    assert not run.unanswered, run.output
    assert run.status == 0, run.output
    assert box.calls == [], f"sudo was called with nothing to install: {box.calls}"
    assert "tmux 3.6a" in run.output, run.output


# ---------------------------------------------------------------------------
# (d) no terminal, (e) not an administrator, (f) a wrong password, (g) no:
# each skips what needed rights, says so, and the install goes on
# ---------------------------------------------------------------------------


def test_with_no_terminal_linux_skips_the_packages_in_words_and_asks_nothing(
    tmp_path: Path,
) -> None:
    """(d) CI, a Dockerfile, a provisioner: nobody can type a password, so nothing asks.
    Fails on rc/0.10.3, where each package's plain `sudo <command>` was left to fail."""
    box = machine(tmp_path, "linux")
    result = sh(LINUX_SYSTEM, path=box.path, env={"HOME": str(box.home)}, no_terminal=True)

    assert "AFTER state=no" in result.stdout, result.stdout + result.stderr
    assert (
        "no terminal to ask for your password on, so skipping the packages apt would install"
        in result.stderr
    ), result.stderr
    assert box.asked == [], f"a call that could ask: {box.calls}"
    assert box.calls == ["-n true", "-n -l"], box.calls
    assert "could not install tmux" in result.stderr, result.stderr


def test_with_no_terminal_a_mac_takes_no_homebrew_and_never_calls_sudo(tmp_path: Path) -> None:
    """(d) on a Mac: the Homebrew question takes its default (no) with nobody to answer it,
    so sudo is never reached. rc/0.10.3 held this too; it is pinned so it stays so."""
    box = machine(tmp_path, "macos")
    result = sh(
        f"BREW_PREFIXES='{box.prefix}'\nOS=macos\nensure_pkg_manager || echo SKIPPED",
        path=box.path,
        env={"HOME": str(box.home)},
        no_terminal=True,
    )

    assert "SKIPPED" in result.stdout, result.stdout
    assert box.calls == [], box.calls
    assert box.lines("homebrew-calls") == []


def test_an_account_that_is_not_an_administrator_is_told_so_and_never_asked(
    tmp_path: Path,
) -> None:
    """(e) on a Mac: an account outside the admin group could type its password and still be
    refused, so it is not asked; Homebrew is skipped in words and the install goes on.
    Fails on rc/0.10.3, which ran Homebrew's installer to fail on it."""
    box = machine(tmp_path, "macos", admin=False)
    run = at_a_terminal(
        whole_run(box),
        box,
        answers=[("Install Homebrew?", b"y\n"), (EXTRA_QUESTION, b"n\n")],
        at_most={"Password:": 0},
    )

    assert not run.unanswered, run.output
    assert run.status == 0, run.output
    assert "tester is not an administrator here, so skipping Homebrew" in run.output
    assert box.calls == ["-n true"], box.calls
    assert box.lines("homebrew-calls") == [], "Homebrew's installer ran anyway"
    assert "Open rlx with" in run.output, "the install did not go on"


def test_a_linux_account_sudo_refuses_is_told_so_and_never_asked(tmp_path: Path) -> None:
    """(e) through apt: sudo says, with no password, that this account may not use it.
    Fails on rc/0.10.3, which asked anyway (and would have been refused after)."""
    box = machine(tmp_path, "linux", admin=False)
    run = at_a_terminal(LINUX_SYSTEM, box, at_most={"Password:": 0})

    assert run.status == 0, run.output
    assert "AFTER state=no" in run.output, run.output
    assert (
        "tester cannot install system packages here (sudo refuses it), so skipping the "
        "packages apt would install" in run.output
    ), run.output
    assert box.calls == ["-n true", "-n -l"], box.calls


#: Said before the prompt to an account in none of the groups that grant sudo.
NO_SUDO_GROUP = "tester is in none of the sudo, wheel or admin groups, so sudo may refuse it"
#: Said for any password sudo would not take, whichever the reason.
NOT_ACCEPTED = "sudo did not accept it (a wrong password, or tester may not use sudo here)"


@pytest.mark.parametrize(
    ("groups", "answer", "taken"),
    [
        ("tester users", PASSWORD.encode() + b"\n", True),
        ("tester users", PASSWORD.encode() + b"\n", False),
        ("tester users", b"\x03", False),
        ("tester sudo", PASSWORD.encode() + b"\n", True),
        ("tester wheel", PASSWORD.encode() + b"\n", True),
    ],
    ids=[
        "in-no-sudo-group-let-in",
        "in-no-sudo-group-refused",
        "in-no-sudo-group-ctrl-c",
        "sudo",
        "wheel",
    ],
)
def test_a_linux_account_sudo_says_nothing_about_is_asked_once_and_told_first_if_in_no_group(
    tmp_path: Path, groups: str, answer: bytes, taken: bool
) -> None:
    """(e) through apt, where sudo says only that a password is required, as many a sudo
    tells a non-sudoer until one is typed (review of #754, the tester's #7410 item 4).

    The groups cannot decide it (the manager's ruling on #754, revising #7412 (b)): sudo
    may be granted to the account by name, or ask for root's password whoever runs it
    (openSUSE's targetpw). So the account is asked once, as any other. One in none of the
    groups the distributions grant sudo to (sudo, wheel, admin) is told so first, in one
    plain line; Ctrl-C still declines; and a password sudo then refuses is said to be
    either wrong or not one this account may use sudo with. One in sudo (Debian, Ubuntu)
    or wheel (Fedora, Arch, Alpine) is asked with no such line. The in-no-sudo-group cells
    fail on 311c1999, which skipped them unasked."""
    box = machine(tmp_path, "linux", groups=groups)
    in_no_group = "sudo" not in groups.split() and "wheel" not in groups.split()
    if answer.endswith(b"\n") and not taken:
        (box.state / "refused-after-password").write_text("", encoding="utf-8")
    run = at_a_terminal(
        LINUX_SYSTEM, box, answers=[("Password:", answer)], at_most={"Password:": 1}
    )

    assert not run.unanswered, run.output
    assert run.status == 0, run.output
    assert box.calls[:2] == ["-n true", "-n -l"], box.calls
    assert box.asked == ["-v"], box.calls
    if in_no_group:
        assert _in_order(run.output, NO_SUDO_GROUP, APT_WHY, "Password:"), run.output
        assert run.output.count(NO_SUDO_GROUP) == 1, run.output
    else:
        assert NO_SUDO_GROUP not in run.output, run.output
    if taken:
        assert "AFTER state=ok" in run.output, run.output
        # The stand-in sudo records what it is handed, and never runs it.
        assert "-n apt-get install -y tmux" in box.calls, box.calls
        assert box.calls[-1] == "-k", box.calls
        return
    assert "AFTER state=no" in run.output, run.output
    assert box.lines("apt-calls") == [], "apt ran anyway"
    assert not [call for call in box.calls if "apt-get" in call], box.calls
    assert "-k" not in box.calls  # nothing was opened, so nothing to drop
    if answer == b"\x03":
        assert "no password given, so skipping the packages apt would install" in run.output
    else:
        assert f"{NOT_ACCEPTED}, so skipping the packages apt would install" in run.output, (
            run.output
        )


@pytest.mark.parametrize("kernel", ["macos", "linux"])
def test_three_wrong_passwords_skip_what_needed_rights_and_the_install_goes_on(
    tmp_path: Path, kernel: str
) -> None:
    """(f) sudo's own three tries, and no fourth from anything after. Fails on rc/0.10.3:
    the Mac never asked, and Linux asked again for the next package."""
    box = machine(tmp_path, kernel)
    wrong = [("Password:", b"not-it\n")] * 3
    if kernel == "macos":
        snippet = whole_run(box)
        answers = [("Install Homebrew?", b"y\n"), *wrong, (EXTRA_QUESTION, b"n\n")]
    else:
        snippet, answers = LINUX_SYSTEM, wrong
    run = at_a_terminal(snippet, box, answers=answers, at_most={"Password:": 3}, timeout=30)

    assert not run.unanswered, run.output
    assert run.status == 0, run.output
    assert f"{NOT_ACCEPTED}, so skipping" in run.output, run.output
    assert box.asked == ["-v"], box.calls
    assert "-k" not in box.calls  # nothing was opened, so nothing to drop
    if kernel == "macos":
        assert box.lines("homebrew-calls") == []
        assert "Open rlx with" in run.output
    else:
        assert "AFTER state=no" in run.output
        assert "could not install git" in run.output
    assert run.left_behind == [], run.left_behind


def test_saying_no_to_homebrew_asks_for_no_password(tmp_path: Path) -> None:
    """(g) The person declines the step that needs rights: no line, no prompt, no sudo."""
    box = machine(tmp_path, "macos")
    run = at_a_terminal(
        whole_run(box),
        box,
        answers=[("Install Homebrew?", b"n\n"), (EXTRA_QUESTION, b"n\n")],
        at_most={"Password:": 0},
    )

    assert not run.unanswered, run.output
    assert run.status == 0, run.output
    assert box.calls == [], box.calls
    assert MAC_WHY not in run.output
    assert "Open rlx with" in run.output


@pytest.mark.parametrize("kernel", ["macos", "linux"])
def test_ctrl_c_at_the_password_prompt_declines_and_the_install_goes_on(
    tmp_path: Path, kernel: str
) -> None:
    """(g) Ctrl-C at sudo's prompt says no to it: what needed rights is skipped in words,
    and the rest of the install runs, where before it ended the whole installer."""
    box = machine(tmp_path, kernel)
    if kernel == "macos":
        snippet = whole_run(box)
        answers = [("Install Homebrew?", b"y\n"), ("Password:", b"\x03"), (EXTRA_QUESTION, b"n\n")]
    else:
        snippet, answers = LINUX_SYSTEM, [("Password:", b"\x03")]
    run = at_a_terminal(snippet, box, answers=answers, at_most={"Password:": 1})

    assert not run.unanswered, run.output
    assert run.status == 0, run.output
    assert "no password given, so skipping" in run.output, run.output
    assert box.asked == ["-v"], box.calls
    if kernel == "macos":
        assert box.lines("homebrew-calls") == []
        assert "Open rlx with" in run.output
    else:
        assert "AFTER state=no" in run.output
    assert run.left_behind == [], run.left_behind


# ---------------------------------------------------------------------------
# (h) --dry-run never asks
# ---------------------------------------------------------------------------


def test_a_dry_run_on_a_mac_says_it_would_ask_once_and_calls_no_sudo(tmp_path: Path) -> None:
    """(h) A dry run is how a careful person reads the script: it must ask nothing."""
    box = machine(tmp_path, "macos")
    run = at_a_terminal(
        whole_run(box, "--dry-run"),
        box,
        answers=[("Install Homebrew?", b"y\n"), (EXTRA_QUESTION, b"n\n")],
        at_most={"Password:": 0},
    )

    assert not run.unanswered, run.output
    assert run.status == 0, run.output
    assert _in_order(run.output, "would ask:", MAC_WHY, "would run: the Homebrew installer")
    assert box.calls == [], box.calls
    assert box.lines("homebrew-calls") == []


def test_a_dry_run_on_linux_says_it_would_ask_once_and_calls_no_sudo(tmp_path: Path) -> None:
    box = machine(tmp_path, "linux")
    result = sh(
        "DRY_RUN=1\n" + LINUX_SYSTEM, path=box.path, env={"HOME": str(box.home)}, no_terminal=True
    )

    assert result.stdout.count("would ask:") == 1, result.stdout
    assert "would run: sudo apt-get install -y tmux" in result.stdout, result.stdout
    assert "would run: sudo apt-get install -y git" in result.stdout, result.stdout
    assert box.calls == [], box.calls


# ---------------------------------------------------------------------------
# (i) the keep-alive never outlives the installer
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("shell", list(SHELLS))
def test_ctrl_c_during_a_later_step_stops_the_keep_alive_and_drops_sudo(
    tmp_path: Path, shell: str
) -> None:
    """(i) Ctrl-C while brew installs tmux: the keep-alive ignores Ctrl-C (any background
    job of a script does), so the installer's own INT trap must stop it."""
    box = machine(tmp_path, "macos", shell=_shell(shell))
    (box.state / "brew-blocks").write_text("", encoding="utf-8")
    run = at_a_terminal(
        whole_run(box),
        box,
        answers=[
            ("Install Homebrew?", b"y\n"),
            ("Password:", PASSWORD.encode() + b"\n"),
            ("BREW-RUNNING", b"\x03"),
        ],
        at_most={"Password:": 1},
    )

    assert not run.unanswered, run.output
    assert run.status == 130, run.output
    assert box.calls[-1] == "-k", box.calls
    assert run.left_behind == [], f"left running after Ctrl-C: {run.left_behind}"


#: sudo opened (already cached: no terminal needed), with the keep-alive's cadence.
_OPENED = (
    'SUDO_REFRESH_SECONDS={every}\nOS=linux\nsudo_once "why" "what"\necho "keeper=$SUDO_KEEPER"\n'
)


def _no_terminal_run(
    box: Machine, ending: str, *, every: int = 1
) -> tuple[subprocess.CompletedProcess[str], int]:
    """sudo opened, then `ending`. Its own session, so everything it started shares its
    process group. Bounded well inside `sh()`'s own timeout: a keep-alive that holds the
    installer's output (#754 under dash) holds the run until then."""
    result = sh(
        'echo "group=$$"\n' + _OPENED.format(every=every) + f"{ending}\necho SURVIVED\n",
        path=box.path,
        env={"HOME": str(box.home)},
        no_terminal=True,
        shell=box.shell,
        timeout=40,
    )
    group = re.search(r"group=(\d+)", result.stdout)
    assert group, result.stdout + result.stderr
    return result, int(group.group(1))


@pytest.mark.parametrize("shell", list(SHELLS))
@pytest.mark.parametrize(
    ("ending", "status"),
    [
        ('die "something failed"', 1),
        ("false", 1),  # `set -e`
        ("kill -TERM $$", 143),
        ("kill -HUP $$", 129),
        ("kill -INT $$", 130),
        ("exit 0", 0),
    ],
    ids=["die", "set-e", "TERM", "HUP", "INT", "exit"],
)
def test_however_the_installer_ends_the_keep_alive_stops_and_sudo_is_dropped(
    tmp_path: Path, ending: str, status: int, shell: str
) -> None:
    """(i) A failure, a signal or a plain end: the EXIT trap stops the loop and runs `sudo -k`.
    Each straight after sudo opened, the moment the keep-alive may not have set its trap
    yet: under dash its TERM was lost there, and `sudo_done` waited on it for good (review
    of #754). Its sleep goes with it: at a 5 s cadence, one left behind is still there 2 s
    later."""
    box = machine(tmp_path, "linux", cached=True, shell=_shell(shell))
    result, group = _no_terminal_run(box, ending, every=5)

    assert re.search(r"keeper=\d+", result.stdout), result.stdout + result.stderr
    assert "SURVIVED" not in result.stdout
    assert result.returncode == status, result.stdout + result.stderr
    assert box.calls[-1] == "-k", box.calls
    assert _left_behind(group, within=2.0) == [], "the keep-alive or its sleep outlived it"


@pytest.mark.parametrize("shell", list(SHELLS))
@pytest.mark.parametrize(
    ("ending", "status"),
    [("kill -INT $$", 130), ("kill -TERM $$", 143), ("exit 0", 0)],
    ids=["INT", "TERM", "exit"],
)
def test_a_sleep_no_term_reaches_still_ends_with_the_keep_alive(
    tmp_path: Path, ending: str, status: int, shell: str
) -> None:
    """IN1c (CI on #766, [INT-dash]): the keep-alive was gone and its `sleep 5` was not. The
    keep-alive stopped its sleep with a TERM. One sent as that sleep was being started
    reached a child that still had the keep-alive's own trap, which swallowed it; the sleep
    then ran its whole length. Sent at once, about half are lost under dash and bash. That
    window is a few microseconds wide, so here the sleep is one no TERM reaches (it ignores
    TERM), every time: the keep-alive must still end it, and not end before it has. It is
    in its sleep when the installer ends (a second in, at a 5 s cadence), so one left
    behind is still there 2 s later."""
    box = machine(tmp_path, "linux", cached=True, shell=_shell(shell))
    real = (box.bin / "sleep").resolve()
    (box.bin / "sleep").unlink()
    _write(box.bin / "sleep", f"#!/bin/sh\ntrap '' TERM\nexec '{real}' \"$@\"\n")
    result, group = _no_terminal_run(box, f"sleep 1\n{ending}", every=5)

    assert re.search(r"keeper=\d+", result.stdout), result.stdout + result.stderr
    assert "SURVIVED" not in result.stdout
    assert result.returncode == status, result.stdout + result.stderr
    assert box.calls[-1] == "-k", box.calls
    assert _left_behind(group, within=2.0) == [], "the keep-alive's sleep outlived it"


def _environment(box: Machine) -> dict[str, str]:
    """What `sh()` hands install.sh, on this box's PATH and HOME."""
    environment = dict(os.environ)
    environment.update(
        {
            "AISQUARE_INSTALL_LIB": "1",
            "NO_COLOR": "1",
            "AISQUARE_INSTALL_NO_HANDOFF": "1",
            "AISQUARE_INSTALL_VERSION": "9.9.9",
            "PATH": box.path,
            "HOME": str(box.home),
        }
    )
    return environment


def _read_until_closed(fd: int, within: float) -> tuple[str, bool]:
    """What `fd` gives until every process holding its other end has closed it, and whether
    that came within `within` seconds."""
    data = b""
    deadline = time.monotonic() + within
    while (left := deadline - time.monotonic()) > 0:
        ready, _, _ = select.select([fd], [], [], left)
        if not ready:
            break
        chunk = os.read(fd, 4096)
        if not chunk:
            return data.decode(errors="replace"), True
        data += chunk
    return data.decode(errors="replace"), False


@pytest.mark.parametrize("shell", list(SHELLS))
def test_the_keep_alive_refreshes_and_ends_itself_when_the_installer_is_killed_outright(
    tmp_path: Path, shell: str
) -> None:
    """(i) SIGKILL runs no trap at all. The keep-alive refreshes while the installer lives;
    its next wake-up finds its parent is no longer the installer, and it drops sudo
    (`sudo -k`) itself and ends (review of #754, MINOR 3).

    Its parent, not `kill -0`: a killed installer stays a zombie until what started it
    reaps it, and `kill -0` finds a zombie (review of #754, MAJOR 1). So here the zombie
    stays unreaped until the keep-alive has gone. Nor does the keep-alive hold the
    installer's output: the pipe reading it ends with the kill."""
    box = machine(tmp_path, "linux", cached=True, shell=_shell(shell))
    calls = box.state / "sudo-calls"
    snippet = (
        _OPENED.format(every=1)
        # Waits on the refresh itself, bounded, before the kill.
        + f"tries=0\nuntil grep -q -x -e '-n -v' '{calls}' "
        + '|| [ "$tries" -ge 20 ]; do tries=$((tries + 1)); sleep 1; done\n'
        + "kill -KILL $$\necho SURVIVED\n"
    )
    installer = subprocess.Popen(
        [box.shell, "-c", f'. "{SCRIPT}"\n{snippet}'],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=_environment(box),
        start_new_session=True,
    )
    try:
        assert installer.stdout is not None
        output, closed = _read_until_closed(installer.stdout.fileno(), within=40)
        left = _left_behind(installer.pid)  # its leader, the zombie, is not listed
        last = box.calls[-1] if box.calls else ""
    finally:
        # Anything still in the group; macOS refuses a group of a zombie alone (EPERM).
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(installer.pid, signal.SIGKILL)
        installer.wait(timeout=10)
        if installer.stdout is not None:
            installer.stdout.close()

    assert closed, f"the installer's output was held open after the kill: {output}"
    assert installer.returncode == -signal.SIGKILL, output
    assert "SURVIVED" not in output
    assert "-n -v" in box.calls, f"the keep-alive never refreshed: {box.calls}"
    assert left == [], "the keep-alive outlived a killed installer"
    assert last == "-k", f"sudo was left open: {box.calls}"


@pytest.mark.parametrize("shell", list(SHELLS))
@pytest.mark.parametrize("answering", ["at once", "slowly"])
def test_a_refresh_sudo_refuses_ends_the_refreshing_and_sudo_done_still_ends_the_keep_alive(
    tmp_path: Path, answering: str, shell: str
) -> None:
    """(i) sudo's cache goes mid-run (its own timeout, or a `sudo -k` elsewhere in the
    session), so the next refresh is refused. The keep-alive stays, refreshing nothing more
    and still watching its parent, until `sudo_done` ends it. Had it ended at the refusal,
    the installer would have reaped it unseen, and `sudo_done` would have signalled its PID,
    by then free for any other program to take, and KILLed that 3 s later (review of #754,
    MINOR 1). Fails on 311c1999, where it ended at the refused refresh.

    The cache goes once sudo has ANSWERED a refresh, not once the call is seen. sudo records
    a call before it reads its cache, so a cache gone at the sight of the first call could
    refuse that one: the keep-alive then rightly refreshed no more, and this waited for a
    second refresh that never came (IN1d: CI on #826, [dash], a loaded runner).
    `slowly` holds every answer half a second after its call, so that window is open on
    every run."""
    box = machine(tmp_path, "linux", cached=True, shell=_shell(shell))
    if answering == "slowly":
        (box.state / "answers-slowly").write_text("0.5\n", encoding="utf-8")
    calls = box.state / "sudo-calls"
    answers = box.state / "sudo-answers"
    ending = (
        f"refreshes() {{ grep -c -x -e '-n -v' '{calls}' || true; }}\n"
        # Until sudo has answered a refresh so ($1: accepted, refused), bounded.
        "answered() { tries=0; "
        f'until grep -q -x -e "$1 -n -v" \'{answers}\' || [ "$tries" -ge 100 ]; '
        "do tries=$((tries + 1)); sleep 0.1; done; }\n"
        "answered accepted\n"
        # sudo's cache runs out: the stand-in's is a file.
        f"rm -f '{box.state / 'cached'}'\n"
        # A refresh that starts after that, so is refused.
        "answered refused\n"
        "refused=$(refreshes)\n"
        "sleep 3\n"  # three more of its 1 s rounds
        "jobs >/dev/null\n"
        'kill -0 "$SUDO_KEEPER" 2>/dev/null && echo "after-the-refusal=there"\n'
        'echo "refreshes=$refused,$(refreshes)"\n'
        "keeper=$SUDO_KEEPER\n"
        "sudo_done\n"
        "jobs >/dev/null\n"
        'kill -0 "$keeper" 2>/dev/null || echo "after-sudo-done=gone"\n'
    )
    result, group = _no_terminal_run(box, ending, every=1)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "SURVIVED" in result.stdout, result.stdout + result.stderr
    refreshed = [answer for answer in box.answers if answer.endswith(" -n -v")]
    assert refreshed[:1] == ["accepted -n -v"], f"no refresh was accepted first: {box.answers}"
    assert "refused -n -v" in refreshed, f"no refresh was refused: {box.answers}"
    counted = re.search(r"refreshes=(\d+),(\d+)", result.stdout)
    assert counted, result.stdout
    assert "after-the-refusal=there" in result.stdout, "it ended at the refused refresh"
    assert counted.group(1) == counted.group(2), f"it refreshed after a refusal: {box.calls}"
    assert "after-sudo-done=gone" in result.stdout, result.stdout
    assert box.calls[-1] == "-k", box.calls
    assert _left_behind(group, within=2.0) == [], "the keep-alive or its sleep outlived it"


#: A sleep that takes whole seconds only, as BusyBox's can be built.
_WHOLE_SECONDS_SLEEP = """#!/bin/sh
case "$1" in
    '' | *[!0-9]*)
        echo "sleep: invalid number '$1'" >&2
        exit 1
        ;;
esac
exec '@SLEEP@' "$1"
"""


def _marked(fd: int, markers: Sequence[str], within: float) -> tuple[str, dict[str, float]]:
    """What `fd` gives until it closes, and when each of `markers` first came through it."""
    data = b""
    seen: dict[str, float] = {}
    deadline = time.monotonic() + within
    while (left := deadline - time.monotonic()) > 0:
        ready, _, _ = select.select([fd], [], [], left)
        if not ready:
            break
        chunk = os.read(fd, 4096)
        now = time.monotonic()
        if not chunk:
            break
        data += chunk
        text = data.decode(errors="replace")
        seen.update({marker: now for marker in markers if marker not in seen and marker in text})
    return data.decode(errors="replace"), seen


def _ignore_term() -> None:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)


@pytest.mark.parametrize("sleep", ["fractions", "whole-seconds"])
@pytest.mark.parametrize("ignored", [False, True], ids=["control", "TERM-ignored"])
@pytest.mark.parametrize("shell", list(SHELLS))
def test_sudo_done_ends_a_keep_alive_that_ignores_term_within_5_s_on_any_sleep(
    tmp_path: Path, shell: str, ignored: bool, sleep: str
) -> None:
    """(i) The stop's bound (review of #754: #7448 NIT 2, #7453 NIT 5, the manager's #7454
    recipe). The installer starts with TERM ignored (SIG_IGN before its exec), which the
    keep-alive inherits and its trap cannot take back (no shell traps a signal ignored on
    entry), so `sudo_done`'s TERMs do nothing: once 3 s have been slept it sends KILL, and
    the install goes on with the keep-alive gone and sudo dropped, in under 5 s. Counted in
    time slept, so where sleep takes whole seconds only that holds too; on 311c1999 it was
    30 tries of a second each. The control (TERM heard) ends it at once."""
    box = machine(tmp_path, "linux", cached=True, shell=_shell(shell))
    if sleep == "whole-seconds":
        real = (box.bin / "sleep").resolve()
        (box.bin / "sleep").unlink()
        _write(box.bin / "sleep", _WHOLE_SECONDS_SLEEP.replace("@SLEEP@", str(real)))
    program = (
        f'. "{SCRIPT}"\n'
        + _OPENED.format(every=2)
        + "keeper=$SUDO_KEEPER\n"
        + "echo STOPPING\n"
        + "sudo_done\n"
        + 'echo "STOPPED state=$SUDO_STATE"\n'
        + 'kill -0 "$keeper" 2>/dev/null || echo "after-sudo-done=gone"\n'
    )
    installer = subprocess.Popen(
        [box.shell, "-c", program],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=_environment(box),
        start_new_session=True,
        preexec_fn=_ignore_term if ignored else None,
    )
    try:
        assert installer.stdout is not None
        output, seen = _marked(installer.stdout.fileno(), ["STOPPING", "STOPPED"], within=60)
        installer.wait(timeout=10)
        # A KILLed keep-alive's sleep (2 s here) ends by itself.
        left = _left_behind(installer.pid, within=4.0)
    finally:
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(installer.pid, signal.SIGKILL)
        if installer.poll() is None:
            installer.wait(timeout=10)
        if installer.stdout is not None:
            installer.stdout.close()

    assert installer.returncode == 0, output
    assert "STOPPED state=done" in output, output
    assert "after-sudo-done=gone" in output, f"sudo_done left the keep-alive running: {output}"
    assert box.calls[-1] == "-k", box.calls
    assert left == [], left
    took = seen["STOPPED"] - seen["STOPPING"]
    if ignored:
        assert 2.5 <= took < 5, f"sudo_done took {took:.1f}s, not about 3 s and then KILL"
    else:
        assert took < 2.5, f"a keep-alive that heard the TERM took {took:.1f}s to stop"


# ---------------------------------------------------------------------------
# (j) the password never reaches the script
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kernel", ["macos", "linux"])
def test_the_password_reaches_no_environment_output_log_or_variable(
    tmp_path: Path, kernel: str
) -> None:
    """(j) With --verbose (the most it ever prints), the password typed at sudo's prompt is
    nowhere: not in what the run printed, not in the environment any command it started
    was given (sudo, Homebrew's installer, brew), not in any of the installer's variables."""
    box = machine(tmp_path, kernel)
    vars_file = box.state / "installer-vars"
    snapshot = f"handoff() {{ set >'{vars_file}'; exit 0; }}\n"
    if kernel == "macos":
        snippet = whole_run(box, "--verbose", before=snapshot)
        answers = [
            ("Install Homebrew?", b"y\n"),
            ("Password:", PASSWORD.encode() + b"\n"),
            (EXTRA_QUESTION, b"n\n"),
        ]
    else:
        snippet = "VERBOSE=1\n" + LINUX_SYSTEM + f"set >'{vars_file}'\n"
        answers = [("Password:", PASSWORD.encode() + b"\n")]
    run = at_a_terminal(snippet, box, answers=answers, at_most={"Password:": 1})

    assert not run.unanswered, run.output
    assert run.status == 0, run.output
    assert box.asked == ["-v"], box.calls  # it was typed, and taken
    assert vars_file.exists(), run.output
    places = {
        "the run's output": run.output,
        "the environment sudo got": box.read("sudo-env"),
        "the environment Homebrew's installer got": box.read("homebrew-env"),
        "the environment brew got": box.read("brew-env"),
        "the installer's variables": vars_file.read_text(encoding="utf-8"),
    }
    assert places["the environment sudo got"], "the stand-in sudo recorded nothing"
    leaked = [where for where, text in places.items() if PASSWORD in text]
    assert not leaked, f"the password reached {leaked}"


def test_the_script_never_takes_a_password_itself(source_text: str) -> None:
    """(j), written down: no `sudo -S` (stdin), no askpass, and `sudo -v` only with the
    terminal for its input, so sudo asks for itself."""
    code = [
        line.split("#", 1)[0]
        for line in source_text.splitlines()
        if not line.lstrip().startswith("#")
    ]
    # Each `sudo` and the options right after it (a hint such as `sudo pacman -S` is
    # pacman's -S, not sudo's).
    calls = [
        (line, match.group(1).split())
        for line in code
        for match in re.finditer(r"\bsudo((?:\s+-[-\w]+)*)", line)
    ]
    assert any(options == ["-v"] for _, options in calls), "the scan found no sudo -v"
    for line, options in calls:
        for option in options:
            assert option not in ("--stdin", "--askpass"), line
            assert option.startswith("--") or not {"S", "A"} & set(option[1:]), line
    assert "SUDO_ASKPASS" not in "\n".join(code)
    prompts = [line for line in code if re.search(r"\bsudo -v\b", line)]
    assert prompts and all("</dev/tty" in line for line in prompts), prompts
