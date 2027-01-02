// The settings above a project that come while its agent works. opencode follows them at once, and
// a person's yes was for those there were: they are told, and the next start asks them.
//
// `above`: the folders, each with the names of the settings opencode reads in it, and `had`, the
// settings that were there as the launch began (`opencode_trust.above`).
import { existsSync, readdirSync } from "node:fs"
import path from "node:path"

const LOOK_MS = 5_000
const FOLDER = ".opencode"
const PROGRAM = "bin" // what opencode's installer makes there: no setting

const holds = (folder, name) => {
  const at = path.join(folder, name)
  if (name !== FOLDER) return existsSync(at)
  try {
    return readdirSync(at).some((each) => each !== PROGRAM)
  } catch {
    return false
  }
}

// Calls `told` with the settings that came, each time they are others than before. Ended by
// what it returns.
export const watchAbove = ({ folders, had }, told) => {
  let last = ""
  const look = () => {
    const came = folders
      .flatMap(([folder, names]) => names.filter((name) => holds(folder, name)).map((n) => path.join(folder, n)))
      .filter((at) => !had.includes(at))
    if (came.join("\n") === last) return
    last = came.join("\n")
    told(came)
  }
  const timer = setInterval(look, LOOK_MS)
  return () => clearInterval(timer)
}
