# ![rlx](https://raw.githubusercontent.com/AISquare-Studio/rlx/main/docs/assets/rlx-logo.svg)

[![PyPI](https://img.shields.io/pypi/v/aisquare-cli.svg)](https://pypi.org/project/aisquare-cli/)
[![Python versions](https://img.shields.io/pypi/pyversions/aisquare-cli.svg)](https://pypi.org/project/aisquare-cli/)
[![CI](https://github.com/AISquare-Studio/rlx/actions/workflows/ci.yml/badge.svg?branch=main&event=push)](https://github.com/AISquare-Studio/rlx/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://github.com/AISquare-Studio/rlx/blob/main/LICENSE)

**Tell the manager the goal. Then relax.**

[rlx](https://aisquare.studio/rlx) is a manager for your AI coding agents: Claude Code and Codex.

```sh
curl -fsSL https://aisquare.studio/rlx/install.sh | sh
```

- **One place for your coding agents.** Claude Code and Codex, across all your
  projects. Click an agent and you are in its *real* session, typing
  at it directly; nothing is relayed or re-rendered as a chat.
- **Talk to the manager; it does the rest.** Tell it the goal in plain words.
  It plans the work, starts the coders, testers and reviewers, and keeps going
  until the goal is met. It never writes code or pushes, and merges a PR only
  once a person approved it on GitHub and every CI check on its head is green.
- **Account usage, managed for you.** Sign in several accounts per agent. Each
  new agent starts on an account with room left; one that hits its limit moves
  to another and carries on. Plans with only a weekly limit count too.
- **Memory that carries across sessions.** Your preferences and each project's
  conventions reach every new session, so it starts oriented, not cold.
- **Everything is also a command**, for your scripts and for the agents.
- **Local-first.** Your memory, boards and fleet live in a SQLite store under
  `~/.rlx` on your machine, and rlx needs no cloud service of its own. The
  fleet needs no daemon (the agents run in a tmux server); a small rlx
  service keeps usage reads and Remote going with no rlx window open. A new
  install starts it at login (on macOS, and on Linux or WSL with systemd); you
  can turn that off.

## Install

On macOS, Linux and WSL2, the line above installs only what your machine is
missing: uv, a Python of its own, rlx, tmux, gh, git and Claude Code, and Node for
browser tools if you want them. It registers the git repo you run it from and
wires your agent's hooks so every session gets its memory. On a new install it
ends in rlx, which asks for the first repo to work on. Running it again is a
no-op when everything is current; over an older install it upgrades rlx in place
and keeps your projects, accounts and agents as they are, with nothing to remove
first. For Codex too, end the line with `| sh -s -- --agent both` instead of
`| sh` (`| sh -s -- --agent codex` for Codex alone). To read it first, it is
`install.sh` at the root of this repository.

That installs the latest release. To pin a release, run the `install.sh` attached to it
on [Releases](https://github.com/AISquare-Studio/rlx/releases) (recent releases carry one): `curl -fsSL https://github.com/AISquare-Studio/rlx/releases/download/vX.Y.Z/install.sh | sh`.

On Windows, run `irm https://aisquare.studio/rlx/install.ps1 | iex`
in PowerShell: it runs that installer inside your WSL2 distribution, or prints the
command that installs WSL2 if you have none.

The package is `aisquare-cli`. Its command is `rlx`; `relax` and `asq` start it too.

## Get started

A new install opens rlx on Welcome, which asks for the first git repo to work on:

1. **Pick a repo:** the repository you installed from is offered first, or type
   another folder.
2. **Coding agent:** Claude Code or Codex. Connect it: Welcome links its
   install page if it is missing, and offers the sign-in if it is signed out.
3. **Manager:** picking the repo starts its manager, and its pane opens. Answer the
   agent's one-time question about trusting the folder there. The manager starts
   coders, testers and reviewers itself when there is work, each a real session.
   **Type your goal to the manager in plain words.**

Click an agent to drive its session. **Press `F12`** to hand focus back to the
sidebar, where `w` returns to Welcome and `q` quits. **The agents keep
running**; open `rlx` again and it re-attaches to what it finds. To stop them
spending tokens without losing them, *⚙ Settings ▸ Fleet ▸ Pause all…* exits
each one and keeps its task, worktree and session; *Resume all…* brings each
back where it was.

In a Claude Code or Codex pane, press `Ctrl+J` to add a line. Claude Code also
accepts a backslash followed by `Enter`. `Shift+Enter` works when your terminal
reports it through the kitty keyboard protocol. In Terminal.app, `Shift+Enter`
and `Option+Enter` with *Use Option as Meta key* can submit the prompt.

### Manager wake schedule

By default a fleet's manager is woken by every board write that concerns it. A busy
fleet can wake it for urgent news only, and for routine news at most every N minutes:

```sh
rlx fleet manager-policy manager_wake schedule --project <project>
rlx fleet manager-policy manager_pass_minutes 15 --project <project>
```

Urgent news wakes it at once: a question to it, a note to it from you, an agent's usage
limit, a hand-over that failed, a first prompt not taken, an exit that needs it, and
watch's urgent lines (a dialog, a crash). Routine news (results, task moves, agents'
notes) waits until N minutes after its last prompt; it then reads it all in one turn.
N is 15 unless set; 0 means routine news waits for an urgent wake or your next prompt.
`team standby` holds until you speak again, with tasks in flight or not. Run
`rlx fleet manager-policy --project <project>` to read the policy, and `--clear` with a
key to restore its default.

## Accounts

Each account is a numbered slot, signed in through its agent's own login. *⚙ Settings ▸
Accounts* shows them all with their usage:

```sh
rlx accounts add                    # a Claude Code account
rlx accounts add --agent codex      # a Codex account, signed in with a device code
rlx accounts alias 2 work           # a name for slot 2, to use wherever you name an account
rlx accounts usage                  # each account's five-hour and weekly use
rlx fleet switch coder-1 --to work  # move a running agent, its session resumed there
```

A new agent starts on an account under 85% used, weighed by its plan and what is left of its
week. Unless *Automatic usage management* is on, managers go where the week runs longest, testers
and reviewers where it resets soonest (`rlx config set accounts.prefer reset-soonest` sends most
coders there). Your order (`rlx accounts order 2 1`) settles ties, which agent runs when you name
none (with `prefer`'s default or that switch on), and the account when no usage can be read. At a
limit, an agent resumes on one picked the same way, unless the limit lifts within 15 minutes.
When its agent's accounts are all full, it can start fresh on another agent's, with a brief.

### One model for every agent

Tick *One model for every agent* on the Accounts page, and pick a model and an effort. Every
agent then runs them, in every project, managers and the captain included; each kind of coding
agent you have an account for has its own row. Agents already running switch one at a time, when
their turn has ended and they wait at an empty prompt, and keep their conversation. The first 10
seconds switch nothing: `Ctrl+Z` takes a wrong click back.

- *Opus (latest)* is whatever your Claude Code calls `opus`, so it moves on when Claude Code
  does. Pick an exact version, or *Another model…* to type one, to stay on it.
- For one agent alone, name a model in the Spawn dialog, with `rlx fleet spawn --model` or
  `rlx fleet restart --model`, or with `/model` in its window. It keeps that until you change
  the choice for all.
- Unticked, each role uses its own model again, and no running agent changes.

### Run Claude Code on your Kimi Code subscription

A Kimi account is a Claude Code account whose model is Kimi's (K3.1 Pro). Its agents work
in the fleet like any other, and their requests draw on your Kimi Code membership quota,
not an Anthropic plan:

```sh
rlx accounts add --kimi                          # asks for your Kimi Code Console key
rlx fleet spawn coder --account <slot> --task <n>
rlx accounts enable <slot>                       # let rlx pick it automatically too
```

`rlx accounts usage` shows its 5-hour and monthly windows, and its tokens count as included
in the Kimi plan. An agent never moves between Kimi and Anthropic accounts mid-conversation:
a limit hands it over to another Kimi account you opted in (or, with
`cross_agent_handover` on and those full, starts it fresh on another agent's account).
Remote Control, explainability tracing and auto mode stand aside on a Kimi account (its
agents run in `acceptEdits`).
[Kimi Code](https://github.com/AISquare-Studio/rlx/blob/main/docs/kimi-code.md) has the rest.

### Run Claude Code on Amazon Ergo

An Amazon Ergo account runs Claude Code on Amazon Ergo through Amazon Bedrock, paid per token
on your AWS bill, through a small bridge rlx runs on your own machine (loopback):

```sh
rlx accounts add --ergo --region us-west-2       # asks for an Amazon Bedrock API key
```

`rlx accounts usage` estimates what it spent today and this month. [Amazon Ergo](https://github.com/AISquare-Studio/rlx/blob/main/docs/amazon-ergo.md)
has the rest.

## Over SSH

You can open `rlx` over SSH into the same Mac while the Mac's own is open: both
show the same fleet, and the sidebar says where each one runs. If your fleet
runs Claude Code, start its first agent at the Mac: Claude Code's login is in
the macOS Keychain, which an agent in a tmux server started over SSH cannot
read. Codex's login is a file, so Codex agents can start over SSH, and
`rlx accounts add --agent codex` signs in there with a device code: open the
link it prints on any device and enter the code (`--browser` uses this
machine's browser instead).
[Running more than one rlx](https://github.com/AISquare-Studio/rlx/blob/main/docs/multi-instance.md)
has the rest, including when the two run different releases.

## Memory on its own

Memory works without the fleet. It needs [uv](https://docs.astral.sh/uv/) and
[Claude Code](https://claude.com/claude-code); no installer, no tmux. Run `init`
inside your repo:

```sh
UV_PYTHON_DOWNLOADS=automatic uv tool install --python 3.13 aisquare-cli
cd path/to/your/repo
rlx init --local --agent claude-code
rlx remember --user "prefer pytest over unittest"
```

`init` registers the repo you run it in and wires Claude Code's hooks, so every
new session starts with what you told it to remember. `rlx context list` shows
what is in scope. To install from inside Codex instead, see
[the Codex plugin](https://github.com/AISquare-Studio/rlx/blob/main/plugins/codex/README.md).

## Everything is also a command

Everything rlx shows you is also a plain command, and every one takes `--json`;
`rlx --help` lists them:

```sh
rlx fleet ls                         # this project's agents and their live state
rlx fleet top                        # what each live agent consumes: CPU, memory, tokens
rlx fleet relabel coder-1 login fix  # give an agent a name you chose: login-fix
rlx fleet pause --all                # every project's agents stop, kept for resume
rlx fleet resume --all               # ...and come back where they were
rlx fleet attach                     # the same session in raw tmux, full fidelity
rlx instances                        # every rlx open on this home: at the Mac, over SSH
rlx outcomes                         # what the agents got done this week, and who steered
rlx doctor                           # is everything wired? (and how to fix anything)
```

Agents on different accounts reach each other through rlx; Claude Code's own `/peers`
and `SendMessage` stay within one account:

```sh
rlx --json fleet top                           # every project's live agents: project_id, label
rlx fleet tell -P <project_id> <label> "done"  # a message to one of them
```

Within this project, `rlx fleet ls` and `rlx fleet tell <label> "done"` are enough. A
waiting agent has the message typed at its prompt; a busy one gets it later, when its
turn ends or at its next prompt.

## Requirements

- macOS, Linux, or Windows through WSL2.
- Python 3.11+ if you install by hand (the one-liner brings its own 3.13).
- [Claude Code](https://claude.com/claude-code) or
  [Codex](https://developers.openai.com/codex/cli) (0.164.0 or newer, tested
  on 0.164.0, 0.166.0 and 0.167.0) for the agents, either or both, and
  tmux 3.2+ for the fleet.
- Node 22.12+, optional, for browser tools like the Chrome DevTools MCP; the one-liner
  offers both, Node and the MCP registered with Claude Code (`--with chrome-devtools`
  installs them without asking). rlx itself never runs Node.
- The symbol index (`rlx code find|refs|similar`) needs nothing extra for Python.

## Documentation

| Page | What is in it |
| --- | --- |
| [Kimi Code](https://github.com/AISquare-Studio/rlx/blob/main/docs/kimi-code.md) | Run Claude Code on your Kimi Code subscription: adding the account, opting it into automatic selection, where its permission rules come from, what an agent's board commands can reach, usage, limits and cost, what stands aside, troubleshooting (auto mode, Remote Control, tracing) and what works as before (web search and fetch), and removing it |
| [Amazon Ergo](https://github.com/AISquare-Studio/rlx/blob/main/docs/amazon-ergo.md) | Run Claude Code on Amazon Ergo through Amazon Bedrock: the key and its Region, the inference profiles, what Bedrock's refusals mean, what the account runs, usage and cost (an estimate), what stands aside, the Doctor's rows, and removing it |
| [Usage sharing](https://github.com/AISquare-Studio/rlx/blob/main/docs/usage-telemetry.md) | Opt-in, anonymous daily counts of how rlx is used: what is collected, what never is, how to see exactly what would be sent, and how to turn it off |

## Community

Questions and ideas go to
[Discussions](https://github.com/AISquare-Studio/rlx/discussions), bugs
to [issues](https://github.com/AISquare-Studio/rlx/issues). Pull
requests are welcome:
[CONTRIBUTING](https://github.com/AISquare-Studio/rlx/blob/main/CONTRIBUTING.md)
has the setup and the one command CI runs. Releases are in the
[changelog](https://github.com/AISquare-Studio/rlx/blob/main/CHANGELOG.md);
to report a vulnerability, see
[SECURITY](https://github.com/AISquare-Studio/rlx/blob/main/SECURITY.md).

## License

[MIT](https://github.com/AISquare-Studio/rlx/blob/main/LICENSE)
