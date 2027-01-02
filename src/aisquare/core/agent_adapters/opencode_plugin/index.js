// rlx's plugin for opencode, loaded for one launch by its folder's path.
//
// It tells rlx what this launch's session does, one event after another, through the hook
// command every agent's hooks run (`rlx hook event --agent opencode`, JSON on stdin), and it
// takes the messages rlx leaves in the launch's own folder, the first of them too: no message of
// rlx's runs where this file did not load. opencode sets no time limit on a
// hook, and one that throws ends the person's turn: every hook here has a limit and catches
// all, so an rlx that is slow or gone costs a turn nothing but rlx's own words.
//
// opencode loads it once for each folder it works in. The window has one of rlx's own, where this
// does one thing: it creates the launch's session in the project's, and the rest is done there.
//
// Its options: `session`, the id this launch runs; `window`, the window's folder, and `folder`,
// the session's; `hook`, the command and its arguments;
// `agent` and `model` (none for opencode's own choice), what the launch runs as; `limits`, the
// rules that hold whichever agent works for it; `door`, the folder of its messages, and `key`,
// which each of them carries; `journal`, the folder of its record (`journal.js`); `models`, where
// the list of the account's models is kept (`models.js`); `guard`, what
// is refused or asked about before it is done (`guard.js`); `shell`, what the agent's own shell has
// for each variable the launch set, null for one it does not have; `above`, the settings above the
// project to look out for (`above.js`), null where the launch goes without its settings. With
// `hand` a person opened the window (`hand.js`): there are the two folders, and `first`, what
// they said on its line, with the `session` that is for. No rlx is told. Or
// `once` alone: a single answer with no window and no rlx to tell (`once.js`).
//
// `tui.js` beside it is the part that runs in the window, which ends once this one's process is
// gone (`served.js`), and `apart.js` what holds in any other folder than those two.
//
// opencode unloads a plugin and loads it again while an agent works, whenever one before it in its
// list changes (2.7.0, `core/src/plugin.ts`): the next load goes on with what this one knew
// (`fresh`), and only the end of opencode itself ends the session.
//
// A subagent is a session of its own under the launch's, and works on after the turn that
// started it is over. It is held to the same limits, its questions are the launch's, and a
// launch that is stopped stops it.
import { spawn } from "node:child_process"
import { readdirSync, readFileSync, renameSync, unlinkSync, watch, writeFileSync } from "node:fs"
import path from "node:path"
import { watchAbove } from "./above.js"
import { apart, same } from "./apart.js"
import { openGuard } from "./guard.js"
import { byHand } from "./hand.js"
import { openJournal } from "./journal.js"
import { keepModels } from "./models.js"
import { once } from "./once.js"
import { serves } from "./served.js"

const LOOK_MS = 1_000 // behind the watch of the door
const LOOK_ALONE_MS = 250 // where the door cannot be watched
const SETTLED_MS = 250
const BACK_MS = 10_000 // a plugin that is loaded again is back long before
const LIMIT_MS = { session_start: 20_000, prompt: 20_000, stop: 20_000, session_end: 2_500 }
const LIMIT_OTHER_MS = 10_000
const OPENING_MS = 30_000
// opencode retries a provider's limit by itself, for as long as the provider asks. A wait longer
// than this is told as the limit it is, so rlx can move the work.
const LONG_RETRY_MS = 60_000
const RETRIED_LIMITS = ["provider.rate-limit", "provider.quota"]

// What rlx asks a person about itself, beside opencode's own questions.
const OURS = ["above", "plugin"]

const text = (error) => String((error && error.message) || error).slice(0, 300)

const quiet = (act) => {
  try {
    return act()
  } catch {}
}

// The tools opencode has by itself: what it has in the window's folder, where no one else brings
// any. Both of this plugin's folders are in one process, not surely in one copy of this file.
const BUILTIN = Symbol.for("aisquare.rlx.builtin")

// What is known of each launch's session, over every load.
const KNOWN = Symbol.for("aisquare.rlx.sessions")
const fresh = () => ({
  loaded: Date.now(),
  first: true, // no prompt has come yet
  started: undefined, // rlx is told that this session runs here: done once it knows
  heard: false, // it has been, or is being told
  up: false, // that is done
  pack: undefined, // rlx's words for the session's instructions, until they are there
  running: false, // a turn is
  runs: 0, // how many have begun, or were asked for
  prompted: false, // the turn about to run is one a prompt began
  kept: false, // the turn that runs is one rlx's own words kept going
  summing: false, // what runs is a summary asked for at rest, which is no turn
  limited: false, // rlx is told of a limit that opencode waits out by itself
  turn: 0,
  open: new Map(), // the questions nobody has answered: who asks, and what rlx is told
  told: Promise.resolve({}), // the last of what rlx was told
  keep: undefined, // what rlx wants of the summary it asked for
  book: {},
  watching: false, // the settings above the project
  load: undefined, // the load that has it now
  leaves: () => {}, // tells rlx that the session ends, once
  left: undefined, // it is told, or is being told
})

// Whether opencode's server ends: it does on a signal, or once its window is gone, which holds the
// other end of its input (2.7.0, `cli/src/server-process.ts`). After a signal it has three seconds
// for all it has to close, so rlx is told at once and not when it is the plugin's turn.
const ENDS = Symbol.for("aisquare.rlx.ends")
const noteEnd = () => {
  if (ENDS in globalThis) return
  globalThis[ENDS] = false
  const leave = () => {
    globalThis[ENDS] = true
    for (const { leaves } of globalThis[KNOWN]?.values() ?? []) quiet(leaves)
  }
  for (const signal of ["SIGTERM", "SIGINT"]) process.prependListener(signal, leave)
}
const ends = () => globalThis[ENDS] || process.stdin.readableEnded || process.stdin.destroyed

const after = (ms) => new Promise((resolve) => setTimeout(resolve, ms).unref())
const rows = (found) => found?.data ?? found ?? []

// In the window's folder: the session, unless the launch came back to it, and its own folder
// awake, with the plugin there.
const begin = async (ctx) => {
  const { session, folder, agent, model, limits, hand } = ctx.options
  // The account's servers run beside the session; a second of each here would serve nobody.
  await ctx.mcp.transform((servers) => {
    for (const [name] of servers.list()) servers.remove(name)
  })
  if (hand) return byHand(ctx)
  await ctx.tool.transform((editor) => {
    globalThis[BUILTIN] = new Set(editor.list().map(({ id }) => id))
  })
  const there = await ctx.session.get({ sessionID: session }).catch(() => undefined)
  const { location } =
    there ??
    (await ctx.session.create({
      id: session,
      location: { directory: folder },
      agent,
      ...(model ? { model } : {}),
      ...(limits ? { permissions: limits } : {}),
    }))
  await ctx.vcs.get({ location: { directory: location.directory } })
}

export default {
  id: "aisquare.rlx",
  async setup(ctx) {
    const { session, window, folder, hook, agent, model, limits, door, key, journal, guard, above, models } =
      ctx.options ?? {}
    const { shell = {} } = ctx.options ?? {}
    if (ctx.options?.once) return once(ctx)
    if (!window) return
    if (door) quiet(() => serves({ door, key }))
    const cwd = ctx.location?.directory ?? process.cwd()
    if (cwd === window) return begin(ctx)
    if (!same(cwd, folder))
      return apart(ctx, `This window works in ${folder}. For another folder, open one there.`)
    if (!Array.isArray(hook) || !hook.length) return
    noteEnd()
    const known = (globalThis[KNOWN] ??= new Map())
    const back = known.has(session)
    if (!back) known.set(session, fresh())
    const state = known.get(session)
    const load = (state.load = {})
    const { open } = state
    if (!back) state.book = quiet(() => openJournal({ dir: journal, session, cwd })) ?? {}
    const { book } = state
    quiet(() => book.attach?.(ctx))

    // One hook command. Its answer is what it prints, `{}` for none.
    const run = (kind, facts) =>
      new Promise((resolve) => {
        let out = ""
        let child
        // The hook of the end goes on without opencode, however long it takes: the window ends all
        // of its server's process group, those three seconds over. Here it is only waited for.
        const alone = kind === "session_end"
        const end = () => {
          clearTimeout(timer)
          try {
            resolve(JSON.parse(out) ?? {})
          } catch {
            resolve({})
          }
        }
        const timer = setTimeout(() => {
          try {
            if (alone) child?.unref()
            else child?.kill("SIGKILL")
          } catch {}
          end()
        }, LIMIT_MS[kind] ?? LIMIT_OTHER_MS)
        try {
          const detached = alone && process.platform !== "win32"
          child = spawn(hook[0], hook.slice(1), { cwd, detached, stdio: ["pipe", "pipe", "ignore"] })
          child.on("error", end)
          child.on("close", end)
          child.stdin.on("error", () => {})
          child.stdout.on("data", (data) => (out += data))
          const payload = {
            hook_event_name: kind,
            session_id: session,
            cwd,
            transcript_path: book.path?.(session),
            ...facts,
          }
          child.stdin.end(JSON.stringify(payload))
        } catch {
          end()
        }
      })

    // In the order they came, each after the one before it has ended, with the turn it came in.
    const tell = (kind, facts = {}) => {
      const said = { turn_id: state.turn, ...facts }
      return (state.told = state.told.then(() => (state.left ? {} : run(kind, said))))
    }
    state.leaves = () => (state.left ??= state.heard ? run("session_end", { reason: "exit" }) : Promise.resolve())

    // Every subagent's session under `id`, theirs too.
    const under = async (id) => {
      const found = await ctx.session.list({ parentID: id })
      const all = await Promise.all(rows(found).map(async (one) => [one, ...(await under(one.id))]))
      return all.flat()
    }
    const parents = new Map() // each session's own parent, once asked
    const ours = async (id) => {
      for (let at = id; at; at = parents.get(at)) {
        if (at === session) return true
        if (!parents.has(at)) parents.set(at, (await ctx.session.get({ sessionID: at })).parentID)
      }
      return false
    }

    // The launch's own agent and model. A prompt sent as the window opens, while it still knows
    // only opencode's built-in agents, puts the session on `build` as it goes, a resumed one too
    // (2.7.0): so this is asked again at the first prompt, if that comes so early. What a person
    // picks in the window later stays.
    const settle = async () => {
      const now = await ctx.session.get({ sessionID: session })
      if (agent && now.agent !== agent) await ctx.session.switchAgent({ sessionID: session, agent })
      const has = now.model ?? {}
      if (model && ["providerID", "id", "variant"].some((part) => has[part] !== model[part]))
        await ctx.session.switchModel({ sessionID: session, model })
    }

    // The session's own rules come after any agent's, and a subagent's session is born with
    // them. One from before this start has those of its day.
    const limit = async () => {
      if (!limits) return
      const now = await ctx.session.get({ sessionID: session })
      for (const one of [now, ...(await under(session))])
        if (JSON.stringify(one.permissions) !== JSON.stringify(limits))
          await ctx.session.update({ sessionID: one.id, permissions: limits })
    }

    // rlx's start pack stands in the session's instructions, which a summary leaves as they are:
    // a new one takes its place.
    const place = async () => {
      const { pack } = state
      if (!pack) return
      await ctx.session.instructions.entry.put({ sessionID: session, key: "rlx", value: pack })
      if (state.pack !== pack) return
      state.pack = undefined
      quiet(() => book.context?.(pack))
    }
    const brief = async (source, facts = {}) => {
      state.heard = true
      const { context } = await tell("session_start", { source, ...facts })
      if (context) state.pack = context
      await place().catch(() => {}) // the next prompt tries again
    }
    // One begun by a load that is gone may never end. What rlx was told it is told once.
    if (!state.up)
      state.started = state.heard
        ? state.told.then(place).catch(() => {}).then(() => void (state.up = true))
        : undefined
    const start = (source, alone = false) =>
      (state.started ??= (async () => {
        await limit().catch(() => {})
        await settle().catch(() => {})
        await brief(source, { at_rest: alone && !state.runs })
        state.up = true
      })())

    await ctx.session.hook("prompt", async (event) => {
      if (event.sessionID !== session) return
      state.runs++ // it begins once this is done
      try {
        await start("startup")
        await place().catch(() => {})
        if (state.first && Date.now() - state.loaded < OPENING_MS) await settle().catch(() => {})
        state.first = false
        if (!state.running || state.summing) {
          state.turn = Date.now()
          state.prompted = !state.running
          state.summing = false
        }
        const { context } = await tell("prompt", {
          prompt: event.prompt.text,
          handed: { handed: "tell", spawned: "spawn" }[event.metadata?.rlx], // by no person's keyboard
        })
        remind() // a message sent past a question answers nothing
        if (context)
          await ctx.session.synthetic({
            sessionID: session,
            text: context,
            description: "rlx: from the board",
            metadata: { rlx: "context" },
            resume: false,
          })
      } catch {}
    })

    await ctx.session.hook("compaction", (event) => {
      if (event.sessionID !== session || !state.keep) return
      // At the end, before opencode's own words: all that comes first is in the provider's cache.
      event.messages.push({ role: "user", content: [{ type: "text", text: state.keep }] })
    })

    if (guard) {
      const { before, evaluate } = openGuard(guard, cwd, () => globalThis[BUILTIN])
      await ctx.tool.hook("execute.before", before)
      await ctx.permission.hook("evaluate", evaluate)
    }

    await ctx.shell.hook("create.before", (event) => {
      for (const [name, value] of Object.entries(shell)) {
        if (value === null) delete event.env[name]
        else event.env[name] = value
      }
    })

    // A question still open is told again after whatever would read as its end; past the turn's
    // own, a subagent asks it, and rlx takes nothing more of a turn that is over.
    const remind = () => {
      const left = [...open.values()].pop()
      if (!left) return
      if (!state.running) state.turn = Date.now()
      return tell("attention", left.says)
    }
    const ask = (by, id, says) => {
      open.set(id, { by, says })
      return remind()
    }
    const answered = (id) => {
      open.delete(id)
      if (open.size) return remind()
      // rlx's own come at rest too, where no end of a turn follows to say that nothing runs. A
      // message that has just come begins one.
      const rests = !state.running && !state.prompted
      return tell(OURS.includes(id) && rests ? "interrupt" : "tool_done")
    }
    // The next message after them says so again, for as long as they are there.
    if (above && !state.watching) {
      state.watching = true
      watchAbove(above, (came) =>
        came.length ? ask("above", "above", { asks: "settings", resources: came }) : answered("above"),
      )
    }
    const over = () => {
      state.running = state.kept = state.summing = state.limited = false
      for (const [id, { by }] of open) if (by === session) open.delete(id)
    }
    // The turn that failed, with the wait its provider named, whole: opencode's own next try comes
    // after fifteen minutes at the most.
    const failed = (error) =>
      tell("turn_failed", {
        error: error?.type,
        message: error?.message,
        lifts_in_ms: error?.retryAfterMs,
      })
    const seen = {
      "session.inbox.enqueued": ({ item }) => {
        if (item.type === "compaction" && !state.running) state.summing = true
      },
      "session.execution.started": () => {
        state.running = true
        state.runs++
        if (state.summing) return
        // Of its own: a subagent's result came in, or rlx's words before a stop.
        if (!state.prompted) {
          state.turn = Date.now()
          tell("tool_done")
        }
        state.prompted = false
      },
      "session.execution.succeeded": async () => {
        state.running = false
        if (state.summing) return (state.summing = false)
        const { again } = await tell("stop", { stop_hook_active: state.kept })
        state.kept = Boolean(again)
        if (!again) return remind()
        await ctx.session.synthetic({
          sessionID: session,
          text: again,
          description: "rlx: before you stop",
          metadata: { rlx: "again" },
        })
      },
      "session.execution.failed": ({ error }) => {
        over()
        failed(error)
        return remind()
      },
      "session.retry.scheduled": ({ at, error }) => {
        if (at - Date.now() <= LONG_RETRY_MS || !RETRIED_LIMITS.includes(error?.type)) return
        state.limited = true
        return failed(error)
      },
      // The provider answers again: the turn goes on.
      "session.step.first-token": () => {
        if (!state.limited) return
        state.limited = false
        return remind() ?? tell("tool_done")
      },
      "session.compaction.ended": () => {
        state.keep = undefined
        return brief("compact", { at_rest: state.summing })
      },
      "session.compaction.failed": () => (state.keep = undefined),
      "session.execution.interrupted": ({ reason }) => {
        over()
        tell("interrupt", { reason })
        return remind()
      },
    }
    // These a subagent's session has too.
    const questions = {
      "permission.asked": ({ id, sessionID, action, resources }) =>
        ask(sessionID, id, { asks: "permission", action, resources }),
      "form.created": ({ form }) => ask(form.sessionID, form.id, { asks: "question" }),
      "permission.replied": ({ requestID }) => answered(requestID),
      "form.replied": ({ id }) => answered(id),
      "form.cancelled": ({ id }) => answered(id),
    }
    const stop = new AbortController()
    const listen = async () => {
      for await (const event of ctx.event.subscribe({ signal: stop.signal })) {
        quiet(() => book.event?.(event))
        const data = event.data ?? {}
        const by = data.sessionID ?? data.form?.sessionID
        const question = questions[event.type]
        if (by !== session && !(question && (await ours(by).catch(() => false)))) continue
        // Not waited for: the queue keeps the order, and the next event is read meanwhile.
        Promise.resolve((question ?? seen[event.type])?.(data)).catch(() => {})
      }
    }
    listen().catch(() => {})

    // What came while no load listened went by: whether a turn runs, and what is asked.
    const catchUp = async () => {
      let { runs } = state // counted before opencode is asked: its answer may be of a moment ago
      const rests = ctx.session.wait({ sessionID: session }).then(() => true)
      const ended = async () => {
        await after(SETTLED_MS) // the word of its end may be on its way
        if (state.load === load && state.running && state.runs === runs)
          seen["session.execution.succeeded"]().catch(() => {})
      }
      if (await Promise.race([rests, after(SETTLED_MS)])) await ended()
      else {
        if (!state.running) seen["session.execution.started"]()
        runs = state.runs
        // The answer may only have been slow, with no turn there to end.
        rests.then(ended).catch(() => {})
      }
      const asked = new Map()
      for (const { id } of [{ id: session }, ...(await under(session))]) {
        const forms = rows(await ctx.session.form.list({ sessionID: id }))
        for (const form of forms) asked.set(form.id, ["form.created", { form }])
        for (const one of rows(await ctx.session.permission.list({ sessionID: id })))
          asked.set(one.id, ["permission.asked", one])
      }
      for (const id of [...open.keys()]) if (!asked.has(id) && !OURS.includes(id)) answered(id)
      for (const [id, [type, data]] of asked) if (!open.has(id)) questions[type](data)
    }
    if (back) {
      if (open.has("plugin")) answered("plugin")
      if (state.heard) catchUp().catch(() => {})
    }
    keepModels({ ...models, ctx, signal: stop.signal }).catch(() => {})

    // The door: rlx leaves `<id>.json`; the rename says which of the two has it. One with another
    // key is for the session's next launch, which begins while this one ends.
    const act = async (message) => {
      if (message.do === "interrupt") {
        const all = [session, ...(await under(session).catch(() => [])).map((one) => one.id)]
        await Promise.all(all.map((sessionID) => ctx.session.interrupt({ sessionID, resume: false })))
      } else if (message.do === "compact") {
        state.keep = message.keep
        await ctx.session.compact({ sessionID: session })
      } else {
        await ctx.session.prompt({
          sessionID: session,
          text: message.text,
          metadata: { rlx: ["first", "spawned"].includes(message.do) ? message.do : "handed" },
          delivery: state.running ? "queue" : "steer",
        })
      }
    }
    // Said on the row, after the start, which would clear it.
    const refused = async (message, why) => {
      await state.started?.catch(() => {})
      if (!state.running) state.turn = Date.now()
      return tell("attention", { asks: "refused", why, resources: [String(message.text ?? message.do)] })
    }
    // rlx waits `wait` ms for the answer; for a first message's nobody does.
    const answer = async (message, mine, taken) => {
      let said = { ok: true }
      try {
        await act(message)
      } catch (error) {
        said = { ok: false, why: text(error) }
        if (Date.now() - taken > (message.wait ?? -1)) refused(message, said.why)
      }
      try {
        writeFileSync(`${mine}.part`, JSON.stringify(said), { mode: 0o600 })
        renameSync(`${mine}.part`, `${mine}.done`)
        unlinkSync(`${mine}.taken`)
      } catch {}
    }
    const waiting = () => readdirSync(door).filter((name) => name.endsWith(".json")).sort()
    const read = (name) => {
      const message = JSON.parse(readFileSync(path.join(door, name), "utf8"))
      return message.key === key ? message : undefined
    }
    let line = Promise.resolve() // of the messages, each after the one before it
    const take = (name) => {
      const file = path.join(door, name)
      const mine = file.slice(0, -".json".length)
      let message
      try {
        message = read(name)
        if (!message) return
        renameSync(file, `${mine}.taken`)
      } catch {
        return // taken back
      }
      const taken = Date.now()
      if (message.do === "interrupt") answer(message, mine, taken)
      else line = line.then(() => answer(message, mine, taken))
    }
    let ready = false // once it is known whether the session was there before
    const look = () => {
      if (ready) quiet(() => waiting().forEach(take))
    }
    let timer
    const every = (ms) => {
      clearInterval(timer)
      timer = setInterval(look, ms)
    }
    const rings = door && quiet(() => watch(door, look).on("error", () => every(LOOK_ALONE_MS)))
    if (door) every(rings ? LOOK_MS : LOOK_ALONE_MS)

    // rlx knows of the agent from here on, a first message or none: without one it waits for its
    // first, unless a turn may have begun while no load listened. A session with something said in
    // it is one a launch came back to.
    const alone = () => !door || !quiet(() => waiting().some((name) => quiet(() => read(name)?.text)))
    ctx.session
      .context({ sessionID: session })
      .then(
        (said) =>
          void start((said.data ?? said).length ? "resume" : "startup", !back && alone()).catch(
            () => {},
          ),
        () => {},
      )
      .then(() => {
        ready = Boolean(door)
        look()
      })

    return async () => {
      clearInterval(timer)
      quiet(() => rings?.close())
      stop.abort()
      if (ends()) {
        quiet(() => book.close?.())
        await state.leaves()
        return
      }
      // Out while opencode goes on: nothing checks the agent's commands then, or takes a message.
      after(BACK_MS).then(() => {
        if (state.load === load && state.heard && !ends()) ask("plugin", "plugin", { asks: "plugin" })
      })
    }
  },
}
