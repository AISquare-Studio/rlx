# One model for every agent

Run every agent on one model and one effort, in every project, with one tick on the Accounts page
(*⚙ Settings ▸ Accounts*). It is off until you tick it.

With accounts of one coding agent there is one row. With several, Claude Code, Codex and Kimi Code
each have their own tick, model and effort, and one says nothing about the others.
[opencode](opencode.md) has no row, as each of its accounts has models of its own: its agents go on
with the model you gave them, and the page says so while a tick is on.

## What you can pick

- **Claude Code**: the latest Opus, Sonnet, Fable or Haiku, or an exact version. *Opus (latest)* is
  whatever your Claude Code calls `opus`, so it moves on when Claude Code does. When a newer Opus
  comes out, your running agents move to it at the end of a turn, once.
- **Codex**: *Recommended by Codex*, the first model in the account's own list, or any model that
  list shows. Running agents follow it to a newer version once, and never back to an older one.
  Before Codex has run on an account there is no list to read yet.
- **Kimi Code**: the models its sign-in wrote to its settings. It takes no effort from rlx.
- ***Another model…*** in any of them: type a model's name.

An effort of *model's default effort* passes none, so the model decides.

rlx sees that a newer model is out when an agent on the account first answers by it: a new one, or
one you restarted. The others there then follow, each at most once for that model, and at most once
a day for newer models. An update of Claude Code by itself restarts nobody.

A name with `[1m]`, like `opus[1m]`, is Claude Code's larger context window. No agent reports it, so
one that was started without it is switched.

## When a running agent switches

New agents start on your choice at once. An agent already running, a manager, Bossman or the
captain too, is restarted on it, with its conversation, when all of this holds:

- 10 seconds have passed since your last change. Until then `Ctrl+Z` on the page takes a wrong click
  back, and nothing has switched. An agent you restart yourself follows the page at once.
- Its turn has ended, and it waits at an empty prompt: none of your unsent text is there.
- It asked you nothing, no message is queued for it, and no work of its own is still running.
- It is not in plan mode, and you have not changed its permission mode since it started: a restart
  would not bring either back.
- Its project is not paused, and its manager is not wrapping up.

Nothing changes but the model and the effort. The agent comes back with the permission it was
started with, so one that may only read still may only read. Claude Code's *auto* mode is not there
on every model: an agent started with it on Sonnet 4.5 runs in *manual*, and in *auto* once it is on
Opus. The other way round, one moved to a model without it asks you before it acts.

An agent held up by one of these is named under the tick with the reason: *coder-1 waits: its
permission mode was changed in its window.* The page calls it by the name on its row, also with
[names you picked](names.md). It is asked again when its next turn ends. If you only
clear your draft or leave plan mode, it can take up to half an hour until it switches. rlx knows a
question by its question mark: an agent that ends with "Tell me which of the two you want." may be
switched, and still has the conversation.

Agents switch one at a time. rlx never types `/model` into a window. The line under the tick says
how many agents run your choice, how many are still to switch, and which will not and why.

If rlx is killed in the middle of a switch, it starts that agent again the next time it runs, within
a day. After that, or if the agent does not start, *NEEDS YOU* says that it is stopped, with
*Restart*. Quitting rlx, and stopping, pausing or restarting every agent, waits for the one that is
switching. So does stopping or pausing just that one: it is stopped as soon as its prompt is there
again, and stays so. An agent whose project is paused in that moment is paused with the others, and
so is one that rlx had stopped when it was killed. Until it is back, its name stays its own: a new
agent gets another one, and a second manager, Bossman or captain is refused.

## What wins

1. **A model you name for one agent**: in the Spawn dialog, with `rlx fleet spawn --model` or `rlx
   fleet restart --model`, or with Claude Code's `/model` in its window. The agent keeps it until
   you change the choice for all.
2. **The one model for every agent.** An agent that names another model for a teammate is passed over
   and told so, unless you asked it to.
3. **A role's own model** from your settings. rlx keeps it, and does not use it while the tick is on.
4. **Your last pick**, then the coding agent's own default.

A Claude Code account on Kimi or Amazon Ergo keeps that account's own model.

## When an account cannot run the model

The first agent of each account is switched alone. If it turns out to run another model, because the
plan lacks the one you picked, say, rlx puts it back on exactly what it was started with, names the
account, and leaves its other agents as they are. An agent you restarted onto your choice goes back
the same way.

What an agent runs is read from its own replies, so rlx knows with its first words. Until then it
keeps in mind what the agent goes back to, whatever you press or pick meanwhile.

If an agent cannot be put back, because its worktree is gone, say, the line names it and says which
model it stays on and why. rlx does not try that again by itself. Restart the agent, and it starts
on what it had. If one was stopped for that and did not start, the others of its account wait up to
an hour, or until it runs, so that none follows it.

An agent that stops with an error as it starts on the model is named too. The other agents of its
account stay as they are until it runs, or until a new agent on that account runs the model.

A switch that fails is not tried again by itself. The line names the agent and says why.

Has something changed, a plan or a limit, say? Press **Try again** under the line. It is for that
one account, and gives its agents one more move, and one back. rlx also tries the account again when
it sees an agent there run the model, and when a newer model is out.

One choice restarts an agent at most once each way, and so does each newer model.

## Who can change it

Only you. An agent that tries, with `rlx config set` or from an rlx opened in its own window, is
refused, and an agent's `rlx config reset` leaves your choice as it is.

## Turning it off

Untick it. No running agent changes. One that you restart later goes on with the model it runs, or,
if it has not answered by that yet, with what it had before. New agents start on their role's own
model again. The model and effort stay picked for the next time.

One exception: an agent that rlx had just switched, and whose account turns out not to run the
model, still goes back to what it was started with. It does so too when you pick another model
meanwhile and the account cannot run that one either.

An rlx from before this setting ignores it and keeps it in your `config.toml`, under
`[agents.one_model.<agent>]`.
