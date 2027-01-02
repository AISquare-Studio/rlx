"""``opencode_plugin/index.js`` by itself, in node, against a made-up opencode: loaded a second
time while its agent works, taken out, ended with its server, and the messages it is left
(``test_opencode_native`` holds the rest)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.agent_adapters.opencode import OpencodeAdapter
from tests.opencode_node import in_node, needs_node

pytestmark = [
    needs_node,
    pytest.mark.skipif("sys.platform == 'win32'", reason="opencode runs in WSL2 there"),
]

_OPENCODE = """
import { existsSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs"
// The plugin's waits, forty times as fast.
const wait = setTimeout
globalThis.setTimeout = (act, ms, ...more) => wait(act, ms / 40, ...more)
const pause = (ms) => new Promise((resolve) => wait(resolve, ms))
const until = async (check, what) => {
  for (let n = 0; n < 1000; n++) {
    const found = check()
    if (found) return found
    await pause(10)
  }
  throw new Error(`never came: ${what}: ${JSON.stringify(said())}`)
}

const { default: plugin } = await import(process.argv[1])
const { dir } = JSON.parse(process.argv[2])
const ID = "ses_1"
const lines = (file) =>
  existsSync(file) ? readFileSync(file, "utf8").split("\\n").filter(Boolean) : []
const said = () => lines(`${dir}/told`).map((line) => JSON.parse(line))
const kinds = () => said().map((one) => one.hook_event_name)
const journal = () => lines(`${dir}/journals/${ID}.jsonl`).map((line) => JSON.parse(line).type)

// It writes down what it is told, and has a start pack. Over an end it takes longer than the plugin
// waits.
const HOOK = `read -r line
case "$line" in
  *'"session_start"'*) echo '{"context": "the pack"}' ;;
  *'"session_end"'*) kill -s 0 -- -$$ && : > "$0.leads"; sleep 0.3 ;;
esac
printf "%s\\n" "$line" >> "$0"`
const options = {
  session: ID,
  window: "/the/window",
  folder: process.cwd(),
  hook: ["/bin/sh", "-c", HOOK, `${dir}/told`],
  door: `${dir}/door`,
  key: "k",
  journal: `${dir}/journals`,
}
const opencode = {
  running: false, forms: [], asked: [], prompts: [], stopped: 0, hold: undefined,
  opens: undefined, // until when it says nothing of what was said in the session
  packs: [], // what the session's instructions were given
  put: async () => {},
  slow: 0, rests: undefined, // how long it takes to say that nothing runs, and until when
}
const heard = new Set()
const emit = (type, data = {}) => {
  for (const hear of heard) hear({ type, data: { sessionID: ID, ...data } })
}
const begins = () => ((opencode.running = true), emit("session.execution.started"))
const ends = () => ((opencode.running = false), emit("session.execution.succeeded"))

// One load of the plugin; what it returns unloads it.
let hooks
const placed = async () => {
  const mine = (hooks = {})
  const hook = async (name, act) => (mine[name] = act)
  const session = {
    hook,
    get: async () => ({ id: ID }),
    list: async () => ({ data: [] }),
    context: async () => (await opencode.opens, { data: [] }),
    wait: async () => {
      const rests = !opencode.running
      if (opencode.slow) await pause(opencode.slow)
      await opencode.rests
      if (!rests) await until(() => !opencode.running, "the end of the turn")
    },
    prompt: async (prompt) => {
      if (opencode.hold) await opencode.hold
      if (prompt.text === "refuse this") throw new Error("no such model")
      opencode.prompts.push(prompt.text)
      await mine.prompt?.({ sessionID: ID, prompt, metadata: prompt.metadata })
    },
    interrupt: async () => void opencode.stopped++,
    form: { list: async () => ({ data: opencode.forms }) },
    permission: { list: async () => ({ data: opencode.asked }) },
    synthetic: async () => {},
    instructions: { entry: { put: async ({ value }) => {
      await opencode.put()
      opencode.packs.push(value)
    } } },
  }
  const subscribe = async function* ({ signal }) {
    const waits = []
    const hear = (event) => waits.push(event)
    heard.add(hear)
    signal.addEventListener("abort", () => heard.delete(hear))
    while (!signal.aborted) {
      while (waits.length) yield waits.shift()
      await pause(5)
    }
  }
  return plugin.setup({
    options,
    location: { directory: process.cwd() },
    app: { version: "2.7.0" },
    event: { subscribe },
    model: { list: async () => ({ data: [] }) },
    session,
    tool: { hook },
    permission: { hook },
    shell: { hook },
  })
}
const load = async () => {
  const unload = await placed()
  await until(() => kinds().includes("session_start"), "the start")
  return unload
}
const leave = (name, message) =>
  writeFileSync(`${dir}/door/${name}.json`, JSON.stringify({ key: "k", ...message }))
const answer = (name) => {
  const file = `${dir}/door/${name}.done`
  return existsSync(file) && JSON.parse(readFileSync(file, "utf8"))
}
const say = (text) => hooks.prompt({ sessionID: ID, prompt: { text } })
const print = (found) => {
  console.log(JSON.stringify(found))
  process.exit(0)
}
"""


def _run(tmp_path: Path, program: str) -> Any:
    (tmp_path / "door").mkdir()
    return in_node(_OPENCODE + program, "index.js", {"dir": str(tmp_path)}, cwd=tmp_path)


def test_loaded_again_in_mid_turn_it_goes_on_with_the_turn(tmp_path: Path) -> None:
    told, journal = _run(
        tmp_path,
        """
        const unload = await load()
        await say("do it")
        begins()
        await pause(50)
        await unload()
        await pause(50)
        await load()
        await pause(100)
        ends()
        await until(() => kinds().includes("stop"), "the stop")
        print([said(), journal()])
        """,
    )
    assert [one["hook_event_name"] for one in told] == ["session_start", "prompt", "stop"]
    assert told[1]["turn_id"] == told[2]["turn_id"] > 0
    assert journal == ["open", "context", "turn", "turn"], "one start, not ended between"


def test_a_turn_that_ended_while_it_was_out_is_told_as_ended(tmp_path: Path) -> None:
    told = _run(
        tmp_path,
        """
        const unload = await load()
        await say("do it")
        begins()
        await pause(50)
        await unload()
        ends()
        await load()
        await until(() => kinds().includes("stop"), "the stop")
        print(kinds())
        """,
    )
    assert told == ["session_start", "prompt", "stop"]


def test_a_turn_that_began_while_it_was_out_is_told_as_running(tmp_path: Path) -> None:
    told = _run(
        tmp_path,
        """
        const unload = await load()
        await unload()
        begins()
        await load()
        await until(() => kinds().includes("tool_done"), "the turn")
        ends()
        await until(() => kinds().includes("stop"), "the stop")
        print(kinds())
        """,
    )
    assert told == ["session_start", "tool_done", "stop"]


def test_an_agent_at_rest_is_told_as_that_however_late_opencode_says_so(tmp_path: Path) -> None:
    told = _run(
        tmp_path,
        """
        const unload = await load()
        await unload()
        opencode.slow = 200
        await load()
        await until(() => kinds().includes("stop"), "the stop")
        print(kinds())
        """,
    )
    assert told == ["session_start", "tool_done", "stop"]


def test_a_late_word_of_rest_ends_no_turn_that_began_since(tmp_path: Path) -> None:
    told, ended = _run(
        tmp_path,
        """
        const unload = await load()
        await unload()
        opencode.slow = 200
        await load()
        await until(() => kinds().includes("tool_done"), "what reads as a turn")
        await say("do it")
        begins()
        await pause(400)
        const before = kinds()
        ends()
        await until(() => kinds().includes("stop"), "the stop")
        print([before, kinds()])
        """,
    )
    assert "stop" not in told
    assert ended == [*told, "stop"]


def test_a_late_word_of_rest_ends_no_turn_that_a_message_is_about_to_begin(tmp_path: Path) -> None:
    """rlx takes a moment over the message, and opencode begins the turn only after that."""
    told = _run(
        tmp_path,
        """
        options.hook[2] = HOOK.replace("esac", `*'"prompt"'*) sleep 0.3 ;;\nesac`)
        const unload = await load()
        await unload()
        opencode.slow = 200
        await load()
        await until(() => kinds().includes("tool_done"), "what reads as a turn")
        await say("do it")
        begins()
        await pause(100)
        const before = kinds()
        ends()
        await until(() => kinds().includes("stop"), "the stop")
        print([before.includes("stop"), kinds().at(-1), kinds().includes("prompt")])
        """,
    )
    assert told == [False, "stop", True]


def test_a_message_that_comes_as_rlxs_own_question_ends_begins_a_turn(tmp_path: Path) -> None:
    """The question of the settings above, gone while rlx still takes the message."""
    told = _run(
        tmp_path,
        """
        options.hook[2] = HOOK.replace("esac", `*'"prompt"'*) sleep 0.3 ;;\nesac`)
        options.above = { folders: [[dir, ["opencode.json"]]], had: [] }
        const every = setInterval
        globalThis.setInterval = (act) => every(act, 10)
        writeFileSync(`${dir}/opencode.json`, "{}")
        await load()
        await until(() => kinds().includes("attention"), "the question")
        const taken = say("do it")
        await pause(50)
        rmSync(`${dir}/opencode.json`)
        await taken
        begins()
        await until(() => kinds().length > 3, "the word that it is over")
        print(kinds())
        """,
    )
    assert told == ["session_start", "attention", "prompt", "tool_done"]


def test_a_turn_that_begins_as_it_is_loaded_again_is_not_told_as_ended(tmp_path: Path) -> None:
    """That nothing runs is opencode's word from just before the turn."""
    told = _run(
        tmp_path,
        """
        const unload = await load()
        await say("one")
        await unload()
        let rests
        opencode.rests = new Promise((resolve) => (rests = resolve))
        await load()
        begins()
        rests()
        await pause(100)
        print(kinds())
        """,
    )
    assert told == ["session_start", "prompt"]


@pytest.mark.parametrize(
    ("left", "rests"),
    [
        (None, True),
        ({"do": "spawned", "text": "do it"}, False),
        ({"key": "another", "do": "spawned", "text": "not yours"}, True),
    ],
    ids=["nothing to do", "a first message", "another launch's"],
)
def test_a_new_session_is_at_rest_until_its_first_message(
    tmp_path: Path, left: dict[str, str] | None, rests: bool
) -> None:
    leaves = f'leave("1", {json.dumps(left)})' if left else ""
    told, at_rest = _run(
        tmp_path,
        f"""
        {leaves}
        await load()
        await pause(200)
        print([kinds(), said()[0].at_rest])
        """,
    )
    assert told == (["session_start"] if rests else ["session_start", "prompt"])
    assert at_rest is rests


def test_a_turn_that_began_before_rlx_was_told_of_the_session_is_not_said_to_rest(
    tmp_path: Path,
) -> None:
    """opencode loads the plugin again while it opens, and a turn begins in between."""
    at_rest = _run(
        tmp_path,
        """
        opencode.opens = new Promise(() => {})
        const unload = await placed()
        await unload()
        begins()
        opencode.opens = undefined
        await load()
        print(said()[0].at_rest)
        """,
    )
    assert at_rest is False


def test_a_start_pack_opencode_did_not_take_is_given_again_at_the_next_prompt(
    tmp_path: Path,
) -> None:
    """And rlx is told of each prompt all the same."""
    told, packs = _run(
        tmp_path,
        """
        let left = 2
        opencode.put = async () => {
          if (left-- > 0) throw new Error("not now")
        }
        await load()
        const packs = []
        for (const words of ["one", "two", "three"]) {
          await say(words)
          packs.push(opencode.packs.length)
        }
        print([said().map((one) => [one.hook_event_name, one.prompt ?? null]), packs])
        """,
    )
    assert told == [
        ["session_start", None],
        *(["prompt", each] for each in ("one", "two", "three")),
    ]
    assert packs[-1] == 1, "once it is there it is not given again"


def test_a_start_the_plugin_was_taken_out_of_is_begun_anew(tmp_path: Path) -> None:
    """What the load that is gone waits for may never come."""
    told, packs = _run(
        tmp_path,
        """
        opencode.put = () => new Promise(() => {})
        const unload = await load()
        await pause(50)
        await unload()
        opencode.put = async () => {}
        await load()
        await until(() => opencode.packs.length, "the start pack")
        await say("do it")
        print([kinds(), opencode.packs])
        """,
    )
    assert (told, packs) == (["session_start", "prompt"], ["the pack"])


def test_rlx_is_told_of_the_end_at_opencodes_signal_and_once(tmp_path: Path) -> None:
    """opencode has three seconds then, and its window ends all of its process group after them:
    neither the plugin's turn to close nor the hook may be there in time."""
    told, leads, after = _run(
        tmp_path,
        """
        const unload = await load()
        await say("do it")
        begins()
        process.emit("SIGTERM", "SIGTERM")
        await until(() => kinds().includes("session_end"), "the end")
        await until(() => existsSync(`${dir}/told.leads`), "a process group of its own")
        const before = kinds()
        ends()
        await pause(100)
        await unload()
        await pause(700) // a second one would take as long
        print([before, existsSync(`${dir}/told.leads`), kinds()])
        """,
    )
    assert told == ["session_start", "prompt", "session_end"]
    assert leads, "the hook goes on without opencode"
    assert after == told, "once, and nothing after it"


def test_a_session_rlx_was_not_told_of_yet_has_no_end(tmp_path: Path) -> None:
    told = _run(
        tmp_path,
        """
        opencode.opens = new Promise(() => {})
        load().catch(() => {})
        await pause(50)
        process.emit("SIGTERM", "SIGTERM")
        await pause(700)
        print(kinds())
        """,
    )
    assert told == []


def test_an_end_while_the_plugin_is_out_is_told_too(tmp_path: Path) -> None:
    told = _run(
        tmp_path,
        """
        const unload = await load()
        await unload()
        process.emit("SIGTERM", "SIGTERM")
        await until(() => kinds().includes("session_end"), "the end")
        print(kinds())
        """,
    )
    assert told == ["session_start", "session_end"]


def test_the_questions_of_the_time_it_was_out_count(tmp_path: Path) -> None:
    told = _run(
        tmp_path,
        """
        const asks = (id, action) => ({ id, sessionID: ID, action, resources: [action] })
        const unload = await load()
        await say("do it")
        begins()
        emit("permission.asked", asks("one", "first"))
        await until(() => kinds().includes("attention"), "the first question")
        await unload()
        opencode.asked = [asks("two", "second")] // the first is answered, and there is another
        await load()
        await until(() => said().some((one) => one.action === "second"), "the second question")
        print(said().map((one) => [one.hook_event_name, one.action ?? null]))
        """,
    )
    assert told[2] == ["attention", "first"]
    assert ["tool_done", None] in told[3:], "the first is no longer up"
    assert told[-1] == ["attention", "second"]


def test_taken_out_for_good_it_asks_for_a_person_until_it_is_back(tmp_path: Path) -> None:
    told = _run(
        tmp_path,
        """
        const unload = await load()
        await unload()
        await until(() => kinds().includes("attention"), "the word that it is out")
        const out = said().at(-1)
        await load()
        await until(() => kinds().length > 2, "the word that it is back")
        await pause(100)
        print([kinds(), out])
        """,
    )
    assert told[0] == ["session_start", "attention", "interrupt"], "at rest, as before"
    assert "session_end" not in told[0], "its agent works on, and keeps its tasks"
    event = OpencodeAdapter().decode_event(told[1])
    assert event is not None
    assert "restart the agent" in (event.message or "")


def test_back_in_the_middle_of_a_turn_the_turn_goes_on(tmp_path: Path) -> None:
    told = _run(
        tmp_path,
        """
        const unload = await load()
        await say("do it")
        begins()
        await pause(50)
        await unload()
        await until(() => kinds().includes("attention"), "the word that it is out")
        await load()
        await until(() => kinds().length > 3, "the word that it is back")
        await pause(100)
        const before = kinds()
        ends()
        await until(() => kinds().includes("stop"), "the stop")
        print([before, kinds()])
        """,
    )
    assert told[0] == ["session_start", "prompt", "attention", "tool_done"]
    assert told[1] == [*told[0], "stop"]


def test_a_subagent_that_got_its_answer_works_on_after_the_turn(tmp_path: Path) -> None:
    told = _run(
        tmp_path,
        """
        await load()
        emit("permission.asked", { id: "one", sessionID: ID, action: "shell", resources: [] })
        await until(() => kinds().includes("attention"), "its question")
        emit("permission.replied", { requestID: "one" })
        await until(() => kinds().length > 2, "the word of its answer")
        print(kinds())
        """,
    )
    assert told == ["session_start", "attention", "tool_done"]


@pytest.mark.parametrize("end", ["process.emit('SIGTERM')", "process.stdin.destroy()"])
def test_the_session_ends_with_opencodes_server(end: str, tmp_path: Path) -> None:
    told, journal = _run(
        tmp_path,
        f"""
        const unload = await load()
        process.on("SIGTERM", () => {{}})
        {end}
        await pause(20)
        await unload()
        await until(() => kinds().includes("session_end"), "the end")
        print([kinds(), journal()])
        """,
    )
    assert told == ["session_start", "session_end"]
    assert journal[-1] == "closed"


def test_a_first_message_opencode_refuses_is_said_on_the_row(tmp_path: Path) -> None:
    told, answered = _run(
        tmp_path,
        """
        leave("1", { do: "spawned", text: "refuse this" })
        await load()
        await until(() => kinds().includes("attention"), "the refusal")
        print([said().at(-1), await until(() => answer("1"), "the answer")])
        """,
    )
    assert answered == {"ok": False, "why": "no such model"}
    event = OpencodeAdapter().decode_event(told)
    assert event is not None
    assert event.message == "opencode refused a message rlx gave it (no such model): refuse this"


def test_a_refusal_somebody_waits_for_is_theirs_alone(tmp_path: Path) -> None:
    answered, told = _run(
        tmp_path,
        """
        await load()
        leave("1", { text: "refuse this", wait: 7000 })
        const found = await until(() => answer("1"), "the answer")
        await pause(100)
        print([found, kinds()])
        """,
    )
    assert (answered["ok"], told) == (False, ["session_start"])


def test_a_stop_is_taken_while_a_message_waits_for_rlxs_words(tmp_path: Path) -> None:
    found = _run(
        tmp_path,
        """
        await load()
        let go
        opencode.hold = new Promise((resolve) => (go = resolve))
        leave("1", { text: "one" })
        await until(() => existsSync(`${dir}/door/1.taken`), "the first taken")
        leave("2", { text: "two" })
        leave("3", { do: "interrupt" })
        await until(() => answer("3"), "the stop's answer")
        const second = existsSync(`${dir}/door/2.taken`)
        const before = [opencode.stopped, opencode.prompts.length, second]
        go()
        await until(() => answer("2"), "the second's answer")
        print([before, opencode.prompts])
        """,
    )
    assert found == [[1, 0, True], ["one", "two"]], "both taken at once, and in their order"


def test_a_message_of_another_launch_is_left_alone(tmp_path: Path) -> None:
    left = _run(
        tmp_path,
        """
        await load()
        leave("1", { key: "another", text: "not yours" })
        leave("2", { text: "yours" })
        await until(() => answer("2"), "the answer")
        print([readdirSync(`${dir}/door`).sort(), opencode.prompts])
        """,
    )
    assert left == [["1.json", "2.done", "k.server"], ["yours"]]
    assert json.loads((tmp_path / "door" / "1.json").read_text())["text"] == "not yours"


# --- a limit that opencode waits out ------------------------------------------------------------

_LIMITS = """
const retry = (minutes, type = "provider.rate-limit") =>
  emit("session.retry.scheduled", {
    at: Date.now() + minutes * 60_000,
    error: { type, message: "Too many requests", retryAfterMs: minutes * 60_000 },
  })
const answers = () => emit("session.step.first-token")
const told = async () => (await pause(300), kinds().slice(2))
const unload = await load()
await say("do it")
begins()
answers()
"""


def test_a_limit_opencode_waits_out_is_over_with_the_providers_next_word(tmp_path: Path) -> None:
    """Else the agent reads as at its limit while it works."""
    program = "retry(20); answers(); answers(); print(await told())"
    assert _run(tmp_path, _LIMITS + program) == ["turn_failed", "tool_done"]


def test_a_limit_is_remembered_by_the_plugin_loaded_again(tmp_path: Path) -> None:
    program = """
    retry(20)
    await until(() => kinds().includes("turn_failed"), "the limit")
    await unload()
    await load()
    answers()
    print(await told())
    """
    assert _run(tmp_path, _LIMITS + program) == ["turn_failed", "tool_done"]


@pytest.mark.parametrize("wait", ["0.5", '20, "provider.other"'])
def test_a_short_wait_is_no_limit_and_nothing_ends_with_it(tmp_path: Path, wait: str) -> None:
    assert _run(tmp_path, _LIMITS + f"retry({wait}); answers(); print(await told())") == []


def test_a_turn_that_ends_in_its_limit_leaves_it_standing(tmp_path: Path) -> None:
    program = """
    retry(20)
    emit("session.execution.failed", { error: { type: "provider.rate-limit" } })
    answers()
    print(await told())
    """
    assert _run(tmp_path, _LIMITS + program) == ["turn_failed", "turn_failed"]
