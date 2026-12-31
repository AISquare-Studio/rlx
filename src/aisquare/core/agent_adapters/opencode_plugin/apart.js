// A window works in one folder: the one it was opened for, whose settings a person was asked about.
// It asks for no other (`ask.js`), and `tui.js` leads it back from a session of one. Where opencode's
// server comes to one all the same, this holds messages, models, commands and tools.
import { realpathSync } from "node:fs"

const whole = (folder) => {
  try {
    return realpathSync(folder)
  } catch {
    return folder
  }
}

export const same = (one, other) => one === other || whole(one) === whole(other)

// `take`: what is done with a message instead.
export const apart = async (ctx, why, take) => {
  const no = () => {
    throw new Error(why)
  }
  const holds = [
    () => ctx.session.hook("prompt", take ?? no),
    () => ctx.session.hook("experimental.model.resolve", no), // before a model's own code is loaded
    () => ctx.shell.hook("create.before", no),
    () => ctx.tool.hook("execute.before", no),
  ]
  await Promise.allSettled(holds.map(async (hold) => hold()))
}
