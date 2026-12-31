"""Record opencode's screens and events for ``tests/fixtures/`` (#216).

``PYTHONPATH=src python -m tests.capture_opencode <folder>`` runs the installed ``opencode``
(``RLX_OPENCODE`` names another binary) in a tmux server of its own, on the loopback stand-in
(:mod:`tests.opencode_stub`): a fake key, no account, no login, no spend. Its home, every folder
it writes and the workspace are a ``mkdtemp`` under ``/var/tmp`` (``RLX_CAPTURE_IN`` names
another parent), removed after: a developer's own opencode is never read, and never started,
since every run has ``--standalone``.

It writes three things into ``<folder>``:

- ``screens.json``, in the form of ``tests/fixtures/agent_screens/``: each screen as
  ``capture-pane -p`` gives it, its rows to the last one with text, in a window a fleet window's
  size (120x40, the fleet's own tmux config), a small one (80x24) and a wide one (200x50); each a
  dialog, ``ready``, ``working`` or none, as what was done to reach it says, not as any reader of
  rlx's reads it. A dialog's ``words`` and a screen's ``modal`` are what rlx's reader makes of it:
  look at them before they are kept;
- ``events/<case>.jsonl``: every event and hook of one case, as the recorder plugin
  (``tests/opencode_recorder/``) got them, less the kinds no reader needs (:data:`NOISE`);
- ``journals/<case>/<session>.jsonl``: what rlx's own plugin wrote of the same case.

Paths are shown as ``/work/repo`` and ``/home/dev``. A first start with no provider at all and
a plugin that fails have windows of their own.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from aisquare.core.agent_adapters import opencode_screen
from aisquare.core.ledger import WAKE_MARKER
from aisquare.core.tmux import BUNDLED_CONF
from tests.opencode_stub import OpencodeStub, environment, settings
from tests.test_claude_native import Stub

SIZE, SMALL, WIDE = (120, 40), (80, 24), (200, 50)
RECORDER = Path(__file__).parent / "opencode_recorder"
PLUGIN = Path(opencode_screen.__file__).parent / "opencode_plugin"
SHOWN_WORKSPACE, SHOWN_HOME = "/work/repo", "/home/dev"
#: Asks before a command and an edit, so its dialogs can be recorded.
ASKING = [
    {"action": "shell", "resource": "*", "effect": "ask"},
    {"action": "edit", "resource": "*", "effect": "ask"},
]
BUSY, DONE_, ASK = r"esc interrupt", r"native fixture (done|heard)", r"Permission required"
#: Events of a catalog or a stream, which say nothing a whole event does not say later.
NOISE = re.compile(
    r"\.delta$|^(catalog|model|provider|integration|command|agent|skill|mcp|plugin|reference|file"
    r"|project|location|config|server|tui|websearch|credential)\."
)


def binary() -> str:
    found = os.environ.get("RLX_OPENCODE") or shutil.which("opencode")
    assert found, "no opencode on PATH, and RLX_OPENCODE names none"
    return found


class Window:
    """One ``opencode --standalone`` in the capture's tmux server, in a home of its own."""

    def __init__(
        self,
        outside: Path,
        name: str,
        config: Mapping[str, Any],
        size: tuple[int, int] = SIZE,
        home: Path | None = None,
        session: str = "",
    ):
        self.outside, self.name = outside, name
        self.home = home or outside / name
        for folder in ("tmp", "pty"):
            (self.home / folder).mkdir(parents=True, exist_ok=True)
        env = {
            **environment(self.home, config),
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "SHELL": "/bin/sh",
            "TERM": "xterm-256color",
            "LANG": "en_US.UTF-8",
        }
        words = [f"{key}={value}" for key, value in env.items()]
        run = ["env", "-i", *words, binary(), "--standalone", "-s", session or f"ses_{name}"]
        self.tmux(
            "new-session", "-d", "-s", name, "-x", str(size[0]), "-y", str(size[1]),
            "-c", str(outside / "w"), f"exec {shlex.join(run)}",
        )  # fmt: skip

    def tmux(self, *args: str) -> str:
        server = ["-S", str(self.outside / "t.sock"), "-f", str(self.outside / "tmux.conf")]
        done = subprocess.run(
            ["tmux", *server, *args],
            check=True, text=True, encoding="utf-8", capture_output=True, timeout=20,
            env={"PATH": os.environ["PATH"], "TERM": "xterm-256color"},
        )  # fmt: skip
        return done.stdout

    def rows(self) -> list[str]:
        shown = self.tmux("capture-pane", "-p", "-t", self.name).splitlines()
        while shown and not shown[-1].strip():
            shown.pop()
        return [shown_row(row, self.outside, self.home) for row in shown]

    def until(self, words: str, seconds: float = 30) -> list[str]:
        """The rows once they match ``words`` and stand still; at once for a turn running, which
        never does."""
        deadline = time.monotonic() + seconds
        while not re.search(words, "\n".join(rows := self.rows())):
            if time.monotonic() >= deadline:
                raise AssertionError(f"{self.name} never showed {words!r}:\n" + "\n".join(rows))
            time.sleep(0.1)
        return rows if words == BUSY else self.still()

    def still(self) -> list[str]:
        """The rows once two readings 0.3 s apart agree, or the last of twelve (a spinner)."""
        rows = self.rows()
        for _ in range(12):
            time.sleep(0.3)
            before, rows = rows, self.rows()
            if before == rows:
                break
        return rows

    def paste(self, text: str) -> None:
        self.tmux("set-buffer", "-b", self.name, text)
        self.tmux("paste-buffer", "-p", "-d", "-b", self.name, "-t", self.name)
        time.sleep(0.4)

    def press(self, *keys: str) -> None:
        self.tmux("send-keys", "-t", self.name, *keys)
        time.sleep(0.4)

    def say(self, text: str) -> None:
        self.paste(text)
        self.press("Enter")


def shown_path(text: str, outside: Path, home: Path) -> str:
    """``text`` with the capture's folders under the names the fixtures use."""
    for real, shown in ((home, SHOWN_HOME), (outside / "w", SHOWN_WORKSPACE), (outside, "/tmp/x")):
        text = text.replace(f"/private{real}", shown).replace(str(real), shown)
    return text


def shown_row(row: str, outside: Path, home: Path) -> str:
    """One row of a screen, its paths as :func:`shown_path` has them, whole or as opencode
    shortens them (``/…/asq-oc-x/w``), and what stands right of them in the column it had."""
    shown = re.sub(rf"\S*{re.escape(outside.name)}/w\b", SHOWN_WORKSPACE, row)
    shown = shown_path(shown, outside, home)
    short = len(row) - len(shown)
    return re.sub(r"(?<=\S)  ", "  " + " " * short, shown, count=1) if short > 0 else shown


class Shots:
    """The screens of one capture, in order, each with what it is and what it should read as."""

    def __init__(self) -> None:
        self.screens: list[dict[str, Any]] = []

    def __call__(self, what: str, rows: list[str], reads: str | None = None) -> None:
        self.screens.append({"what": what, "reads": reads, "rows": rows})


def plugins(outside: Path, name: str, *, of: str = "", hook: str = "/usr/bin/true") -> Any:
    """The recorder, and rlx's own plugin writing the case's journals; ``of``, the case whose
    session this window comes back on. ``hook`` stands in for ``rlx hook event``."""
    case = of or name
    options = {"session": f"ses_{case}", "hook": [hook], "journal": str(outside / "j" / case)}
    log = {"log": str(outside / f"{name}.raw.jsonl")}
    return [
        {"package": str(RECORDER), "options": log},
        {"package": str(PLUGIN), "options": options},
    ]


def talking(outside: Path, stub: Stub, shot: Shots) -> None:
    """Prompts, drafts, a turn waiting, answering and queued behind, menus and pickers."""
    window = Window(outside, "talking", settings(stub, plugins=plugins(outside, "talking")))
    shot(
        "its empty prompt, fresh: the home screen and its hint",
        window.until("Ask anything"),
        "ready",
    )
    window.paste("a draft not sent")
    shot("a draft on the home screen", window.still())
    window.press("C-c")
    shot("the home screen after its draft is cleared (ctrl+c)", window.still(), "ready")
    window.paste("\n".join(f"line {number} of a paste" for number in range(1, 13)))
    shot("twelve lines pasted: a chip", window.still())
    window.press("C-c")
    window.say("[[hold]]")
    shot("a turn waiting for the model's first word", window.until(BUSY), "working")
    window.paste("a draft while it works")
    shot("a draft typed while a turn runs", window.rows(), "working")
    window.press("C-x")
    window.press("Enter")
    window.until(BUSY)
    shot("that draft queued behind the turn (ctrl+x enter)", window.rows(), "working")
    stub.release()
    window.until(DONE_)
    shot("both turns done", window.still(), "ready")
    window.say("[[stall]]")
    time.sleep(1.5)
    shot("a turn in the middle of its answer", window.until(BUSY), "working")
    window.press("Escape")
    shot("that turn after one esc: esc again to interrupt", window.rows(), "working")
    window.press("Escape")
    shot("that turn interrupted", window.until("interrupted"), "ready")
    stub.release()
    window.paste("a draft in a session")
    shot("a draft in a session", window.still())
    window.press("C-c")
    for typed, what in (("/mo", "its command menu"), ("@", "its file menu")):
        window.tmux("send-keys", "-t", window.name, "-l", typed)
        shot(f"{what} under a draft of {typed}", window.still())
        window.press("Escape")
        window.press("C-c")
    window.tmux("send-keys", "-t", window.name, "-l", "!")
    shot("its shell mode, empty", window.still())
    window.say("echo mine")
    shot("after a command of the person's own", window.until("mine"), "ready")
    window.press("Escape")
    for keys, what in ((("C-p",), "its command palette"), (("C-o",), "its project picker")):
        window.press(*keys)
        shot(f"{what} ({keys[0]})", window.still())
        window.press("Escape")
    for command, what in (
        ("/models", "its model picker"),
        ("/agents", "its agent picker"),
        ("/sessions", "its session picker"),
    ):
        window.say(command)
        shot(f"{what} ({command})", window.still())
        window.press("Escape")
    window.say("/compact")
    shot("a conversation compacted", window.until("Compaction"), "ready")


def asking(outside: Path, stub: Stub, shot: Shots) -> None:
    """Permission questions for a command and an edit, and a model's own questions."""
    config = settings(stub, plugins=plugins(outside, "asking"), permissions=ASKING)
    window = Window(outside, "asking", config)
    window.until("Ask anything")
    window.say("[[bash sleep 3; echo approved]]")
    shot("asks for a command, Allow once chosen", window.until(ASK), "dialog")
    window.press("Right")
    shot("asks for a command, Always allow chosen", window.still(), "dialog")
    window.press("Left")
    window.press("Enter")
    shot("a command allowed once, running", window.until(BUSY), "working")
    window.until(DONE_)
    shot("the command's turn done", window.still(), "ready")
    window.say("[[bash echo refused]]")
    window.until(ASK)
    window.press("Escape")
    shot("after a command refused with esc", window.until("interrupted"), "ready")
    window.say("[[bash printf always]]")
    window.until(ASK)
    window.press("Right")
    window.press("Enter")
    time.sleep(1)
    shot("the turn done after Always allow", window.still(), "ready")
    window.press("Enter")
    time.sleep(1)
    window.say(f"[[write {outside}/w/new.txt some words]]")
    shot("asks for a new file", window.until(ASK), "dialog")
    window.press("Enter")
    time.sleep(1)
    window.say("[[ask Which colour should the button be?]]")
    shot("the model asks a question", window.until("Which colour"), "dialog")
    window.press("Down")
    shot("the model asks a question, its second answer chosen", window.still(), "dialog")
    window.press("Enter")
    time.sleep(1)
    shot("the question answered", window.still(), "ready")
    window.say("[[ask Again?]]")
    window.until("Again")
    window.press("Escape")
    shot("a question dismissed with esc", window.until("interrupted"), "ready")


def failing(outside: Path, stub: Stub, shot: Shots) -> None:
    """A refused key, a usage limit, and an error it tries again after."""
    window = Window(outside, "failing", settings(stub, plugins=plugins(outside, "failing")))
    window.until("Ask anything")
    window.say("[[refuse 401 - Invalid API key]]")
    shot("a turn its provider refused (401)", window.until("Error: Invalid"), "ready")
    window.say("[[refuse 429 3600 usage limit reached]]")
    shot("a turn at a usage limit (429)", window.until("Error: usage limit"), "ready")
    window.say("[[refuse 429 4 rate limit reached, slow down]]")
    shot("a turn rate limited (429), waiting to try again", window.until("Retrying"), "working")
    window.press("Escape")
    window.press("Escape")
    time.sleep(1)
    shot(
        "that wait interrupted: nothing was said, so its prompt is back in the box", window.still()
    )


def working(outside: Path, stub: Stub, shot: Shots) -> None:
    """A subagent, a command left running, a script's own call and a second conversation."""
    window = Window(outside, "working", settings(stub, plugins=plugins(outside, "working")))
    window.until("Ask anything")
    window.say("[[agent bash echo from-the-child]]")
    shot("after a subagent's work", window.until("finished"), "ready")
    window.say("[[inside echo from-a-script]]")
    time.sleep(1.5)
    window.say('[[call shell {"command": "sleep 20", "background": true}]]')
    shot("a command left running in the background", window.until("1 shell"), "ready")
    window.say("/new")
    window.until("Ask anything")
    window.say("a second conversation")
    shot("a second conversation in the window", window.until(DONE_), "ready")
    window.press("C-c")
    time.sleep(2)
    again = Window(
        outside,
        "again",
        settings(stub, plugins=plugins(outside, "again", of="working")),
        home=window.home,
        session="ses_working",
    )
    shot(
        "the first conversation opened again", again.until("from-a-script|native fixture"), "ready"
    )
    again.say("after coming back")
    shot("a turn after coming back", again.until("heard you: ok"), "ready")


#: Answers as rlx's hook command does: a start pack, the board's news with a prompt, and once,
#: at the end of a turn, words that keep it going.
HOOK = f"""#!/bin/sh
read -r said
case "$said" in
*'"session_start"'*) echo '{{"context": "<aisquare-team>the start pack</aisquare-team>"}}' ;;
*'"hook_event_name":"prompt"'*) echo '{{"context": "<aisquare-delta>news</aisquare-delta>"}}' ;;
*'"stop_hook_active":false'*) echo '{{"again": "1 {WAKE_MARKER}"}}' ;;
esac
"""


def steered(outside: Path, stub: Stub, shot: Shots) -> None:
    """rlx's own words in a session: the board's news, and a turn kept going."""
    hook = outside / "hook.sh"
    hook.write_text(HOOK, encoding="utf-8")
    hook.chmod(0o700)
    window = Window(
        outside, "steered", settings(stub, plugins=plugins(outside, "steered", hook=str(hook)))
    )
    window.until("Ask anything")
    window.say(f"[[write {outside}/w/kept.txt some words]]")
    window.until("before you stop")
    time.sleep(1)
    shot("a turn rlx kept going", window.still(), "ready")
    window.press("C-c")
    time.sleep(1.5)


def sized(outside: Path, stub: Stub, shot: Shots, size: tuple[int, int]) -> None:
    """The main screens again in a window of another size."""
    name = "x".join(map(str, size))

    def seen(what: str, rows: list[str], reads: str | None = None) -> None:
        shot(f"{name}: {what}", rows, reads)

    window = Window(outside, f"at-{name}", settings(stub, permissions=ASKING), size)
    seen("its empty prompt, fresh", window.until("Ask anything"), "ready")
    window.say("[[hold]]")
    seen("a turn waiting for the model", window.until(BUSY), "working")
    stub.release()
    seen("the turn done", window.until(DONE_), "ready")
    window.say("[[bash echo narrow]]")
    seen("asks for a command", window.until(ASK), "dialog")
    window.press("Escape")
    window.until("interrupted")
    window.say("[[ask Which one?]]")
    seen("the model asks a question", window.until("Which one"), "dialog")
    window.press("Escape")
    window.until("interrupted")
    window.say("/models")
    window.until("Search models")
    seen("its model picker", window.still())


def small(outside: Path, stub: Stub, shot: Shots) -> None:
    sized(outside, stub, shot, SMALL)


def wide(outside: Path, stub: Stub, shot: Shots) -> None:
    sized(outside, stub, shot, WIDE)


def starts(outside: Path, stub: Stub, shot: Shots) -> None:
    """A start with no provider signed in, and one whose plugin fails."""
    bare = Window(outside, "bare", {"update": "disable", "share": "disabled"})
    shot("no provider at all: its first screen", bare.until("Ask anything"))
    bare.say("hello")
    bare.until(opencode_screen.CONNECT)
    shot("no provider at all: after a prompt, it wants one", bare.still(), "dialog")
    missing = {"package": "/work/no-such-plugin"}
    broken = Window(outside, "broken", settings(stub, plugins=[missing]))
    broken.until("Ask anything")
    shot("a plugin that did not load, its notice up", broken.until("plugin failed"), "ready")


CASES: tuple[Callable[[Path, Stub, Shots], None], ...] = (
    talking,
    asking,
    failing,
    working,
    small,
    wide,
    starts,
    steered,
)


@contextmanager
def scratch() -> Iterator[Path]:
    parent = os.environ.get("RLX_CAPTURE_IN", "/var/tmp")
    outside = Path(tempfile.mkdtemp(prefix="asq-oc-", dir=parent)).resolve()
    try:
        (outside / "tmux.conf").write_text(BUNDLED_CONF, encoding="utf-8")
        work = outside / "w"
        work.mkdir()
        (work / "a.txt").write_text("a file\n", encoding="utf-8")
        name = ["-c", "user.name=fixture", "-c", "user.email=f@x.invalid"]
        for args in (["init", "-q", "-b", "main"], ["add", "."], [*name, "commit", "-qm", "init"]):
            subprocess.run(["git", "-C", str(work), *args], check=True)
        yield outside
    finally:
        subprocess.run(["tmux", "-S", str(outside / "t.sock"), "kill-server"], capture_output=True)
        time.sleep(2)  # its servers end with their windows
        shutil.rmtree(outside, ignore_errors=True)


def events(raw: Path, outside: Path, home: Path) -> str:
    """A case's events as the fixtures keep them: scrubbed, without :data:`NOISE`."""
    kept = []
    for line in raw.read_text(encoding="utf-8").splitlines():
        said = json.loads(line)
        if said["kind"] == "event" and NOISE.search(said["data"]["type"]):
            continue
        kept.append(shown_path(line, outside, home))
    return "\n".join(kept) + "\n"


def journals(outside: Path, folder: Path) -> None:
    for file in sorted((outside / "j").glob("*/*.jsonl")):
        case = file.parent.name
        kept = folder / "journals" / case / file.name
        kept.parent.mkdir(parents=True, exist_ok=True)
        text = shown_path(file.read_text(encoding="utf-8"), outside, outside / case)
        kept.write_text(text, encoding="utf-8")


def contract(shown: list[dict[str, Any]], version: str) -> dict[str, Any]:
    """The screens in the form ``tests/test_adapter_contract.py`` reads."""
    dialogs, others = [], []
    for screen in shown:
        rows, reads = screen["rows"], screen["reads"]
        said: dict[str, Any] = {"what": screen["what"], "rows": rows}
        if reads == "dialog":
            dialogs.append({**said, "words": opencode_screen.dialog_on_screen(rows)})
            continue
        modal = opencode_screen.modal_on_screen(rows)
        marks = {**({reads: True} if reads else {}), **({"modal": modal} if modal else {})}
        others.append({**said, **marks})
    about = (
        f"{version}'s screens under tmux as `capture-pane -p` gives them, recorded by "
        "tests/capture_opencode.py on the loopback stand-in (no account, no login), in windows of "
        "120x40, 80x24 and 200x50. Those marked ready read as ready for a typed line, those "
        "marked working show a turn running, the rest neither."
    )
    return {"about": about, "dialogs": dialogs, "not_dialogs": others}


def capture(folder: Path) -> list[str]:
    (folder / "events").mkdir(parents=True, exist_ok=True)
    shown: list[dict[str, Any]] = []
    failed: list[str] = []  # a case that stopped short: the others' are still written
    with scratch() as outside, ThreadPoolExecutor(3) as pool:
        home = environment(outside / "version", {})  # even --version makes its folders
        version = subprocess.run(
            [binary(), "--version"],
            check=True,
            text=True,
            encoding="utf-8",
            capture_output=True,
            env=home,
        )

        def one(case: Callable[[Path, Stub, Shots], None]) -> Shots:
            shots = Shots()
            with OpencodeStub() as stub:  # each its own: a held turn is one case's to release
                try:
                    case(outside, stub, shots)
                except (AssertionError, subprocess.SubprocessError) as exc:
                    failed.append(f"{case.__name__}: {exc}")
            return shots

        for shots in pool.map(one, CASES):
            shown += shots.screens
        for raw in sorted(outside.glob("*.raw.jsonl")):
            name = raw.name.removesuffix(".raw.jsonl")
            text = events(raw, outside, outside / name)
            (folder / "events" / f"{name}.jsonl").write_text(text, encoding="utf-8")
        journals(outside, folder)
    text = json.dumps(contract(shown, version.stdout.strip()), ensure_ascii=False, indent=1)
    (folder / "screens.json").write_text(text + "\n", encoding="utf-8")
    return failed


if __name__ == "__main__":
    sys.exit("\n\n".join(capture(Path(sys.argv[1]))) or None)
