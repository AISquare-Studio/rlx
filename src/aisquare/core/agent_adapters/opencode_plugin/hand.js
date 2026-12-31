// In the folder of a window a person opened by hand (`rlx accounts run`), which is one of rlx's:
// nothing works there. `tui.js` has the window's first screen in the person's folder, and a session
// begun before that is taken there with its first message.
//
// What they said on the window's line is sent from here: the window would send it too early.
import { apart } from "./apart.js"

const SAID = Symbol.for("aisquare.rlx.said")

export const byHand = async (ctx) => {
  const { session, folder, first } = ctx.options
  const take = ({ sessionID }) => ctx.session.move({ sessionID, directory: folder })
  await apart(ctx, `This window is not in ${folder} yet: send that again.`, take)
  // opencode loads this again when a settings file changes.
  if (!first || globalThis[SAID]) return
  globalThis[SAID] = true
  const there = await ctx.session.get({ sessionID: session }).catch(() => undefined)
  if (!there) await ctx.session.create({ id: session, location: { directory: folder } })
  ctx.session.prompt({ sessionID: session, text: first }).catch(() => {})
}
