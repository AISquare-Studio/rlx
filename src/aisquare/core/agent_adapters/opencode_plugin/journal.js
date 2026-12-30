// What a session said and used, for rlx's readers: one file of lines a session, in `dir`, only
// ever added to, one JSON record a line. opencode keeps this in a database whose tables change
// from release to release, so rlx writes its own copy from the events, which are its interface.
//
// `event` is given every event of every session this server runs, the launch's own and its
// subagents', in the order opencode sent them. Nothing here waits, and nothing thrown here may
// reach opencode: a hook that throws ends the person's turn.
//
// Every record has `type` and `timestamp`, and `n`, opencode's own number of the event, where it
// has one (it keeps some to itself, so a number may be missing). The types:
//
//   open        a start of opencode on the session: `v`, `session`, `cwd`, `pid`, the version,
//               and `parent` where a session's agent started this one
//   queued      a message taken, not yet given to the model; `unqueued`, taken back
//   prompt      a message of the person's (or of `fleet tell`), as the model gets it
//   note        one of nobody's: `metadata.rlx` says which are rlx's own, `metadata.source` what
//               work of the agent's own ended, `opens` that it began the turn
//   context     what rlx put into the session's instructions
//   turn        `state`: began, ended, failed (`error`) or interrupted (`after: "declined"` when
//               it is the refusal of a permission that ended it)
//   text        the agent's words; `call` and `result`, a tool's, by `id`, `inside` a script
//   step        one model request: its model, effort, agent, `tokens`, `cost` in dollars, and
//               `rates`, the dollars per million of input and output it is worked out at
//   usage       what the session spent beside its steps: its title
//   ask, answer a permission or a question, by `id`
//   compaction, retry, undo, job, shell (the person's own `!` command), title, closed
//
// A long string is cut, its whole length in `cut`. A record with `was` is another session's, of which
// this one is a copy (`opencode_sessions.py`): its past, which it did not spend.
import { appendFileSync, closeSync, fstatSync, mkdirSync, openSync, readSync } from "node:fs"
import path from "node:path"

const VERSION = 1
const MOST_LINE = 128 * 1024 // bytes; rlx reads no line of over twice that
const MOST_WORDS = 64 * 1024 // characters of a message
const MOST_DATA = 16 * 1024 // characters of a tool's input or output
const MOST_ERROR = 2000

const quiet = (act) => {
  try {
    return act()
  } catch {}
}

const cut = (text, most) => {
  if (typeof text !== "string") return { text: "" }
  return text.length > most ? { text: text.slice(0, most), cut: text.length } : { text }
}

const words = (content) =>
  (content ?? [])
    .filter((part) => part.type === "text")
    .map((part) => part.text)
    .join("\n")

// A tool's input with its long strings cut, and whether one was.
const cutInput = (value) => {
  let long
  const walk = (at) => {
    if (typeof at === "string") {
      if (at.length <= MOST_DATA) return at
      long = true
      return at.slice(0, MOST_DATA)
    }
    if (Array.isArray(at)) return at.map(walk)
    if (at && typeof at === "object")
      return Object.fromEntries(Object.entries(at).map(([key, item]) => [key, walk(item)]))
    return at
  }
  return { input: walk(value ?? {}), cut: long }
}

const failure = (error) =>
  error && {
    type: error.type,
    message: cut(error.message, MOST_ERROR).text,
    status: error.status,
    retry_after_ms: error.retryAfterMs,
  }

const KINDS = ["input", "output", "reasoning", "cache_read", "cache_write"]
const none = () => Object.fromEntries(KINDS.map((kind) => [kind, 0]))
const spent = (tokens) =>
  tokens && {
    input: tokens.input ?? 0,
    output: tokens.output ?? 0,
    reasoning: tokens.reasoning ?? 0,
    cache_read: tokens.cache?.read ?? 0,
    cache_write: tokens.cache?.write ?? 0,
  }

const named = (model) => model && `${model.providerID}/${model.id}`
const effort = (model) => (model?.variant && model.variant !== "default" ? model.variant : undefined)

export const openJournal = ({ dir, session, cwd }) => {
  let ctx // opencode's side, a new one each time it loads the plugin again (`attach`)
  const file = (id) => path.join(dir, `${id}.jsonl`)
  const sessions = new Map()

  // Reads on in a session's file: what an earlier start wrote, this one, and another window on the
  // same session, which this process hears nothing of. What it counted, the messages still waiting
  // and whose child it is are known from there alone.
  const catchUp = (id, state) => {
    let fresh
    try {
      const from = openSync(file(id), "r")
      try {
        fresh = Buffer.alloc(Math.max(0, fstatSync(from).size - state.read))
        fresh = fresh.subarray(0, readSync(from, fresh, 0, fresh.length, state.read))
      } finally {
        closeSync(from)
      }
    } catch {
      return
    }
    const whole = fresh.lastIndexOf(10) + 1
    state.read += whole
    state.torn = whole < fresh.length // killed while it wrote
    for (const line of fresh.subarray(0, whole).toString("utf8").split("\n")) {
      const record = quiet(() => JSON.parse(line))
      if (!record) continue
      keep(state, record)
      if (record.type === "open") state.parent ??= record.parent
    }
  }
  const keep = (state, record) => {
    if (record.tokens && !record.was) for (const kind of KINDS) state.tokens[kind] += record.tokens[kind] ?? 0
    if (!record.was) state.cost += record.cost ?? 0 // a copied session begins with nothing spent
    if (record.type === "queued") state.queued.set(record.id, record.item)
    else if (record.id) state.queued.delete(record.id)
  }

  const at = (id, parent) => {
    const known = sessions.get(id)
    if (known) return known
    const state = { queued: new Map(), steps: new Map(), names: new Map(), tokens: none(), cost: 0, read: 0, parent }
    sessions.set(id, state)
    catchUp(id, state)
    if (state.torn) appendFileSync(file(id), "\n")
    const { version } = ctx?.app ?? {}
    const start = { v: VERSION, session: id, cwd, pid: process.pid, opencode: version, parent: state.parent }
    append(id, { type: "open", ...start })
    return state
  }

  const append = (id, record, event) => {
    const { type, ...rest } = record
    const timestamp = new Date(event?.created ?? Date.now()).toISOString()
    let line = JSON.stringify({ type, timestamp, n: event?.durable?.seq, ...rest })
    const size = Buffer.byteLength(line)
    if (size > MOST_LINE) {
      // Too long even so: what names it and counts it is kept, a part of its words, no input.
      const { input, item, fields, resources, save, ...small } = rest
      if (small.text) small.text = small.text.slice(0, MOST_DATA)
      if (item) small.item = { ...item, text: item.text?.slice(0, MOST_DATA), files: undefined, cut: size }
      line = JSON.stringify({ type, timestamp, n: event?.durable?.seq, ...small, cut: size })
    }
    appendFileSync(file(id), `${line}\n`, { mode: 0o600 })
  }

  const put = (id, record, event) => {
    at(id)
    append(id, record, event)
  }

  // Dollars per million, by model. Asked for once at the start, and again for a model not in it.
  const rates = new Map()
  const learn = () => {
    const listed = quiet(() => ctx?.model?.list?.())
    Promise.resolve(listed).then(
      (found) => {
        for (const model of found?.data ?? []) rates.set(`${model.providerID}/${model.id}`, model.cost)
      },
      () => {},
    )
  }
  const rate = (model, tokens) => {
    const costs = rates.get(model) ?? []
    const prompt = tokens.input + tokens.cache_read + tokens.cache_write
    const tiers = costs.filter((cost) => cost.tier && prompt > cost.tier.size)
    tiers.sort((a, b) => b.tier.size - a.tier.size)
    const cost = tiers[0] ?? costs.find((item) => !item.tier)
    return cost && { input: cost.input, output: cost.output }
  }
  const bill = (model, tokens, cost) => {
    const counted = spent(tokens)
    return counted ? { tokens: counted, cost, rates: rate(model, counted) } : {}
  }

  // opencode says nothing of the request that makes a title, but counts it in the session's sum:
  // it is what that holds beyond the records here.
  const settle = (id, event) => {
    const state = at(id)
    if (!state.total) return
    catchUp(id, state)
    const over = Object.fromEntries(
      KINDS.map((kind) => [kind, Math.max(0, state.total.tokens[kind] - state.tokens[kind])]),
    )
    if (!KINDS.some((kind) => over[kind])) return
    const cost = Math.max(0, Number((state.total.cost - state.cost).toFixed(10)))
    const { model } = state
    put(id, { type: "usage", source: "side", model, tokens: over, cost, rates: rate(model, over) }, event)
  }

  const message = (item) => {
    const { text, description, metadata, files } = item.payload ?? {}
    const kind = item.type === "user" ? "prompt" : "note"
    const attached = (files ?? []).map((one) => one.name ?? one.uri).filter((name) => typeof name === "string")
    return {
      kind,
      ...cut(text, MOST_WORDS),
      description,
      metadata,
      files: attached.length ? attached.map((name) => name.slice(0, 500)) : undefined,
    }
  }
  const step = (id, data, event, more) => {
    const { steps } = at(id)
    const ran = steps.get(data.assistantMessageID) ?? {}
    steps.delete(data.assistantMessageID)
    const billed = bill(ran.model, data.tokens, data.cost)
    put(id, { type: "step", id: data.assistantMessageID, ...ran, ...more, ...billed }, event)
  }
  const result = (id, data, event, more) =>
    put(id, { type: "result", id: data.id, ...more, ...cut(words(data.content), MOST_DATA) }, event)
  const compacted = (id, data, event, state) => {
    const model = named(data.model)
    const billed = bill(model, data.tokens, data.cost)
    const said = cut(data.text, MOST_DATA)
    const error = failure(data.error)
    put(id, { type: "compaction", state, reason: data.reason, model, error, ...said, ...billed }, event)
  }
  const over = (id, record, event) => {
    settle(id, event)
    put(id, { type: "turn", ...record }, event)
  }

  const on = {
    "session.created": (id, data) => at(id, data.parentID),
    "session.renamed": (id, data, event) => put(id, { type: "title", text: data.title }, event),
    "session.inbox.enqueued": (id, data, event) => {
      if (["user", "synthetic"].includes(data.item.type))
        put(id, { type: "queued", id: data.inboxID, item: message(data.item) }, event)
    },
    "session.inbox.cancelled": (id, data, event) => put(id, { type: "unqueued", id: data.inboxID }, event),
    "session.inbox.delivered": (id, data, event) => {
      const state = at(id)
      catchUp(id, state)
      const item = state.queued.get(data.inboxID)
      if (!item) return
      const { kind, ...rest } = item
      const opens = kind === "note" && !rest.metadata?.rlx && !state.given ? true : undefined
      if (rest.metadata?.rlx !== "context") state.given = true
      put(id, { type: kind, id: data.inboxID, opens, ...rest }, event)
    },
    "session.synthetic": (id, data, event) =>
      put(id, { type: "note", ...message({ type: "synthetic", payload: data }), kind: undefined }, event),
    "session.execution.started": (id, data, event) => {
      at(id).declined = at(id).given = false
      put(id, { type: "turn", state: "began" }, event)
    },
    "session.execution.succeeded": (id, data, event) => over(id, { state: "ended" }, event),
    "session.execution.failed": (id, data, event) =>
      over(id, { state: "failed", error: failure(data.error) }, event),
    "session.execution.interrupted": (id, data, event) => {
      const after = at(id).declined ? "declined" : undefined
      over(id, { state: "interrupted", reason: data.reason, after }, event)
    },
    "session.step.started": (id, data) => {
      const model = named(data.model)
      at(id).steps.set(data.assistantMessageID, { model, effort: effort(data.model), agent: data.agent })
      if (!rates.has(model)) learn()
    },
    "session.step.ended": (id, data, event) => step(id, data, event, { finish: data.finish }),
    "session.step.failed": (id, data, event) =>
      step(id, data, event, { finish: "failed", error: failure(data.error) }),
    "session.text.ended": (id, data, event) => {
      if (data.text) put(id, { type: "text", step: data.assistantMessageID, ...cut(data.text, MOST_WORDS) }, event)
    },
    "session.tool.input.started": (id, data) => at(id).names.set(data.id, data.name),
    "session.tool.called": (id, data, event) => {
      const name = at(id).names.get(data.id)
      const call = { type: "call", id: data.id, step: data.assistantMessageID, name }
      put(id, { ...call, ...cutInput(data.input) }, event)
    },
    "session.tool.success": (id, data, event) => result(id, data, event, { ok: true }),
    "session.tool.failed": (id, data, event) =>
      result(id, data, event, { ok: false, error: failure(data.error) }),
    "session.retry.scheduled": (id, data, event) => {
      const until = new Date(data.at).toISOString()
      put(id, { type: "retry", attempt: data.attempt, at: until, error: failure(data.error) }, event)
    },
    "session.compaction.started": (id, data, event) =>
      put(id, { type: "compaction", state: "began", reason: data.reason }, event),
    "session.compaction.ended": (id, data, event) => compacted(id, data, event, "ended"),
    "session.compaction.failed": (id, data, event) => compacted(id, data, event, "failed"),
    "session.revert.staged": (id, data, event) =>
      put(id, { type: "undo", state: "staged", to: data.revert?.messageID }, event),
    "session.revert.cleared": (id, data, event) => put(id, { type: "undo", state: "cleared" }, event),
    "session.revert.committed": (id, data, event) => put(id, { type: "undo", state: "committed" }, event),
    "session.shell.started": (id, data, event) => {
      const { text } = cut(data.shell.command, MOST_DATA)
      put(id, { type: "shell", state: "began", id: data.shell.id, command: text }, event)
    },
    "session.shell.ended": (id, data, event) => {
      const { shell, output } = data
      const said = cut(output?.output, MOST_DATA)
      put(id, { type: "shell", state: "ended", id: shell.id, exit: shell.exit, ...said }, event)
    },
    "session.usage.updated": (id, data) => {
      at(id).total = { cost: data.cost, tokens: spent(data.tokens) }
    },
    "permission.asked": (id, data, event) => {
      const { action, resources, source } = data
      put(id, { type: "ask", kind: "permission", id: data.id, call: source?.id, action, resources }, event)
    },
    "permission.replied": (id, data, event) => {
      if (data.reply === "reject") at(id).declined = true
      put(id, { type: "answer", kind: "permission", id: data.requestID, reply: data.reply }, event)
    },
    "form.created": (id, data, event) => {
      const { metadata, title, fields } = data.form
      const kind = metadata?.kind ?? "form"
      put(id, { type: "ask", kind, id: data.form.id, call: metadata?.tool?.id, title, fields }, event)
    },
    "form.replied": (id, data, event) =>
      put(id, { type: "answer", kind: "form", id: data.id, reply: "answered" }, event),
    "form.cancelled": (id, data, event) =>
      put(id, { type: "answer", kind: "form", id: data.id, reply: "dismissed" }, event),
    "experimental.job.updated": (id, data, event) => {
      const { kind, status, title, childSessionID } = data.info
      put(id, { type: "job", id: data.info.id, kind, state: status, title, session: childSessionID }, event)
    },
  }

  // The two things no event tells. A hook of opencode's is waited for: these only write a line.
  const hook = (domain, name, act) => {
    const set = quiet(() => domain?.hook?.(name, (event) => void quiet(() => act(event))))
    Promise.resolve(set).catch(() => {})
  }
  const attach = (its) => {
    ctx = its
    at(session)
    learn()
    // A call a script makes inside `execute`.
    hook(ctx?.tool, "execute.before", (call) => {
      if (!call.codemode) return
      const made = { type: "call", id: call.id, step: call.messageID, inside: "execute", name: call.tool }
      put(call.sessionID, { ...made, ...cutInput(call.input) })
    })
    hook(ctx?.tool, "execute.after", (call) => {
      if (!call.codemode) return
      const given = call.result?.output
      const text = typeof given === "string" ? given : JSON.stringify(given ?? "")
      const ok = call.status === "completed"
      put(call.sessionID, { type: "result", id: call.id, ok, error: failure(call.error), ...cut(text, MOST_DATA) })
    })
    // The model of a title.
    hook(ctx?.session, "model.request", (request) => {
      if (["title", "generate"].includes(request.kind)) at(request.sessionID).model = named(request.model)
    })
  }

  mkdirSync(dir, { recursive: true, mode: 0o700 })

  return {
    path: file,
    attach,
    event(event) {
      const act = on[event?.type]
      if (!act) return
      const data = event.data ?? {}
      const id = data.sessionID ?? data.form?.sessionID ?? data.info?.sessionID
      if (id) quiet(() => act(id, data, event))
    },
    // What rlx put into the launch's own session as instructions, which no event says.
    context(text) {
      if (text) quiet(() => put(session, { type: "context", ...cut(text, MOST_WORDS) }))
    },
    close() {
      for (const id of sessions.keys())
        quiet(() => {
          settle(id)
          put(id, { type: "closed" })
        })
    },
  }
}
