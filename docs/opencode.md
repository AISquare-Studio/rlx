# opencode agents (experimental)

rlx can run [opencode](https://opencode.ai) agents beside Claude Code and Codex: on the board,
in worktrees, with their own accounts. The agent is experimental: it works, it is new, and it may
change. It is off until you turn it on.

## 1. Turn it on, and install opencode

```sh
rlx config set experimental.opencode true   # or in the app: Settings ▸ App settings ▸ Experimental
rlx doctor                                  # its opencode rows say what is installed
```

Install opencode as [opencode.ai](https://opencode.ai) says: its own installer, Homebrew, or npm
(`npm install -g @opencode/cli`). rlx drives opencode 2.7.0 or newer. The npm package
`opencode-ai` is opencode 1, which rlx does not drive.

There is nothing to connect. Each agent rlx starts brings rlx's part of opencode with it, and
nothing is written into your own opencode's settings.

## 2. Add an account

**rlx starts no agent on your own opencode.** Its agents run on accounts you add in rlx, each a
folder of its own with one sign-in, its own settings and its own sessions. Your sign-ins,
settings and sessions stay as they are, and the Accounts page shows your own opencode only to say
so.

On the Accounts page, press *Add account*, pick opencode, and choose how it signs in. Where
opencode is not installed yet, the list says so, and where to get it. Or in a shell:

```sh
rlx accounts add --agent opencode                        # an OpenCode account, OpenCode Go included
rlx accounts add --agent opencode --provider anthropic   # a key of a provider
```

- **An OpenCode account** signs in with a link and a code, on any device.
- **A provider's key** (`anthropic`, `openai`, `opencode-go` and the other names opencode knows) is
  typed into opencode's own prompt. opencode keeps it, in the account's folder; rlx never sees it.
- **ChatGPT and Claude subscriptions** are not offered. To run agents on those, use Codex and
  Claude Code.

An account uses its own sign-in and no other: a provider's key in your shell's environment is not
used by an agent on it.

**An account is picked only when you name it, until you turn it on.** The Accounts page offers
*Enable* once the sign-in is through; in a terminal:

```sh
rlx accounts list
rlx accounts enable <slot>     # rlx may now pick it for new agents, and move agents to it
```

An OpenCode Go account shows how much of its limits is used. A key has no limit rlx can read, so
its row shows what the account's sessions cost today and this month, as opencode counted it.

## 3. Start an agent

```sh
rlx fleet spawn coder --agent opencode --account <slot> --task <n>
rlx team bind coder --agent opencode          # every later coder; --clear undoes it
```

In the app, pick *opencode (experimental)* in the Spawn dialog. A model is written as opencode
writes it, `provider/model`, and its effort is one of the levels that model has. Name the agent
with it: without `--agent opencode`, a model that Codex or Claude Code knows as its own, like
`openai/gpt-5.4`, starts there. A name that only opencode knows starts opencode, unless you set a
default agent (`rlx agents use`, or App settings): then it starts where it would with opencode off.

**Moved to another account, an agent goes on there as a copy.** `rlx fleet switch` gives the new
account a copy of the session: everything said so far, the task it had, and none of the cost
counted twice. The first session stays where it was. rlx makes the copy before it stops the agent:
if that fails, the agent stays on its account and rlx says why. A message the agent took while it
worked and had not come to yet is told to the one that goes on. What you tell it during the move
waits as a note on the board, and the one that goes on reads it. *Continue from* in the Spawn dialog
makes a copy the same way, and the agent it is of works on undisturbed. A subagent still running is
not copied; it stays with the first session.

**An agent's window stays on its own session.** Your account's other sessions belong to other
agents, so `/new` and `/sessions` in the window lead back to it. For a fresh start, start another
agent. rlx does not stop, pause, restart or switch an agent while there is unsent text in its input
box, or while a question or a list covers the box: answer or close it first. It holds too when it
cannot see the box. `rlx fleet stop --force` stops the agent all the same.

**An agent that ends as it starts is reported as that.** rlx says why, and the agent's row keeps the
reason. Put it right, then `rlx fleet restart <label>`.

**An agent whose opencode loses its own server reads as crashed.** opencode's window would stay open
without one, and nothing would reach the agent. rlx closes the window after a few seconds and says
so in it. *Restart* goes on with the same session; a line you had not sent is gone.

**Your own `OPENCODE_…` variables are for the commands an agent runs.** The agent's own opencode
starts without them, since they could point it at another account or other settings.

**A program of yours that starts opencode for rlx must leave open the files it was given.** `sudo`
closes them. rlx then cannot tell that the agent still runs, and a later start of another rlx
version on the account may take the plugin away from it.

**An agent works in opencode, and does not drive it.** opencode's own tools that open, message,
rename or stop other sessions, make worktrees or set up automations are closed to rlx's agents, and
so is any tool a newer opencode adds that this rlx does not know. For work in parallel an agent uses
opencode's subagents, or rlx.

**The window follows rlx's light and dark theme.** That takes tmux 3.6 or newer. With an older one
opencode keeps the colours it started with, on its own ground, and stays readable.

**A limit ends when the provider says it does**, where the provider names a time.

**opencode has no sandbox: its commands run with your rights.** An agent starts without asking you
for permission. rlx refuses it file edits outside the project, force pushes, merges and deletes of
remote branches and repositories, and commands that start another agent without these limits:
opencode's own, and `rlx accounts run`. A reviewer and Bossman may not edit. That is a check, not a wall: rlx
reads the commands an agent runs, not the scripts they run, and a command can still change files
outside the project. Keep branch protection on the branches that matter.

**A project's own opencode settings count only once you trust the project.** They can name plugins,
MCP servers, a formatter, a shell and other commands, which opencode by itself runs without asking,
and where a provider's requests go. Until your yes, rlx starts opencode without any of them, its
agents, commands and skills too, and says so. In a Mercurial repository it asks Mercurial to leave
the repository's own settings out as well. The project's `AGENTS.md`, or `CLAUDE.md`, counts all the
same.

The app asks you before the first opencode agent starts in such a project, whichever button starts
it: it lists what the project brings, each command as it is written, each address a provider's
requests go to and what is loaded from an address, and you say *Start without it* or *Trust this
project*. A settings file rlx cannot read is named as such. rlx asks once a project and keeps your
answer for every account and for the project's worktrees. A yes also covers what the project brings
later, with a pull for example; a new plugin counts from the next start on. Outside git it is for
that one folder, and not for the folders in it.
You can also say yes in a terminal of your own, where the command lists the same and asks:

```sh
rlx accounts trust <folder>
```

In a script, or in a window of rlx's, it gives opencode nothing.

opencode also reads settings in the folders above a project. Your yes covers those that are there
when you give it, and rlx names them. If another one turns up later, rlx leaves all of them out at
the next start and asks you once more. An agent at work follows the new one until then: rlx names it
under *Needs you* and hands that agent no more messages until you restart it or remove the file.

A plugin a project brings for opencode's own window does not run at all, in a trusted project
either, and rlx does not list it: rlx starts every opencode window in an empty folder of its own,
and the session works in your project from there. The same goes for a window you open yourself.

If a trusted project's own plugin changes while an agent works, opencode loads rlx's plugin again as
well.

**Each yes is shown to you once.** Whenever opencode may run a project's code, wherever the yes came
from, rlx says so in the app, with *Take back* beside it. An agent does not give a yes by running the
command, and one that another agent starts asks nobody: without your answer it goes without the
project's code. This is not a wall. An agent works with your rights on this computer, so rlx cannot
promise to stop one that sets out to get past it. If rlx shows you a yes you did not give, take it
back, and look at what your agents did.

To take an answer back later, open *Settings ▸ App settings ▸ Experimental* and press *Your
answers…*. opencode's next agent in that project starts without its code, and rlx asks you again
when you start one. An agent at work may keep what it started with until it restarts.

## 4. Open opencode yourself on an account

```sh
rlx accounts run <slot>                     # opencode's window, in this folder
rlx accounts run <slot> <folder>            # in another one
rlx accounts run <slot> --continue          # the last session of this folder
rlx accounts run <slot> run "what is left"  # one answer, no window
```

What you type after the slot is opencode's own, with these differences:

- **A window works in one folder**, whose settings you were asked about. `/new` begins a session
  there. If you pick a session of another folder in opencode's list, the window comes back and says
  so: open one there instead. `--session <id>` opens the window in the folder that session works in.
- **Not to be had:** `mini` and `--server`, which work in the folder or on the server they are given
  and not in rlx's; two folders at once; and an option of the window this rlx does not know. rlx
  starts nothing then, and says why.
- **`serve`, `acp` and the others that work for any folder** go without the settings of all
  projects, trusted ones too.
- **opencode's automations are off** on an rlx account. opencode runs one in whichever window of the
  account is open, not in the project it was made for.

## 5. When something is wrong

| What you see | What to do |
| --- | --- |
| opencode "is too old" | rlx starts nothing on it. Upgrade it with the command Doctor names, which fits how it was installed. opencode 1 has the same command name, so a package manager's version 1 has to go first: `npm uninstall -g opencode-ai && npm install -g @opencode/cli`. Homebrew's own `opencode` can stay behind: `brew uninstall opencode && brew install anomalyco/tap/opencode-v2` |
| Doctor: a policy "keeps rlx's plugin out" | An administrator's settings on this machine deny opencode plugins. Ask them to allow rlx's, with the whole path of your rlx folder: `…/.rlx/accounts/opencode/*/rlx-plugin/*`. Until then rlx starts no opencode agent |
| An agent's row says opencode "took rlx's plugin out" | The agent works on, but rlx no longer checks its commands or reaches it. Restart it |
| "there is no opencode account yet" | Add one (step 2) |
| "out of automatic selection until opted in", or "is not enabled yet" | Name the account, or enable it |
| The account reads *not signed in* | Press *Log in* on its row, or run the command `rlx accounts list` shows |

## 6. Going back, and removing it

The same box in Settings, or `rlx config set experimental.opencode false`, turns it off: rlx then
offers no opencode agent or account, and agents already running stay on the board. The accounts
stay, for when you turn it on again.

Before you go back to an rlx older than 0.10.8, stop or pause your opencode agents. One that is left
running works on there, but cut off from the board: its state stays as it was, and messages and notes
may not reach it until you are on 0.10.8 again. The older rlx leaves the accounts alone, though they
may lose their place in the order of your accounts. It cannot start a role you bound to opencode:
`rlx team bind coder --clear` first.

`rlx accounts remove <slot>` takes an account out of rlx, once no agent runs on it. Its folder is
kept beside the others under the name it prints, with its sessions and its sign-in: delete the folder
to remove those too, or run `rlx accounts run <slot> auth logout` before you remove the account. `rlx uninstall` says how many
accounts there are and keeps them, and `rlx uninstall --purge` deletes them with the rest of rlx's
folder. None of these touches your own opencode.

## Not there yet

- Sessions you start yourself in opencode are not on the board.
- [One model for every agent](one-model.md) has no row for opencode, whose accounts each have
  models of their own: its agents go on with the model you gave them.
- On Windows, opencode runs inside WSL2, as the fleet does. Outside it, rlx starts no opencode and
  signs in to none, and says so.
