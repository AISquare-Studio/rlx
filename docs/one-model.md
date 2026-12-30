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

## When a running agent switches

New agents start on your choice at once. An agent already running is restarted on it, with its
conversation, when all of this holds:

- 10 seconds have passed since your last change. Until then `Ctrl+Z` on the page takes a wrong click
  back, and nothing has switched.
- Its turn has ended, and it waits at an empty prompt: none of your unsent text is there.
- It asked you nothing, no message is queued for it, and no work of its own is still running.
- Its project is not paused.

Agents switch one at a time. rlx never types `/model` into a window. The line under the tick says how
many agents run your choice, how many are still to switch, and which will not and why.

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
plan lacks the one you picked, say, rlx puts it back on what it ran, names the account, and leaves its
other agents as they are.

A switch that fails is tried once for each choice, and once more after the coding agent is updated.
The line names the agent and says why.

## Turning it off

Untick it. No running agent changes: the next ones start on their role's own model again. The model
and effort stay picked for the next time.

An rlx from before this setting ignores it and keeps it in your `config.toml`, under
`[agents.one_model.<agent>]`.
