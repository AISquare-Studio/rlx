# One model for every agent

Run every agent on one model and one effort, in every project, with one tick on the Accounts page
(*⚙ Settings ▸ Accounts*). It is off until you tick it.

With accounts of one coding agent there is one row. With several, Claude Code, Codex and Kimi Code
each have their own tick, model and effort, and one says nothing about the others.

## What you can pick

- **Claude Code**: the latest Opus, Sonnet, Fable or Haiku, or an exact version. *Opus (latest)* is
  whatever your Claude Code calls `opus`, so it moves on when Claude Code does. When one agent
  starts on a newer Opus, the others follow after their next turn.
- **Codex**: *Recommended by Codex*, the first model in the account's own list, or any model that
  list shows. Before Codex has run on an account there is no list to read yet.
- **Kimi Code**: the models its sign-in wrote to its settings. It takes no effort from rlx.
- ***Another model…*** in any of them: type a model's name.

An effort of *model's default effort* passes none, so the model decides.

A name with `[1m]`, like `opus[1m]`, is Claude Code's larger context window. No agent reports it, so
one that was started without it is switched.

## When a running agent switches

New agents start on your choice at once. An agent already running is restarted on it, with its
conversation, when all of this holds:

- 10 seconds have passed since your last change. Until then `Ctrl+Z` on the page takes a wrong click
  back, and nothing has switched.
- Its turn has ended, and it waits at an empty prompt: none of your unsent text is there.
- It asked you nothing, no message is queued for it, and no work of its own is still running.
- It is not in plan mode, and you have not changed its permission mode since it started: a restart
  would not bring either back.
- Its project is not paused, and its manager is not wrapping up.

An agent that waits for you is asked again when its next turn ends. If you only clear your draft or
leave plan mode, it can take up to half an hour until it switches.

Agents switch one at a time. rlx never types `/model` into a window. The line under the tick says how
many agents run your choice, how many are still to switch, and which will not and why.

If rlx is killed in the middle of a switch, it starts that agent again the next time it runs. If the
agent does not start, *NEEDS YOU* says so. *Quit rlx and stop agents* waits for the one that is
switching.

## What wins

1. **A model you name for one agent**: in the Spawn dialog, with `rlx fleet spawn --model` or `rlx
   fleet restart --model`, or with `/model` in its window. The agent keeps it until you change the
   choice for all.
2. **The one model for every agent.** An agent that names another model for a teammate is passed over
   and told so, unless you asked it to.
3. **A role's own model** from your settings. rlx keeps it, and does not use it while the tick is on.
4. **Your last pick**, then the coding agent's own default.

A Claude Code account on Kimi or Amazon Ergo keeps that account's own model.

## When an account cannot run the model

The first agent of each account is switched alone. If it turns out to run another model, because the
plan lacks the one you picked, say, rlx puts it back on exactly what it was started with, names the
account, and leaves its other agents as they are. After each update of the coding agent, one agent of
that account is tried again, and put back again if the account still lacks the model.

An agent that stops with an error as it starts on the model is named too. The other agents of its
account stay as they are until it runs, or until you change the choice.

A switch that fails is tried once for each choice, and once more after the coding agent is updated.
The line names the agent and says why.

One choice restarts an agent at most once each way. A newer model, or an update of the coding agent,
gives it one more try, at most one a day.

## Who can change it

Only you. An agent that tries, with `rlx config set` or from an rlx opened in its own window, is
refused, and an agent's `rlx config reset` leaves your choice as it is.

## Turning it off

Untick it. No running agent changes: the next ones start on their role's own model again. The model
and effort stay picked for the next time.

An rlx from before this setting ignores it and keeps it in your `config.toml`, under
`[agents.one_model.<agent>]`.
