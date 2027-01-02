// Whether the window's own server still runs, for the window.
//
// A window whose server is gone stays open and starts no other (2.7.0): it says "Connection lost"
// for good, its agent reads as at rest, and nothing told to it arrives. So the server's half of the
// plugin leaves its process id in the launch's folder, and the window's half ends the window once
// that process is gone. That is an end rlx sees, as any other.
//
// An opencode that started its server again would have the new one's id here with its first load:
// the window goes on if that comes within the looks below. They are also more than a window takes
// that ends by itself, which ends its server first.
//
// Every id stays there, and the window ends once all of them are gone: what opencode starts has its
// settings, so an opencode that a tool runs loads this too, and is no server of the window's.
import { appendFileSync, readFileSync } from "node:fs"
import path from "node:path"

const LOOK_MS = 1_000
const LOOKS = 5

// One for each launch: an earlier one may be ending still.
const place = ({ door, key }) => path.join(door, `${key}.server`)

export const serves = (launch) => appendFileSync(place(launch), `${process.pid}\n`, { mode: 0o600 })

const gone = (pid) => {
  try {
    process.kill(pid, 0)
    return false
  } catch (error) {
    return error.code === "ESRCH"
  }
}

export const whileServed = (launch, end) => {
  let looks = 0 // in a row that found them gone
  const timer = setInterval(() => {
    let pids
    try {
      pids = readFileSync(place(launch), "utf8").trim().split("\n").map(Number)
    } catch {
      return // not said yet
    }
    looks = pids.every(gone) ? looks + 1 : 0
    if (looks === LOOKS) end()
  }, LOOK_MS)
  return () => clearInterval(timer)
}
