"""What opencode's window may ask its server for (``opencode_plugin/ask.js``, run by itself in
node): things of the folder the window is for, and nothing of another's. And when it ends by itself:
once its server is gone (``served.js``)."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from tests.opencode_node import in_node, needs_node

pytestmark = needs_node

# A client as opencode's is made: groups of requests in groups, one that is answered bit by bit,
# and `rpc`, which gives a set of requests and has one of its own.
_RUN = """
const { askOnlyFor } = await import(process.argv[1])
const { folders, works, read, asks } = JSON.parse(process.argv[2])
const sent = []
const ask = (name) => async (...given) => (sent.push(name), given.length)
const client = {
  session: {
    get: async ({ sessionID }) => {
      sent.push("session.get")
      if (!works[sessionID]) throw new Error("no such session")
      return { location: { directory: works[sessionID] } }
    },
    create: ask("session.create"),
    prompt: ask("session.prompt"),
    move: ask("session.move"),
    list: ask("session.list"),
  },
  location: { get: ask("location.get") },
  worktree: { create: ask("worktree.create") },
  experimental: { session: { log: async function* () {
    sent.push("experimental.session.log")
    yield 1
    yield 2
  } } },
  rpc: Object.assign(() => ({ get: ask("rpc.get"), events: {} }), { call: ask("rpc.call") }),
}
const knows = (id) => read.includes(id) ? { location: { directory: works[id] } } : undefined
const where = askOnlyFor(client, folders, knows)
if (askOnlyFor(client, folders, knows) !== where) throw new Error("held twice")
const said = []
for (const [name, ...given] of asks) {
  sent.length = 0
  const [last, ...path] = name.split(".").reverse()
  const within = (at, each) => at[each]
  const group = name === "rpc.get" ? client.rpc({}) : path.reverse().reduce(within, client)
  let end = "ok"
  try {
    const answer = group[last](...given)
    if (last === "log") for await (const _ of answer) sent.push("a bit")
    else await answer
  } catch (error) {
    end = error.message
  }
  said.push([[...sent], end])
}
console.log(JSON.stringify(said))
"""

OWN, OTHER = "ses_own", "ses_other"


@pytest.fixture
def ask(tmp_path: Path) -> Any:
    """What went out for each request, and how it ended, in the window of the folder ``mine``. The
    window has read of the sessions in ``read``."""
    for name in ("mine", "window", "other"):
        (tmp_path / name).mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "mine")

    def asked(*asks: list[Any], read: tuple[str, ...] = (OWN, OTHER)) -> list[tuple[Any, bool]]:
        given = {
            "folders": [str(tmp_path / "mine"), str(tmp_path / "window")],
            "works": {OWN: str(tmp_path / "mine"), OTHER: str(tmp_path / "other")},
            "read": read,
            "asks": asks,
        }
        ends = in_node(_RUN, "ask.js", given)
        why = f"This window works in {tmp_path / 'mine'}. For another folder, open one there."
        assert {end for _, end in ends} <= {"ok", why, "no such session"}, ends
        return [(sent, end == "ok") for sent, end in ends]

    return asked


def test_an_answer_counts_though_node_does_not_get_out_of_its_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    here = tmp_path / "here"

    class Stays(subprocess.Popen[str]):
        """Its time is up once it is where it stays."""

        up = False

        def communicate(self, input: str | None = None, timeout: float | None = None) -> Any:
            if self.up:
                return super().communicate(input, timeout)
            self.up = True
            while not here.exists() and self.poll() is None:
                time.sleep(0.01)
            raise subprocess.TimeoutExpired(self.args, timeout or 0)

    monkeypatch.setattr(subprocess, "Popen", Stays)

    def answers(stays: str) -> Any:
        here.unlink(missing_ok=True)
        program = """
            import { writeFileSync, writeSync } from "node:fs"
            const here = () => writeFileSync(JSON.parse(process.argv[2]), "")
            writeSync(1, '"so"')
        """
        return in_node(program + stays, "ask.js", str(here))

    locked = "Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0)"
    with pytest.warns(UserWarning, match="had not ended after 60 s, but its program was through"):
        assert answers(f'process.on("exit", () => {{ here(); {locked} }})') == "so"
    with pytest.raises(pytest.fail.Exception, match="had printed '\"so\"' and ''"):
        answers("setInterval(() => {}, 1000); here()")


def _at(folder: Path) -> dict[str, Any]:
    return {"location": {"directory": str(folder)}}


def test_what_is_for_its_own_folder_is_asked(ask: Any, tmp_path: Path) -> None:
    """By its name or a link to it, by a session there, or by none: the one it was started in."""
    asks: list[list[Any]] = [
        ["location.get"],
        *(["location.get", _at(tmp_path / each)] for each in ("mine", "link", "window")),
        ["session.list", {"limit": 50}],
        ["session.create", {"sessionID": "ses_new", **_at(tmp_path / "mine")}],
        ["session.prompt", {"sessionID": OWN, "text": "hello"}],
        ["rpc.get", {"sessionID": OWN}, _at(tmp_path / "mine")],
        ["rpc.call", {"rpcID": "a", **_at(tmp_path / "mine")}],
    ]
    assert ask(*asks) == [([name], True) for name, *_ in asks]
    assert ask(["experimental.session.log", {"sessionID": OWN}]) == [
        (["experimental.session.log", "a bit", "a bit"], True)
    ]


def test_nothing_is_asked_for_another_folder(ask: Any, tmp_path: Path) -> None:
    there, name = _at(tmp_path / "other"), str(tmp_path / "other")
    asks: list[list[Any]] = [
        ["location.get", there],
        ["session.create", there],
        ["session.prompt", {"sessionID": OTHER, "text": "hello"}],
        ["session.prompt", {"sessionID": OTHER, **_at(tmp_path / "mine")}],
        ["session.move", {"sessionID": OWN, "directory": name}],
        ["session.move", {"sessionID": OWN, "directory": name, **_at(tmp_path / "mine")}],
        ["experimental.session.log", {"sessionID": OTHER}],
        ["rpc.get", {"sessionID": OTHER}],
        ["rpc.get", {}, there],
        ["rpc.call", {"rpcID": "a", **there}],
        ["worktree.create", {"projectID": "a"}],
    ]
    assert ask(*asks) == [([], False)] * len(asks)


def test_a_session_the_window_has_not_read_is_looked_up_first(ask: Any) -> None:
    for name in ("session.prompt", "experimental.session.log", "rpc.get"):
        [own, other, again, none] = ask(
            [name, {"sessionID": OWN}],
            [name, {"sessionID": OTHER}],
            [name, {"sessionID": OTHER}],
            [name, {"sessionID": "ses_none"}],
            read=(),
        )
        assert own[0][:2] == ["session.get", name] and own[1]
        assert other == (["session.get"], False)
        assert again == ([], False)
        assert none == (["session.get"], False)


# The window's half of the plugin, with its looks a hundred times as fast, and the server's half in
# a process of its own, which a test ends as anything may: with no word of it.
_SERVED = """
import { spawn } from "node:child_process"
import { existsSync, readdirSync } from "node:fs"
const every = setInterval
globalThis.setInterval = (act, ms, ...more) => every(act, ms / 100, ...more)
const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
const until = async (check, what) => {
  for (let n = 0; n < 1000; n++) {
    if (check()) return
    await pause(10)
  }
  throw new Error(`never came: ${what}`)
}
const { options, other } = JSON.parse(process.argv[2])
const SERVER = `
  const { default: plugin } = await import(process.argv[1])
  const nothing = async () => {}
  await plugin.setup({
    options: JSON.parse(process.argv[2]),
    location: { directory: "/the/window" },
    mcp: { transform: nothing },
    tool: { transform: nothing },
    session: { get: async () => ({ location: { directory: "/the/project" } }) },
    vcs: { get: nothing },
  })
  console.log("up")
  setInterval(() => {}, 1000)
`
const serve = async (given) => {
  const address = process.argv[1].replace("tui.js", "index.js")
  const words = ["--input-type=module", "-e", SERVER, address, JSON.stringify(given)]
  const child = spawn(process.execPath, words, { stdio: ["ignore", "pipe", "inherit"] })
  const over = new Promise((resolve) => child.on("exit", resolve))
  await new Promise((resolve) => child.stdout.once("data", resolve))
  return () => (child.kill("SIGKILL"), over)
}
process.env.OPENCODE_CONFIG_CONTENT = JSON.stringify({ plugins: [{ options }] })
const { default: window } = await import(process.argv[1])
let ended = 0
const open = () => window.setup({
  client: { session: { get: async () => ({}) }, rpc: Object.assign(() => ({}), {}) },
  data: { on: () => () => {}, session: { get: () => ({}), root: (id) => id } },
  ui: { router: { current: () => ({ type: "session", sessionID: "s" }) }, toast: {} },
  renderer: { destroy: () => ended++ },
})
const LONG = 200 // four times what it takes to end
const seen = {}
let close = await open()
await pause(LONG)
seen.before = ended
await close()

// A program that opencode started has its settings, and may start an opencode too: that one comes
// and goes before the window's first look, and again while it looks.
const first = await serve(options)
await (await serve(options))()
close = await open()
const left = readdirSync(options.door)
await pause(LONG)
seen.served = ended
await (await serve(options))()
await pause(LONG)
seen.beside = ended

// A later opencode's second server, there before the looks are through.
await first()
const second = await serve(options)
ended = 0
await pause(LONG)
seen.again = ended

await (await serve(other))() // another launch's, on the same session
await pause(LONG)
seen.others = ended

await second()
await until(() => ended, "the end")
await pause(LONG)
seen.gone = [ended, process.exitCode]
await close()
process.exitCode = 0
console.log(JSON.stringify([seen, left]))
process.exit(0)
"""


def test_the_window_ends_once_its_server_is_gone_and_no_other_came(tmp_path: Path) -> None:
    """opencode 2.7.0 starts no second server for an open window, so the window would stay for
    good with an agent nothing reaches. Should a later opencode start one, the new server says its
    own id: in time, the window goes on with it; later than that, the window is closed, which rlx
    shows as a crash, and a restart goes on with the session. An opencode that only ran beside the
    server, started with its settings by a tool, ends nothing."""
    options = {
        "session": "s",
        "window": "/the/window",
        "folder": "/the/project",
        "door": str(tmp_path),
        "key": "k",
    }
    given = {"options": options, "other": {**options, "key": "another"}}
    seen, left = in_node(_SERVED, "tui.js", given)
    assert left == ["k.server"]
    gone = seen.pop("gone")
    assert seen == dict.fromkeys(("before", "served", "beside", "again", "others"), 0)
    assert gone == [1, 1], "once, and as a crash"
