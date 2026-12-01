"""Clone a GitHub repository for the sidebar's + ▸ *Clone from GitHub* (#95, the owner's sandbox
feedback F on 0.10.2).

What the person pastes (``owner/repo``, an https link or an SSH link) is read into a
:class:`Repo` (:func:`parse_repo`); the folder it lands in is the repository's name inside the
folder they picked (:func:`target_folder`), refused when it is there already and not empty
(:func:`target_refusal`). :class:`Cloning` then tries SSH first and HTTPS next
(:func:`attempts`). A failed attempt's partial folder is removed before the next one.

Nothing here ever waits on a prompt, and nothing loosens a check:

- git runs with ``GIT_TERMINAL_PROMPT=0`` (:func:`core.spawn.git_env`), no askpass program
  (``GIT_ASKPASS`` empty, ``SSH_ASKPASS_REQUIRE=never``) and Git Credential Manager told not
  to open a window (``GCM_INTERACTIVE=never``). A stored credential still answers, as it does
  for the person's own git.
- ssh runs with ``BatchMode=yes`` after the person's own ssh command (``GIT_SSH_COMMAND`` or
  ``core.sshCommand``, else ``ssh``), so their keys and config still apply. Host-key checking
  is left exactly as their ssh has it: an unknown host fails the SSH attempt, and HTTPS is
  tried next.
- git runs as every git rlx runs (``core.workspace.git_argv``: no hook, no file-system
  monitor), in a session of its own with no terminal (POSIX) or a process group of its own
  (Windows), so :meth:`Cloning.cancel` ends it and everything it started: asked first
  (SIGTERM), then killed :data:`CANCEL_GRACE` seconds on, whatever still holds its output.
- What git says goes to the log, but for its advice (``hint:``, and a line that quotes a git
  command to run): rlx's app names no command (R13). In the app, a line that names a command,
  a flag or a key (the ssh command rlx gives git, when ssh cannot start) is said in rlx's
  words (:func:`said_in_the_app`); at a shell it stays whole.
"""

from __future__ import annotations

import contextlib
import os
import re
import signal
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO
from urllib.parse import urlsplit

from aisquare.core import cachedir
from aisquare.core import program as prog
from aisquare.core.spawn import git_env
from aisquare.core.workspace import git_argv
from aisquare.services.board_words import NAMES_A_COMMAND

GITHUB = "github.com"

PASTE_HINT = "Paste a GitHub repository: owner/repo, or its https or SSH link."
"""What the repository box asks for, and what a paste it cannot read is told."""


def tip(host: str = GITHUB) -> str:
    """The one tip a clone that failed both ways shows, worded for ``host`` (GitHub, or the
    other host a link named). It names no command (R13)."""
    where = "GitHub" if host == GITHUB else host
    return f"Tip: add an SSH key to your account on {where}, or sign in to {where} with its CLI."


NO_GIT = "Git is not installed on this computer, so nothing can be cloned."

SSH_OPTIONS = "-o BatchMode=yes -o ConnectTimeout=15"
"""What every SSH attempt adds to the person's ssh command: no prompt of any kind (a
passphrase, a password, an unknown host's key), and a blocked port 22 given up on in seconds
rather than minutes. Never an option that loosens host-key checking."""

CANCEL_GRACE = 5.0
"""Seconds a cancelled git, and all it started, has to end on its own before it is killed."""

_SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}")
"""An owner or a repository name: GitHub's letters, never a leading ``-`` (an option to git)
or ``.`` (``..``, a hidden folder)."""

_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
_HOST = re.compile(rf"{_LABEL}(?:\.{_LABEL})*")
"""A host name, as a link names it: letters, digits and inner hyphens, dot-separated."""

_ADVICE = re.compile(r"""^hint:|['"`]git [a-z]""")
"""A line of git's that tells the person what to run (``retry with 'git restore …'``): kept out
of the log, as the app names no command (R13)."""

_SECTIONS = (
    "branch", "core", "credential", "fetch", "gc", "gpg", "http", "include", "includeIf", "init",
    "lfs", "pack", "protocol", "pull", "push", "receive", "remote", "safe", "ssh", "submodule",
    "transfer", "uploadpack", "url", "user",
)  # fmt: skip
"""git's config sections a setting's key starts with (``git help config``)."""

_SETTING_KEY = (
    rf"(?:{'|'.join(_SECTIONS)})\.(?:[^\s'.]+\.)*"
    r"(?:[a-z]+[A-Z][A-Za-z]*|helper|name|email|url|proxy|editor)"
)
"""A setting's key: one of :data:`_SECTIONS`, a dot, any subsection, and a key that is
camel-cased (``core.sshCommand``, ``url.<base>.insteadOf``) or one of the few common lower-case
ones (``credential.helper``, ``remote.origin.url``). A host (``url.example.com``) is not one."""

_NAMES_A_SETTING = re.compile(
    rf"{NAMES_A_COMMAND.pattern}"
    r"|(?:(?<=[\s\"(])|^)--?[A-Za-z][\w-]*(?=[\s\",;)]|$)"  # a flag on its own: ssh's -o
    r"|(?:(?<=\s)|^)[A-Za-z][\w.-]*=[^\s/'\"]*(?=[\s,;:)]|$)"  # Key=value: BatchMode=yes
    rf"|(?<![\w./-]){_SETTING_KEY}(?![\w/-])"  # a setting's key: core.sshCommand
)
"""What a line of git's (or of the ssh it starts) must not name where the app shows it (R13):
a command (the train's net, ``board_words.NAMES_A_COMMAND``), a flag, a key set to a value, a
setting's key. The ssh command rlx gives git names all of them: ``ssh -o BatchMode=yes …``,
which the shell that starts it puts first in a line saying why it could not (N1 of #6402).

Read by :func:`_names_something` with git's quoted paths and names blanked out, and a flag or a
``Key=value`` only standing alone, so a repository or a folder named ``your.coolRepo``,
``j.smithJr``, ``Work -X`` or ``a=b`` names nothing (the tester's m1 on #733)."""

_QUOTED = re.compile(r"'([^']*)'")
"""What git quotes: a path, a repository's name or URL, a setting's key, a command to run."""

_QUOTED_COMMAND = re.compile(r"(?:ssh-keygen|ssh-add|plink|glab|git|ssh|gh) ")
"""A quoted command of the programs a clone meets (``See 'git --help'``): it still counts."""

_SHELL_PLACE = re.compile(r"(?:line )?\d+")
"""Where the shell that runs ssh for git says its error was (``line 1``, dash's ``1``)."""


def _kept_if_it_names(quoted: re.Match[str]) -> str:
    """A quoted span of git's, as :func:`_names_something` reads it: a setting's key or a
    command stays; a path or a name, whatever its letters, is blanked."""
    inside = quoted.group(1)
    if re.fullmatch(_SETTING_KEY, inside) or _QUOTED_COMMAND.match(inside):
        return quoted.group(0)
    return "''"


def _names_something(text: str) -> bool:
    """Whether ``text`` names a command, a flag, a key or a ``Key=value``
    (:data:`_NAMES_A_SETTING`), read outside git's quoted paths and names."""
    return _NAMES_A_SETTING.search(_QUOTED.sub(_kept_if_it_names, text)) is not None


_FAILED = re.compile(r"^(fatal|error):")

_SCP = re.compile(r"(?P<user>[A-Za-z0-9_.-]+)@(?P<host>[^:/\s]+):(?P<path>[^\s]+)")
"""git's short SSH form, ``git@github.com:owner/repo.git``."""


GIT_SAID_MORE = "(a line here names a command or a setting, which rlx leaves out)"
"""The app's line for one of git's, or its ssh's, that is nothing but a command or a setting, or
nothing but one with a word before it (``fatal``, ``git``) (R13)."""


def said_in_the_app(line: str, ssh_command: str = "") -> str:
    """git's ``line`` as the app's clone log says it (R13, N1 of #6402): whole when it names no
    command, flag or key (:func:`_names_something`), else in rlx's words.

    A line that holds ``ssh_command`` (the ``GIT_SSH_COMMAND`` rlx gave git) is the shell that
    runs it saying why it could not: "SSH could not start", then the shell's reason after the
    command (``/usr/bin/ssh: Operation not permitted``, ``nossh: not found``). Any other keeps
    the parts of it (between ``": "``) that name nothing, when one of them says something (a
    phrase, not a lone ``fatal`` or ``git``); else :data:`GIT_SAID_MORE`."""
    if not _names_something(line):
        return line
    parts = line.split(": ")
    named = {at for at, part in enumerate(parts) if _names_something(part)}
    if ssh_command and ssh_command in line:
        after = parts[max(named, default=len(parts) - 1) + 1 :]
        why = ": ".join(part for part in after if not _SHELL_PLACE.fullmatch(part))
        if why and not _names_something(why):
            return f"SSH could not start: {why}"
        return "SSH could not start"
    kept = [part for at, part in enumerate(parts) if at not in named]
    plain = ": ".join(kept)
    if not named or not any(" " in part.strip() for part in kept) or _names_something(plain):
        return GIT_SAID_MORE  # never git's level word alone (the tester's n1 on #733)
    return plain


class CloneRefused(ValueError):
    """What was pasted or picked cannot be cloned; the message says why, in plain words."""


@dataclass(frozen=True)
class Repo:
    """A repository on GitHub (or a GitHub Enterprise host named in a link)."""

    owner: str
    name: str
    host: str = GITHUB

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.name}"

    @property
    def ssh_url(self) -> str:
        return f"git@{self.host}:{self.owner}/{self.name}.git"

    @property
    def https_url(self) -> str:
        return f"https://{self.host}/{self.owner}/{self.name}.git"


def parse_repo(text: str) -> Repo:
    """The repository ``text`` names: ``owner/repo``, ``github.com/owner/repo``, an https link
    (a page of the repository's included, e.g. ``…/tree/main``) or an SSH link
    (``git@github.com:owner/repo.git``, ``ssh://git@github.com/owner/repo``).
    :class:`CloneRefused` for anything else."""
    raw = text.strip()
    if not raw or any(character.isspace() for character in raw):
        raise CloneRefused(PASTE_HINT)
    host, path = _host_and_path(raw)
    if not _HOST.fullmatch(host):
        raise CloneRefused(PASTE_HINT)
    parts = [part for part in path.split("/") if part]
    if len(parts) < 2:
        raise CloneRefused(PASTE_HINT)
    owner, name = parts[0], parts[1].removesuffix(".git")
    if not (_SEGMENT.fullmatch(owner) and _SEGMENT.fullmatch(name)):
        raise CloneRefused(PASTE_HINT)
    return Repo(owner=owner, name=name, host=host.lower())


def _host_and_path(raw: str) -> tuple[str, str]:
    scp = _SCP.fullmatch(raw)
    if scp is not None and "://" not in raw:
        return scp["host"], scp["path"]
    if "://" in raw:
        link = urlsplit(raw)
        if link.scheme.lower() not in ("https", "http", "ssh", "git+ssh"):
            raise CloneRefused(PASTE_HINT)
        try:
            port = link.port
        except ValueError:  # a port that is no number
            raise CloneRefused(PASTE_HINT) from None
        if port is not None or not link.hostname:
            raise CloneRefused(PASTE_HINT)
        return link.hostname, link.path
    first, _, rest = raw.partition("/")
    if "." in first and rest:  # github.com/owner/repo: a host first (no owner has a dot)
        return first, rest
    return GITHUB, raw


@dataclass(frozen=True)
class Attempt:
    """One way of cloning: its name in what the person reads (``SSH``), and git's URL."""

    way: str
    url: str


def attempts(repo: Repo) -> list[Attempt]:
    """How :class:`Cloning` tries ``repo``: SSH first, then HTTPS."""
    return [Attempt("SSH", repo.ssh_url), Attempt("HTTPS", repo.https_url)]


def target_folder(parent: Path, repo: Repo) -> Path:
    """Where ``repo`` is cloned when ``parent`` is picked: its name, inside ``parent``."""
    return parent / repo.name


def target_refusal(target: Path) -> str | None:
    """Why ``target`` cannot be cloned into, or ``None``: its parent must be a folder, and it
    must not be there yet, or be an empty folder."""
    if not target.parent.is_dir():
        return f"{target.parent} is not a folder"
    if target.is_symlink() or (target.exists() and not target.is_dir()):
        return f"{target} is already there and is not a folder: pick another folder"
    if target.is_dir() and _holds_anything(target):
        return f"{target} already exists and is not empty: pick another folder"
    return None


def _holds_anything(folder: Path) -> bool:
    try:
        with os.scandir(folder) as listing:
            return next(listing, None) is not None
    except OSError:
        return True  # unreadable: never cloned into


def clone_env(base: Mapping[str, str] | None = None, *, ssh_command: str = "ssh") -> dict[str, str]:
    """The environment every clone attempt runs in (see the module's docstring): git's
    (:func:`core.spawn.git_env`), no prompt from git, an askpass program or Git Credential
    Manager, and ``ssh_command`` with :data:`SSH_OPTIONS`."""
    env = git_env(base)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_ASKPASS"] = ""  # set and empty: git asks no askpass program, its own or ssh's
    env["SSH_ASKPASS_REQUIRE"] = "never"
    env["GCM_INTERACTIVE"] = "never"
    env["GIT_SSH_COMMAND"] = f"{ssh_command} {SSH_OPTIONS}"
    return env


def own_ssh_command(cwd: Path, base: Mapping[str, str] | None = None) -> str:
    """The person's own ssh command, which every SSH attempt keeps: ``GIT_SSH_COMMAND``, else
    git's ``core.sshCommand`` as read in ``cwd``, else ``ssh``."""
    source = os.environ if base is None else base
    named = source.get("GIT_SSH_COMMAND", "").strip()
    if named:
        return named
    try:
        argv = git_argv("config", "--get", "core.sshCommand")
        process = _start(argv, git_env(base), cwd, "stdout")
        out, _ = process.communicate(timeout=10)
    except (OSError, subprocess.SubprocessError):
        return "ssh"
    return out.decode("utf-8", "replace").strip() or "ssh"


@dataclass(frozen=True)
class CloneOutcome:
    """What :meth:`Cloning.run` did: cloned (:attr:`way`), cancelled, or failed (:attr:`error`,
    with each attempt's last word from git in :attr:`failures`)."""

    target: Path
    way: str | None = None
    cancelled: bool = False
    error: str | None = None
    failures: tuple[tuple[str, str], ...] = ()
    left: str | None = None
    """A partial folder that could not be removed, said in words; ``None`` when none was left."""
    exhausted: bool = False
    """Every way was tried, and git failed each: the one :func:`tip` applies."""

    @property
    def ok(self) -> bool:
        return self.way is not None


Tell = Callable[[str], None]


class Cloning:
    """One clone of ``target`` from the first of ``tried`` that works, cancellable from
    another thread (:meth:`cancel`). ``say`` hears each step and each line git ends;
    ``progress`` hears git's progress as it redraws it (``Receiving objects:  45% …``).

    Neither listener can stop the clone: one that raises (the app it shows things in has
    quit) is told nothing more, and the clone still ends its git and removes what it left."""

    def __init__(
        self,
        target: Path,
        tried: Sequence[Attempt],
        *,
        say: Tell,
        progress: Tell | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.target = target
        self.tried = list(tried)
        self._listeners: dict[str, Tell | None] = {"say": say, "progress": progress}
        self._env = env
        self._lock = threading.Lock()
        self._process: subprocess.Popen[bytes] | None = None
        self._killers: list[subprocess.Popen[bytes]] = []
        self._cancelled = False

    @property
    def cancelled(self) -> bool:
        with self._lock:
            return self._cancelled

    def cancel(self) -> None:
        """Stop the clone: no further attempt starts, and the running git (with all it started)
        is asked to end, then killed :data:`CANCEL_GRACE` seconds on if any of it still runs;
        :meth:`run` then removes its partial folder and answers cancelled.

        The kill is on a timer, not after git's output closes: a process of the clone's that
        ignores the ask and holds that pipe open kept the read, and the clone, going for good,
        with *Cancelling…* on screen and a quit waiting on it."""
        with self._lock:
            self._cancelled = True
            process = self._process
        if process is None:
            return
        if sys.platform == "win32":
            if process.poll() is None:
                self._end(process, kill=False)  # taskkill /F /T: a kill already
            return
        # Even when git itself has ended: a process it started can still hold the pipe.
        self._end(process, kill=False)
        killer = threading.Timer(CANCEL_GRACE, self._kill_if_running, args=(process,))
        killer.daemon = True
        killer.start()

    def _kill_if_running(self, process: subprocess.Popen[bytes]) -> None:
        """The cancel's kill, once its grace is over: only while ``process``'s attempt has not
        ended (its git not yet waited for, so its process group is still its own)."""
        with self._lock:
            running = self._process is process
        if running:
            self._end(process, kill=True)

    def _tell(self, which: str, text: str) -> None:
        """The ``say`` or ``progress`` listener hears ``text``, unless it raised before."""
        listener = self._listeners.get(which)
        if listener is None:
            return
        try:
            listener(text)
        except Exception:  # the app it reports to has gone: the clone still cleans up
            self._listeners[which] = None

    def run(self) -> CloneOutcome:
        """Each attempt in turn until one clones; never raises for git's failures."""
        target = self.target
        refused = target_refusal(target)
        if refused is not None:
            return CloneOutcome(target, error=refused)
        env = self._env
        if env is None:
            env = clone_env(ssh_command=own_ssh_command(target.parent))
        failures: list[tuple[str, str]] = []
        for attempt in self.tried:
            if self.cancelled:
                break
            step = f"{attempt.way}: {attempt.url}"
            if failures:
                self._tell("say", f"{failures[-1][0]} did not work; trying {step}")
            else:
                self._tell("say", f"Trying {step}")
            existed = target.is_dir()
            try:
                code, last = self._attempt(attempt.url, env)
            except FileNotFoundError:  # no git to run
                return CloneOutcome(target, error=NO_GIT)
            if code == 0 and not self.cancelled:
                self._tell("say", f"Cloned into {target}")
                return CloneOutcome(target, way=attempt.way, failures=tuple(failures))
            left = _remove_partial(target, existed=existed)
            if self.cancelled:
                return CloneOutcome(target, cancelled=True, failures=tuple(failures), left=left)
            failures.append((attempt.way, last))
            if left is not None:
                return CloneOutcome(target, error=left, failures=tuple(failures), left=left)
        if self.cancelled:
            return CloneOutcome(target, cancelled=True, failures=tuple(failures))
        ways = " or ".join(way for way, _ in failures) or "any way"
        return CloneOutcome(
            target,
            error=f"Could not clone it over {ways}.",
            failures=tuple(failures),
            exhausted=bool(failures),
        )

    def _attempt(self, url: str, env: Mapping[str, str]) -> tuple[int | None, str]:
        """One ``git clone``; its exit code (``None`` when it never started) and why it failed
        in git's words: its last ``fatal:`` or ``error:`` line, else its last line. Raises
        ``FileNotFoundError`` when there is no git."""
        argv = git_argv("clone", "--progress", "--", url, str(self.target))
        with self._lock:
            if self._cancelled:
                return None, ""
            try:
                process = _start(argv, env, self.target.parent, "stderr")
            except FileNotFoundError:
                raise
            except OSError as exc:
                return None, str(exc)
            self._process = process
        last = failed = ""
        ssh = env.get("GIT_SSH_COMMAND", "")
        stream = process.stderr
        if stream is not None:
            for text, redrawn in _segments(stream):
                if redrawn:
                    self._tell("progress", text)
                elif not _ADVICE.search(text):
                    # Whole at a shell; in the app, in rlx's words where it names a command,
                    # a flag or a key (R13, N1 of #6402).
                    shown = prog.shell_advice(text, app=said_in_the_app(text, ssh))
                    last = shown
                    failed = shown if _FAILED.match(text) else failed
                    self._tell("say", shown)
        code = process.wait()  # a cancel's kill is on its own timer (:meth:`cancel`)
        with self._lock:
            self._process = None
            killers, self._killers = self._killers, []
        for killer in killers:
            killer.wait()
        return code, failed or last

    def _end(self, process: subprocess.Popen[bytes], *, kill: bool) -> None:
        """End ``process`` and everything it started."""
        if sys.platform == "win32":
            # Its children (git-remote-https, index-pack) hold the pipe and the partial folder's
            # files open, and ``kill`` reaches git.exe alone: taskkill ends the whole tree.
            try:
                killer = _start(
                    ["taskkill", "/F", "/T", "/PID", str(process.pid)], git_env(), None, None
                )
            except OSError:
                process.kill()
                return
            with self._lock:
                self._killers.append(killer)
            return
        with contextlib.suppress(OSError):  # already gone
            os.killpg(process.pid, signal.SIGKILL if kill else signal.SIGTERM)


def _segments(stream: IO[bytes]) -> Iterator[tuple[str, bool]]:
    """git's stderr as it comes: each piece ended by ``\\r`` (progress it redraws, ``True``)
    or ``\\n`` (a line, ``False``), stripped, empty ones skipped."""
    pending = b""
    while chunk := _read_some(stream):
        pending += chunk
        pieces = re.split(rb"(\r\n|\r|\n)", pending)
        pending = pieces.pop()
        for body, end in zip(pieces[::2], pieces[1::2], strict=True):
            text = body.decode("utf-8", "replace").strip()
            if text:
                yield text, end == b"\r"
    tail = pending.decode("utf-8", "replace").strip()
    if tail:
        yield tail, False


def _read_some(stream: IO[bytes]) -> bytes:
    read1 = getattr(stream, "read1", None)
    return read1(4096) if callable(read1) else stream.read(4096)


def _remove_partial(target: Path, *, existed: bool) -> str | None:
    """Remove what a failed or cancelled attempt left at ``target``: the folder itself when
    the attempt made it, or what is inside when it was there before, empty (a folder the
    person made for it stays). ``None`` when nothing is left; else what is, in words."""
    try:
        if existed:
            for child in list(target.iterdir()):
                if child.is_dir() and not child.is_symlink():
                    cachedir.remove_dir(child)
                else:
                    child.unlink()
        elif target.is_dir() and not target.is_symlink():
            cachedir.remove_dir(target)
    except OSError as exc:
        return f"the partial folder {target} could not be removed: {exc.strerror or exc}"
    return None


def _start(
    argv: Sequence[str], env: Mapping[str, str], cwd: Path | None, read: str | None
) -> subprocess.Popen[bytes]:
    """Every process this module starts: git (a clone, or its ``core.sshCommand`` read) and,
    on Windows, the ``taskkill`` a cancel ends a clone's tree with. No input, ever; ``read``
    names the one output piped back (``stdout`` or ``stderr``), or none."""
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    return subprocess.Popen(
        list(argv),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE if read == "stdout" else subprocess.DEVNULL,
        stderr=subprocess.PIPE if read == "stderr" else subprocess.DEVNULL,
        env=dict(env),
        cwd=cwd,
        # POSIX: a session of its own, so a cancel ends the whole group, and with no
        # controlling terminal ssh has none to prompt on, whatever its options.
        start_new_session=sys.platform != "win32",
        creationflags=flags,
    )
