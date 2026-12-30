// One answer without a window (`opencode run`): its session is removed when opencode ends, as the
// answer is all that was wanted. Nothing here may throw: a hook that does ends the run.
export const once = async (ctx) => {
  const mine = new Set()
  await ctx.session.hook("prompt", (event) => void mine.add(event.sessionID))
  return async () => {
    for (const sessionID of mine) await ctx.session.remove({ sessionID }).catch(() => {})
  }
}
