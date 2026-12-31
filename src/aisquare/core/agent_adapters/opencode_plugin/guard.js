// What rlx refuses whichever agent works for this launch, or asks a person about first.
//
// Of opencode's own tools an agent has those rlx knows (`tools`): one that drives opencode itself,
// or that a later opencode brings, does not run. An MCP server's tools, and those of a plugin a
// trusted project brings, are no tools of opencode's own.
//
// opencode reads a command for its rules one part at a time, and has no reviewer; rlx's own
// check (`check`, one short process a command) reads it whole. Where the launch asks (`asks`), a
// command it finds something in is put to the person whatever they allowed before; where nobody
// is asked it does not run, and the agent is told why. `within`, for a launch whose agents
// change files in the project alone: the folders besides it that are theirs, null for no limit.
// `shut`: the folders and files no file tool goes into, by how their paths begin; a `*` in one is
// any part of one name. opencode compares a path as it is written and then follows its links, so
// both are held to where a file really is.
import { spawn } from "node:child_process"
import { readdirSync, readlinkSync, realpathSync } from "node:fs"
import path from "node:path"

const LIMIT_MS = 30_000
// The words of a command that may matter where the check gave no answer: it is refused then.
const MATTERS = /\b(?:git|gh|opencode2?|accounts|curl|wget|https?|xh)\b/i
const MOST_LINKS = 40
// The namespaces of opencode's own tools (2.7.0), whoever else would use one.
const OWN = ["opencode", "automation", "machine", "browser"]

// Where writing `file` really writes, its links followed whether or not their end is there yet:
// it is made by the write. Throws where nobody can say.
const landing = (file, links = MOST_LINKS) => {
  try {
    return realpathSync.native(file)
  } catch (error) {
    if (error.code !== "ENOENT" || !links) throw error
  }
  const folder = path.dirname(file)
  if (folder === file) return file
  const at = path.join(landing(folder, links), path.basename(file))
  let to
  try {
    to = readlinkSync(at)
  } catch {
    return at
  }
  // Not normalized: a `..` after a link goes up from where that leads.
  return landing(path.isAbsolute(to) ? to : path.dirname(at) + path.sep + to, links - 1)
}
// What a tool changes by the name `file`: the file it leads to, and the name's own entry, which a
// removal takes away.
const places = (file) => [
  landing(file),
  path.join(landing(path.dirname(file)), path.basename(file)),
]
const under = (file, folders) =>
  folders.some((folder) => file === folder || file.startsWith(folder + path.sep))
const real = (folder) => {
  try {
    return landing(folder)
  } catch {
    return folder
  }
}
const begins = (name) => {
  const parts = name.split("*").map((part) => part.replace(/[\\^$.+?()[\]{}|]/g, "\\$&"))
  return new RegExp(`^${parts.join("[^\\\\/]*")}`, "s")
}
// What there is of a path with a `*` in it, each by its own name, as one of them may be a link.
const there = (name) => {
  const [root, ...parts] = name.split(path.sep)
  let found = [root]
  for (const part of parts) {
    const fits = begins(part)
    found = found.flatMap((folder) => {
      if (!part.includes("*")) return [folder + path.sep + part]
      try {
        return readdirSync(folder + path.sep)
          .filter((each) => fits.test(each))
          .map((each) => folder + path.sep + each)
      } catch {
        return []
      }
    })
  }
  return found
}
const closed = (shut) =>
  shut.flatMap((each) => (each.includes("*") ? [each, ...there(each)] : [each])).map((each) => begins(real(each)))

// `builtin()`: the names of the tools opencode has by itself, null where that is not known.
export const openGuard = ({ tools, check, asks, within, shut = [] }, cwd, builtin = () => null) => {
  const known = new Set(tools)
  const open = (name, info) => {
    if (known.has(name)) return true
    const space = info?.options?.namespace
    if (space) return !OWN.includes(space.split(".")[0]) && !builtin()?.has(name)
    return Boolean(builtin()) && !builtin().has(name)
  }
  const read = (command) =>
    new Promise((resolve, reject) => {
      let out = ""
      const child = spawn(check[0], check.slice(1), { cwd, stdio: ["pipe", "pipe", "ignore"] })
      const timer = setTimeout(() => child.kill("SIGKILL"), LIMIT_MS)
      child.on("error", (error) => {
        clearTimeout(timer)
        reject(error)
      })
      child.on("close", () => {
        clearTimeout(timer)
        try {
          resolve(JSON.parse(out))
        } catch (error) {
          reject(error)
        }
      })
      child.stdin.on("error", () => {})
      child.stdout.on("data", (data) => (out += data))
      child.stdin.end(JSON.stringify({ command }))
    })

  const unread = {
    found: "a command rlx could not check",
    refusal:
      "Not run. rlx checks an agent's commands before they run, and could not check this one. " +
      "Say so to the person.",
  }
  // What was found in the commands of each message of the model's, "" for nothing. By message, as
  // opencode asks for a script's calls (`execute`) under the script's own name.
  const seen = new Map()
  const of = ({ sessionID, messageID }) => `${sessionID} ${messageID}`

  return {
    async before(call) {
      if (!open(call.tool, call.info))
        throw new Error(
          `Not run. rlx keeps ${call.tool} from its agents: it is opencode's own, and drives ` +
            "opencode itself or is one rlx does not know. Do the work another way, or say so to " +
            "the person.",
        )
      const command = call.tool === "shell" ? call.input?.command : undefined
      if (typeof command !== "string") return
      const { found, refusal } = await read(command).catch(() => (MATTERS.test(command) ? unread : {}))
      if (found && !asks) throw new Error(refusal)
      seen.set(of(call), found || seen.get(of(call)) || "")
    },
    evaluate(event) {
      if (event.effect === "deny") return
      if (event.action === "shell" && event.source) {
        const found = seen.get(of({ ...event.source, sessionID: event.sessionID }))
        if (found === undefined) {
          event.effect = "deny" // a command that never came by the check
          event.message = unread.refusal
        } else if (found) {
          event.effect = "ask"
          event.message = `rlx asks before ${found}`
        }
      }
      if (event.action !== "edit" && event.action !== "read") return
      const kept = closed(shut)
      const theirs = event.action === "edit" && within ? [cwd, ...within].map(real) : null
      for (const file of event.resources.map((each) => path.resolve(cwd, each))) {
        let found = []
        try {
          found = places(file)
        } catch {
          if (!theirs) continue // opencode cannot follow it either
        }
        const ours = found.some((each) => kept.some((name) => name.test(each)))
        const out = theirs && (found.length ? found.find((each) => !under(each, theirs)) : file)
        if (!ours && !out) continue
        event.effect = "deny"
        event.message = ours
          ? `Not done. ${file} is rlx's own, and no agent's file tools go there.`
          : `Not changed. rlx keeps this agent's file tools in the project (${cwd}) and the ` +
            `temporary folders, and ${out} is in neither. Say what should change there and leave ` +
            "it to the person."
        return
      }
    },
  }
}
