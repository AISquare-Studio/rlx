// opencode reads a folder's settings as soon as its server is asked for anything there, before a
// plugin could say no. So the window does not ask: `client` is what it sends all its requests
// with, and one for another folder than `folders` stays here.
import { same } from "./apart.js"

const WHERE = Symbol.for("aisquare.rlx.where")
const AS_IT_IS = new Set(["rpc", "session.get"]) // the second tells where a session works
const OF_ITS_OWN = {
  "session.create": ({ location }) => ({ location }), // its name is a new one
  "worktree.create": () => ({ directory: "" }), // in a folder that is made for it
}

// A request that fails: one that would be answered bit by bit is read as such.
const failed = (error) => {
  const answer = Promise.reject(error)
  answer.catch(() => {})
  return bitByBit(answer)
}

const bitByBit = (answer) =>
  Object.assign(answer, {
    async *[Symbol.asyncIterator]() {
      yield* await answer
    },
  })

// `knows(id)` is what the window has read of a session. The answer says where one works, once that
// is known.
export const askOnlyFor = (client, folders, knows) => {
  if (client[WHERE]) return client[WHERE] // opencode loads this again when a settings file changes
  const { get } = client.session
  const learnt = new Map()
  const where = (id) => knows(id)?.location?.directory ?? learnt.get(id)
  const check = (at) => {
    if (at !== undefined && !folders.some((one) => same(one, at)))
      throw new Error(`This window works in ${folders[0]}. For another folder, open one there.`)
  }
  const learn = async (sessionID) => {
    if (where(sessionID) === undefined) learnt.set(sessionID, (await get({ sessionID })).location.directory)
  }
  // `send`, unless one of `about`, what it is told, is for another folder.
  const held = (send, ...about) => {
    const ids = about.map((one) => one?.sessionID).filter((id) => id !== undefined)
    const last = () => {
      for (const one of about) {
        check(one?.location?.directory)
        check(one?.directory)
      }
      for (const id of ids) check(where(id))
      return send()
    }
    if (ids.some((id) => where(id) === undefined)) {
      const answer = Promise.all(ids.map(learn)).then(last)
      answer.catch(() => {})
      return bitByBit(answer)
    }
    try {
      return last()
    } catch (error) {
      return failed(error)
    }
  }
  const hold = (group, path) => {
    for (const [name, ask] of Object.entries(group)) {
      const full = path + name
      if (ask && typeof ask === "object") hold(ask, `${full}.`)
      if (typeof ask !== "function" || AS_IT_IS.has(full)) continue
      group[name] = (input, ...more) => held(() => ask(input, ...more), OF_ITS_OWN[full]?.(input) ?? input)
    }
  }
  hold(client, "")
  // One of these is a set of requests, each with its folder beside what it says.
  const { rpc } = client
  hold(rpc, "rpc.")
  const requests = (definition) => {
    const all = rpc(definition)
    for (const [name, ask] of Object.entries(all))
      if (typeof ask === "function") all[name] = (input, more) => held(() => ask(input, more), input, more)
    return all
  }
  client.rpc = Object.assign(requests, rpc)
  client[WHERE] = where
  return where
}
