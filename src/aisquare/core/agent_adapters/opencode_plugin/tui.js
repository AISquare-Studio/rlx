// The part of rlx's plugin that runs in opencode's window, which loads it once `index.js` is there.
//
// The window shows the launch's session and its subagents', no other. `index.js` begins the
// session with its first message, and a window opened with nothing to send stays on its first
// screen: this leads it there. And it leads a person back who went elsewhere (`/sessions`,
// `/new`): the account's other sessions belong to other agents, whose windows would not show
// what is typed to them here, and rlx knows nothing of one begun here.
//
// One a person opened by hand (`hand`) goes to any session of the folder it was opened for, and
// its first screen is that folder's, not that of the one it started in.
//
// A launch's window ends with its server (`served.js`), a person's own does not: they see it.
import { writeSync } from "node:fs"
import { same } from "./apart.js"
import { askOnlyFor } from "./ask.js"
import { whileServed } from "./served.js"

const LOOK_MS = 250
const WHY = "This window stays on its rlx agent's session. For another one, start another agent."
const ENDED = "opencode's own server is gone, so rlx closed this window.\n"

const byHand = ({ client, data, ui: { router, toast } }, { session, window, folder, first }) => {
  const works = askOnlyFor(client, [folder, window], data.session.get)
  const home = { type: "home", location: { directory: folder } }
  let last = first ? { type: "session", sessionID: session } : home // of this folder's, shown last
  let timer
  let over = false
  // Where a route works; `undefined`: nowhere, or the window has not read it yet.
  const where = ({ type, location, sessionID }) =>
    type === "home" ? (location?.directory ?? window) : works(sessionID)
  const look = () => {
    const now = router.current()
    const at = where(now)
    if (at === undefined || same(at, folder)) {
      if (at !== undefined) last = now.type === "home" ? home : { type: "session", sessionID: now.sessionID }
      return
    }
    if (same(at, window)) {
      if (now.type === "session") return // begun before this was there: `hand.js` takes it over
    } else toast.show({ message: `This window works in ${folder}. For another folder, open one there.` })
    const gone = where(last)
    router.navigate(gone === undefined || same(gone, folder) ? last : home)
  }
  // Once it knows the models there: a message sent without one is not taken.
  data.location
    .sync({ directory: folder })
    .catch(() => {})
    .then(() => {
      if (over) return
      look()
      timer = setInterval(look, LOOK_MS)
    })
  return () => {
    over = true
    clearInterval(timer)
  }
}

export default {
  id: "aisquare.rlx.window",
  async setup(context) {
    const { plugins = [] } = JSON.parse(process.env.OPENCODE_CONFIG_CONTENT || "{}")
    const mine = plugins.map((one) => one.options).find((options) => options?.window)
    if (!mine) return
    if (mine.hand) return byHand(context, mine)
    const { session, window, folder } = mine
    askOnlyFor(context.client, [folder, window], context.data.session.get)
    const { router, toast } = context.ui
    let begun = false
    let been = false // the window has shown it
    // One the window has not read yet may be a subagent's.
    const { get, root } = context.data.session
    const elsewhere = ({ type, sessionID }) =>
      type === "home" || (type === "session" && get(sessionID) && root(sessionID) !== session)
    const stay = () => {
      const away = elsewhere(router.current())
      if (!begun) return
      if (away) {
        // Said first: the move calls this again before it returns.
        if (been) toast.show({ message: WHY })
        router.navigate({ type: "session", sessionID: session })
      }
      been = true
    }
    const begin = () => {
      begun = true
      stay()
    }
    const stop = context.data.on("session.created", ({ data }) => {
      if (data.sessionID === session) begin()
    })
    // It may have begun before this was there.
    context.client.session.get({ sessionID: session }).then(begin, () => {})
    // The window's own library says when its place changes; without it, a look now and then does.
    const solid = await import("solid-js").catch(() => undefined)
    const timer = solid ? undefined : setInterval(stay, LOOK_MS)
    const unfollow = solid?.createRoot((dispose) => {
      solid.createEffect(stay)
      return dispose
    })
    const unwatch = whileServed(mine, () => {
      process.exitCode = 1 // a crash to rlx, which offers Restart
      process.once("exit", () => writeSync(2, ENDED))
      context.renderer.destroy()
    })
    return () => {
      unwatch()
      clearInterval(timer)
      unfollow?.()
      stop()
    }
  },
}
