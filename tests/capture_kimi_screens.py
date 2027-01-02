"""Capture Kimi Code's screens for ``tests/fixtures/agent_screens/kimi.json`` (KB3, #112).

``PYTHONPATH=src python -m tests.capture_kimi_screens <out.json>`` runs the installed ``kimi``
in a tmux server of its own, in a window a fleet window's size (120x40), on the native suite's
loopback model (:class:`tests.test_claude_native.Stub`): a fake key, no account, no login, no
spend. Its home (``KIMI_CODE_HOME``), the user's home and the workspace are a ``mkdtemp``
under ``/var/tmp``, removed after: a developer's ``~/.kimi-code`` is never read. Every proxy
variable names a closed loopback port, so a request for anywhere but the stub fails (Kimi Code
sends loopback past its proxy). The home is a fleet launch's (``KimiAdapter.fleet_settings``:
its variables, its files' defaults, the migration marker).

Each screen is ``capture-pane -p`` once the pane shows what it waits for, its rows to the last
one with text, the workspace's path as ``/work/repo``. What it measures:

- a person's terminal (no ``KIMI_CODE_TRUST_WORKSPACE``), Always Ask: the folder-trust
  question, then the empty prompt, a draft, a turn waiting for the model, mid-answer and
  running an approved command (each seconds apart), each turn done, the approval panel for a
  command, and after a refusal;
- the forced upgrade (the stub's ``client_configs`` naming a minimum above it);
- no model and no login (signed out): its empty prompt, and what a prompt there gets.

``--suggestion <out.json>`` measures its suggestion of the next prompt instead (2.12.0), beside
every draft it could be taken for (:func:`capture_suggestion`).

The states a real account shows (its own model's name, its quota) wait for a signed-in slot.
"""

from __future__ import annotations

import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any

from aisquare.core.agent_adapters import kimi
from aisquare.core.tmux import BUNDLED_CONF
from tests.test_claude_native import Stub, _turn, tool_reply
from tests.test_kimi_native import (
    DEAD_PROXY,
    PROXY_VARS,
    KimiService,
    env_model,
    model_env,
    upgrade_skipped,
)

WIDTH, HEIGHT = 120, 40
SHOWN_WORKSPACE = "/work/repo"


#: ``[[kwrite <path> <text>]]``: Kimi Code's own write call (its ``Write`` takes ``path``,
#: where the stub's ``[[write]]`` sends Claude Code's ``file_path``).
_KWRITE = re.compile(r"\[\[kwrite (\S+) ([^\]]*)\]\]")


class _Configs(KimiService):
    """The native suite's Kimi service (``client_configs``: :attr:`Stub.minimum`), with its own
    write call (:data:`_KWRITE`) and a turn limited :attr:`Stub.limited` times (``[[k429]]``)."""

    def do_POST(self) -> None:
        if self.path.split("?", 1)[0].endswith("/v1/messages"):
            size = int(self.headers.get("content-length") or 0)
            raw = self.rfile.read(size)
            body = json.loads(raw or b"{}")
            turn = _turn(body, self.path)
            limited = getattr(self.server, "limited", 0)
            if body.get("tools") and "[[k429]]" in turn.said and limited > 0:
                self.server.limited = limited - 1  # type: ignore[attr-defined]
                error = {"type": "error", "error": {"type": "rate_limit_error",
                         "message": "native fixture: slow down"}}  # fmt: skip
                self.send_response(429)
                data = json.dumps(error).encode()
                self.send_header("content-type", "application/json")
                self.send_header("retry-after", "4")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            found = _KWRITE.findall(turn.said) if body.get("tools") else []
            if found and not turn.tool_results:
                path, text = found[-1]
                model = str(body.get("model") or "fixture")
                reply = tool_reply(model, "Write", {"path": path, "content": text + "\n"})
                self._reply(body, model, reply, "")
                return
            self.rfile = io.BytesIO(raw)  # the stub reads it again
            self.headers.replace_header("content-length", str(len(raw)))
            super().do_POST()
            return
        super().do_POST()


class Pane:
    """One ``kimi`` in a tmux server of its own."""

    def __init__(
        self,
        outside: Path,
        name: str,
        env: Mapping[str, str],
        args: list[str],
        size: tuple[int, int] = (WIDTH, HEIGHT),
    ):
        self.socket = f"asq-kimi-screens-{os.getpid()}-{name}"
        self.outside = outside
        self.conf = outside / "tmux.conf"
        self.conf.write_text(BUNDLED_CONF, encoding="utf-8")  # a fleet server's own
        command = shlex.join(["kimi", *args])
        self._tmux(
            "new-session", "-d", "-s", "cap", "-x", str(size[0]), "-y", str(size[1]),
            "-c", str(outside / "w"), command, env=env,
        )  # fmt: skip

    def _tmux(self, *args: str, env: Mapping[str, str] | None = None) -> str:
        done = subprocess.run(
            ["tmux", "-L", self.socket, "-f", str(self.conf), *args],
            check=True, text=True, capture_output=True, env=dict(env) if env else None,
        )  # fmt: skip
        return done.stdout

    def rows(self, *, styled: bool = False) -> list[str]:
        """Its rows to the last one with text; ``styled`` with their escapes."""
        kept = ["-e"] if styled else []
        shown = self._tmux("capture-pane", *kept, "-p", "-t", "cap").splitlines()
        while shown and not shown[-1].strip():
            shown.pop()
        return [_masked(row, self.outside) for row in shown]

    def text(self) -> str:
        return "\n".join(self.rows())

    def until(self, check: Callable[[str], bool], what: str, seconds: float = 60) -> list[str]:
        deadline = time.monotonic() + seconds
        while True:
            rows = self.rows()
            if check("\n".join(rows)):
                return rows
            if time.monotonic() >= deadline:
                raise AssertionError(f"{what}:\n" + "\n".join(rows))
            time.sleep(0.3)

    def type(self, text: str) -> None:
        self._tmux("send-keys", "-t", "cap", "-l", text)
        time.sleep(0.4)

    def press(self, *keys: str) -> None:
        self._tmux("send-keys", "-t", "cap", *keys)
        time.sleep(0.4)

    def close(self) -> None:
        subprocess.run(["tmux", "-L", self.socket, "kill-server"], capture_output=True)


#: The scratch folder's path, whole or as Kimi Code shortens it (``…/tmp/asq-kimi-screens-x/w``).
_SCRATCH = re.compile(r"\S*asq-kimi-screens-[A-Za-z0-9_]+(/w\b)?")


def _masked(row: str, outside: Path) -> str:
    """``row`` with the workspace as ``/work/repo`` and the rest of the scratch folder as
    ``/tmp/kimi``, padded back to its width where it was inside a box."""
    masked = _SCRATCH.sub(lambda m: SHOWN_WORKSPACE if m.group(1) else "/tmp/kimi", row)
    if masked != row and row.rstrip().endswith("│"):
        body = masked.rstrip()[:-1].rstrip()
        masked = body.ljust(len(row.rstrip()) - 1) + "│"
    return masked


def _workspace(where: Path) -> None:
    where.mkdir()
    for args in (
        ["init", "-q"],
        ["-c", "user.name=fixture", "-c", "user.email=f@x.invalid", "commit", "-q",
         "--allow-empty", "-m", "init"],
    ):  # fmt: skip
        subprocess.run(["git", "-C", str(where), *args], check=True)


def _home(where: Path) -> None:
    """A home as a fleet launch leaves it (``KimiAdapter.settings_layer``)."""
    where.mkdir()
    (where / "config.toml").write_text("disable_feedback_survey = true\n", encoding="utf-8")
    (where / "tui.toml").write_text("cache_expiry_hint = false\n", encoding="utf-8")
    (where / kimi.NO_MIGRATION).touch()


#: The developer's variables a capture keeps: npm's global prefix, which Kimi Code reads (with
#: ``npm prefix -g``) to decide whether it may draw its forced upgrade (the #855 tester's B3).
KEPT = ("NPM_CONFIG_PREFIX",)


def _env(outside: Path, extra: Mapping[str, str]) -> dict[str, str]:
    """A clean environment: no variable of the developer's but ``PATH`` and :data:`KEPT`
    reaches the pane. Its ``PATH`` has ``kimi``'s folder and ``npm``'s, which differ for an
    install with ``--prefix`` (CI's)."""
    binary = shutil.which("kimi")
    assert binary, "no kimi on PATH"
    npm = shutil.which("npm")
    folders = [str(Path(binary).parent), *([str(Path(npm).parent)] if npm else [])]
    env = {
        "PATH": os.pathsep.join([*dict.fromkeys(folders), "/usr/bin", "/bin"]),
        **{name: os.environ[name] for name in KEPT if name in os.environ},
        "HOME": str(outside / "home"),
        "TERM": "xterm-256color",
        "LANG": "C.UTF-8",
        "KIMI_CODE_HOME": str(outside / "k"),
        "KIMI_DISABLE_TELEMETRY": "1",
        **dict.fromkeys(PROXY_VARS, DEAD_PROXY),
    }
    env.update(extra)
    return env


def capture() -> dict[str, Any]:
    outside = Path(tempfile.mkdtemp(prefix="asq-kimi-screens-", dir="/var/tmp")).resolve()
    shots: dict[str, Any] = {"version": "", "screens": []}

    def shot(what: str, rows: list[str]) -> None:
        shots["screens"].append({"what": what, "rows": rows})
        print(f"--- {what}", "\n".join(rows), sep="\n", flush=True)

    try:
        (outside / "home").mkdir()
        _workspace(outside / "w")
        shown = subprocess.run(["kimi", "--version"], check=True, text=True, capture_output=True)
        shots["version"] = shown.stdout.strip()
        with Stub() as stub:
            stub.RequestHandlerClass = _Configs
            stub.minimum = None  # type: ignore[attr-defined]
            stub.limited = 0  # type: ignore[attr-defined]
            model = {**model_env(stub), **env_model(stub)}  # `kimi` run here, not by rlx
            fleet_env = dict(kimi.LAUNCH_ENV)

            # A person's terminal: the folder not trusted yet, Always Ask.
            _home(outside / "k")
            person = {k: v for k, v in fleet_env.items() if k != "KIMI_CODE_TRUST_WORKSPACE"}
            pane = Pane(outside, "person", _env(outside, {**person, **model}), [])
            try:
                shot("folder trust", pane.until(lambda s: "Trust and continue" in s, "trust"))
                pane.press("Down")
                shot("folder trust, Exit chosen", pane.rows())
                pane.press("Up")
                pane.press("Enter")
                time.sleep(2)
                shot("its empty prompt, fresh", pane.until(lambda s: "│ >" in s, "prompt"))
                pane.type("a draft not sent")
                shot("a draft in its prompt", pane.until(lambda s: "not sent" in s, "draft"))
                pane.press("C-u")
                time.sleep(1)
                shot("its prompt after the draft is cleared", pane.rows())

                # Waiting for the model's first word (the stub holds its answer).
                pane.type("[[hold]]")
                pane.press("Enter")
                for seconds in (1, 3, 8):
                    time.sleep(seconds - (1 if seconds == 1 else 0))
                    shot(f"a turn waiting for the model, {seconds}s in", pane.rows())
                pane.type("a line sent while it works")
                pane._tmux("send-keys", "-t", "cap", "Enter")
                time.sleep(0.3)
                shot("a turn running, a line sent into it", pane.rows())
                stub.release()
                pane.until(lambda s: "heard you: ok" in s, "the line's answer")
                shot("the turn done", pane.until(lambda s: "Worked for" in s, "done"))
                time.sleep(2)
                shot("its empty prompt after a turn", pane.rows())

                # Mid-answer: its first words streamed, the rest held.
                pane.type("[[stall]]")
                pane.press("Enter")
                time.sleep(3)
                shot("a turn mid-answer, 3s in", pane.rows())
                time.sleep(4)
                shot("a turn mid-answer, 7s in", pane.rows())
                stub.release()
                pane.until(lambda s: s.count("Worked for") >= 1 and "stalled" in s, "stall done")
                time.sleep(2)
                shot("the stalled turn done", pane.rows())

                # A command asked for, approved once, running.
                pane.type("[[bash sleep 8; touch made.txt]]")
                pane.press("Enter")
                shot("approval: a command", pane.until(lambda s: "Approve once" in s, "approval"))
                pane.press("Down")
                shot("approval: a command, the second choice", pane.rows())
                pane.press("Up")
                pane.press("Enter")
                time.sleep(2)
                shot("an approved command running, 2s in", pane.rows())
                time.sleep(3)
                shot("an approved command running, 5s in", pane.rows())
                pane.until(lambda s: "native fixture done" in s, "the command's turn", 60)
                time.sleep(2)
                shot("the command's turn done", pane.rows())

                # Refused: a command, and a file.
                pane.type("[[bash touch other.txt]]")
                pane.press("Enter")
                pane.until(lambda s: "Approve once" in s, "approval again")
                pane.press("Escape")
                time.sleep(3)
                shot("after a refused command", pane.rows())
                # A new file's write, which Always Ask lets through on 2.9.0 (measured): no
                # panel, the turn done.
                pane.type("[[kwrite notes.txt hello]]")
                pane.press("Enter")
                pane.until(lambda s: "Used Write" in s, "the write")
                time.sleep(2)
                shot("after a write it let through", pane.rows())

                # Its command menu, opened by a draft's leading slash.
                pane.type("/mo")
                time.sleep(1)
                shot("its command menu under a draft", pane.rows())
                pane.press("C-u")
                pane.press("Escape")
                time.sleep(1)

                # A turn the service refuses, and one it limits (429) twice, then answers.
                pane.type("[[fail]]")
                pane.press("Enter")
                time.sleep(4)
                shot("after a failed turn", pane.rows())
                stub.limited = 2  # type: ignore[attr-defined]
                pane.type("[[k429]]")
                pane.press("Enter")
                time.sleep(2)
                shot("a turn rate limited, retrying", pane.rows())
                time.sleep(3)
                shot("a turn rate limited, retrying, later", pane.rows())
                pane.until(lambda s: "heard you: k429" in s, "the limited turn", 90)
                time.sleep(2)
                shot("the limited turn done", pane.rows())
            finally:
                pane.close()

            # A narrow pane (asq's own view of it), trusted as a fleet launch is.
            pane = Pane(outside, "narrow", _env(outside, {**fleet_env, **model}), [], size=(80, 24))
            try:
                time.sleep(3)
                shot("80x24: its empty prompt", pane.until(lambda s: "│ >" in s, "prompt"))
                pane.type("[[hold]]")
                pane.press("Enter")
                time.sleep(3)
                shot("80x24: a turn waiting for the model", pane.rows())
                stub.release()
                pane.until(lambda s: "Worked for" in s, "done")
                time.sleep(2)
                shot("80x24: the turn done", pane.rows())
                pane.type("[[bash touch narrow.txt]]")
                pane.press("Enter")
                shot("80x24: approval", pane.until(lambda s: "Approve once" in s, "approval"))
                pane.press("Escape")
                time.sleep(2)
            finally:
                pane.close()

            # The forced upgrade: its service names a minimum above it.
            stub.minimum = "99.0.0"  # type: ignore[attr-defined]
            upgrade_env = _env(outside, {**fleet_env, **model})
            skipped = upgrade_skipped(shutil.which("kimi") or "kimi", upgrade_env)
            assert skipped is None, f"Kimi skips its forced upgrade here: {skipped}"
            pane = Pane(outside, "upgrade", upgrade_env, [])
            try:
                shot("forced upgrade", pane.until(lambda s: "Upgrade Required" in s, "upgrade"))
                time.sleep(6)
                shot("forced upgrade, its check done", pane.rows())
            finally:
                pane.close()
            stub.minimum = None  # type: ignore[attr-defined]

            # No model and no login: its service is the stub, which knows no account.
            shutil.rmtree(outside / "k")
            _home(outside / "k")
            service = {key: model[key] for key in ("KIMI_CODE_BASE_URL", "KIMI_CODE_OAUTH_HOST")}
            pane = Pane(outside, "signed-out", _env(outside, {**fleet_env, **service}), [])
            try:
                time.sleep(4)
                shot("signed out: its empty prompt", pane.until(lambda s: "│ >" in s, "prompt"))
                pane.type("hello")
                pane.press("Enter")
                time.sleep(5)
                shot("signed out: a prompt sent", pane.rows())
            finally:
                pane.close()
    finally:
        shutil.rmtree(outside, ignore_errors=True)
    return shots


SUGGESTS = "run the tests now"
#: The windows its suggestion is measured in: a theme, and a terminal of its colours.
_THEMES: tuple[tuple[str, dict[str, str], tuple[int, int]], ...] = (
    ("dark", {"COLORTERM": "truecolor"}, (WIDTH, HEIGHT)),
    ("light", {}, (80, 24)),
)
_FOCUS = {"lost": ("-H", "1b", "5b", "4f"), "back": ("-H", "1b", "5b", "49")}
"""What a terminal sends a program as its window loses the focus and has it again."""


def capture_suggestion() -> dict[str, Any]:
    """Its suggestion of the next prompt, and every draft it could be taken for, each with its
    escapes (``capture-pane -e``) and only its last rows: what ``kimi_screen._suggestion`` is
    held to (``tests/fixtures/agent_screens/kimi_suggestion.json``). ``empty`` is what its box
    holds: whether nothing in it was typed."""
    shown = subprocess.run(["kimi", "--version"], check=True, text=True, capture_output=True)
    shots: dict[str, Any] = {"version": shown.stdout.split()[-1], "screens": []}

    for theme, colours, size in _THEMES:
        outside = Path(tempfile.mkdtemp(prefix="asq-kimi-screens-", dir="/var/tmp")).resolve()
        (outside / "home").mkdir()
        _workspace(outside / "w")
        _home(outside / "k")
        skill = outside / "k" / "skills" / "tidy"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("---\nname: tidy\ndescription: tidy up\n---\nTidy.\n")
        (outside / "k" / "tui.toml").write_text(f'cache_expiry_hint = false\ntheme = "{theme}"\n')
        with Stub() as stub:
            stub.RequestHandlerClass = _Configs
            stub.minimum = None  # type: ignore[attr-defined]
            stub.suggests = SUGGESTS  # type: ignore[attr-defined]
            extra = {**kimi.LAUNCH_ENV, **model_env(stub), **env_model(stub), **colours}
            pane = Pane(outside, theme, _env(outside, extra), [], size)

            def shot(what: str, *, empty: bool, pane: Pane = pane, theme: str = theme) -> None:
                time.sleep(0.8)
                rows = pane.rows(styled=True)[-12:]
                shots["screens"].append({"what": f"{theme}: {what}", "empty": empty, "rows": rows})
                print(f"--- {theme}: {what}", *rows, sep="\n", flush=True)

            def turn(said: str, pane: Pane = pane) -> None:
                """A turn run, and its suggestion waited for, where it makes one."""
                pane.press("C-u")
                pane.press("C-k")
                pane.type(said)
                pane.press("Enter")
                pane.until(lambda s: "Worked for" in s.split(said)[-1], f"{said}, done")
                with suppress(AssertionError):
                    pane.until(lambda s: SUGGESTS in s.split(said)[-1], "a suggestion", 8)

            try:
                pane.until(lambda s: "│ >" in s, "its prompt")
                time.sleep(2)
                shot("its empty prompt, fresh", empty=True)
                turn("first")
                shot("its suggestion", empty=True)
                pane.press(*_FOCUS["lost"])
                shot("its suggestion, the window without the focus", empty=True)
                pane.press(*_FOCUS["back"])
                pane.press("Enter")
                shot("an Enter on the suggestion", empty=True)
                pane.type(SUGGESTS)
                shot("the same words typed", empty=False)
                pane.press("Home")
                shot("the same words typed, the cursor at their start", empty=False)
                pane.press(*_FOCUS["lost"])
                shot("the same words typed, the window without the focus", empty=False)
                pane.press(*_FOCUS["back"])
                for what, text in (
                    ("a draft that begins with a blank", " spaced draft"),
                    ("a command", "/model"),
                    ("a command after a blank", " /model"),
                    ("a skill after a blank", " /skill:tidy"),
                ):
                    pane.press("C-u")
                    pane.press("C-k")
                    pane.type(text)
                    pane.press("Escape")  # the menu under it
                    pane.press("Home")
                    shot(f"{what}, the cursor at its start", empty=False)
                    pane.press(*_FOCUS["lost"])
                    shot(f"{what}, the window without the focus", empty=False)
                    pane.press(*_FOCUS["back"])
                turn("second")
                pane.press("Tab")
                shot("the suggestion taken with Tab", empty=False)
                pane.press("Home")
                shot("the suggestion taken, the cursor at its start", empty=False)
                turn("third")
                pane._tmux("set-buffer", "a line from rlx")
                pane._tmux("paste-buffer", "-p", "-t", "cap")
                shot("a line pasted over the suggestion", empty=False)
                stub.suggests = "go on with the next part of it " * 9  # type: ignore[attr-defined]
                turn("fourth")
                with suppress(AssertionError):
                    pane.until(lambda s: "go on with" in s, "a long suggestion", 8)
                shot("a suggestion longer than its box", empty=True)
            finally:
                pane.close()
                shutil.rmtree(outside, ignore_errors=True)
    return shots


def main(argv: list[str]) -> int:
    suggestion = argv[:1] == ["--suggestion"]
    if len(argv) != 1 + suggestion:
        usage = "usage: python -m tests.capture_kimi_screens [--suggestion] <out.json>"
        print(usage, file=sys.stderr)
        return 2
    # A native capture, as the native suites are: the real ``kimi`` runs here by design
    # (tests/conftest.py ``real_agent_binaries``), on loopback, in a home of its own.
    from tests.keychain_guard import rlx_keychain_guard

    os.environ[rlx_keychain_guard.AGENTS_VAR] = "1"
    rlx_keychain_guard.lift(agents=True)
    shots = capture_suggestion() if suggestion else capture()
    Path(argv[-1]).write_text(json.dumps(shots, indent=2, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
