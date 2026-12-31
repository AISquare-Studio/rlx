// The recorder tests/capture_opencode.py loads into opencode: every event of the server's and
// the tool, permission and prompt hooks, one JSON line each, in the order opencode gave them.
import { appendFileSync } from "node:fs"

const plain = (value) => JSON.parse(JSON.stringify(value ?? null))

export default {
  id: "rlx.recorder",
  async setup(ctx) {
    const write = (kind, data) =>
      appendFileSync(ctx.options.log, JSON.stringify({ kind, data: plain(data) }) + "\n")
    const stop = new AbortController()
    const listen = async () => {
      for await (const event of ctx.event.subscribe({ signal: stop.signal })) write("event", event)
    }
    listen().catch(() => {}) // aborted as the window closes
    for (const [domain, hook] of [
      ["session", "prompt"],
      ["tool", "execute.before"],
      ["tool", "execute.after"],
      ["permission", "evaluate"],
    ])
      await ctx[domain].hook(hook, (given) => write(`${domain}.${hook}`, given))
    write("loaded", { version: ctx.app.version })
    return () => {
      write("closed", {})
      stop.abort()
    }
  },
}
