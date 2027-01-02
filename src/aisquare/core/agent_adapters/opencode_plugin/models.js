// The models the launch's account may use, in one file of its folder: opencode says them only
// while it runs, and rlx asks between launches, of an account that runs nothing.
//
// The file is `{ v, version, signed, project, models }`: opencode's version, the sign-ins the
// account had at the launch, and whether the project's own settings had a say, which can add a
// model or take one away for that project alone. A model has its `id` (`provider/model`), its
// `name`, its `efforts` (opencode's variants) and the `effort` it starts at, where it has one.
//
// It is written once opencode has read its providers, and again when they change. A list the
// project had a say in never takes the place of one it had none in, by the same sign-ins.
import { readFileSync, renameSync, unlinkSync, writeFileSync } from "node:fs"

const VERSION = 1
const SETTLE_MS = 300 // several providers come in one after another
const MOST = 2000 // models; a list longer than this is not one a person picks from

const read = (file) => {
  try {
    return JSON.parse(readFileSync(file, "utf8"))
  } catch {}
}

const entry = (model) => {
  const start = model.experimental?.defaultVariant
  return {
    id: `${model.providerID}/${model.id}`,
    name: String(model.name ?? model.id).slice(0, 200),
    efforts: (model.variants ?? []).map((one) => one.id),
    ...(start ? { effort: start } : {}),
  }
}

export const keepModels = async ({ file, signed, project, ctx, signal }) => {
  if (!file) return
  let written
  const write = async () => {
    const found = await ctx.model.list()
    const models = (found.data ?? found).slice(0, MOST).map(entry)
    if (!models.length) return // nothing read yet, or nobody signed in: no list to go by
    const list = { v: VERSION, version: ctx.app?.version, signed, project, models }
    const text = JSON.stringify(list)
    if (text === written) return
    if (project) {
      const now = read(file)
      if (now?.project === false && JSON.stringify(now.signed) === JSON.stringify(signed)) return
    }
    const part = `${file}.${process.pid}.part`
    try {
      writeFileSync(part, text, { mode: 0o600 })
      renameSync(part, file)
      written = text
    } catch {
      try {
        unlinkSync(part)
      } catch {}
    }
  }
  let timer
  const soon = () => {
    clearTimeout(timer)
    timer = setTimeout(() => write().catch(() => {}), SETTLE_MS)
  }
  signal.addEventListener("abort", () => clearTimeout(timer))
  soon()
  for await (const _ of ctx.event.subscribe({ types: ["model.updated"], signal })) soon()
}
