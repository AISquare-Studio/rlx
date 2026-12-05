# Run Claude Code on your Kimi Code subscription

A Kimi account in rlx is a Claude Code account whose model is Kimi's. The agent is still
Claude Code: the board, the hooks, tasks, `fleet tell`, `stop`, `restart` and the TUI work
on it as they do on any account. Its requests go to Kimi Code's Anthropic-compatible
endpoint, signed with your Kimi Code Console key, and draw on your Kimi Code membership
quota instead of an Anthropic plan.

rlx can also run Kimi Code CLI itself as a fleet agent, in beta. For work nobody watches,
choose that one: see [Kimi Code (native)](#kimi-code-native).

## What it costs

Kimi Code is a subscription, not pay-per-token billing. Every request a Kimi account makes
counts against your membership's quota, which your other Kimi devices, the Kimi CLI and your
other API keys share.

- Kimi Code starts at the Plus plan. K3.1 Pro needs Plus or higher; its 1M-token context
  needs Pro or higher.
- The quota has a rolling 5-hour window and a monthly total. Legacy plans also have a
  weekly window.
- When the quota runs out, your agents stop until it resets. Kimi's Extra Usage bills a
  prepaid balance after that, but only if you turned it on in Kimi.
- Keys from the pay-as-you-go Kimi Open Platform (`api.moonshot.ai`) don't work here. Use a
  key from the Kimi Code Console.

## Add the account

Make a key in the Kimi Code Console (kimi.ai/code/console, or kimi.com/code/console in
mainland China). The console shows it once. Then:

```sh
rlx accounts add --kimi
```

rlx asks for the key with hidden input, checks it with Kimi, and makes a new account slot.
It says which slot. To read the key from a file instead, pass `--key-file PATH`
(`--key-file -` reads stdin). rlx finds your region by trying kimi.ai, then kimi.com;
`--region global` or `--region china` names it. The slot runs K3.1 Pro with a 256K
context; `--model 'k3.1-pro[1m]'` pins the 1M-context model instead.

The key is kept in one place: a file only you can read, inside the slot. Claude Code reads
it from there through its `apiKeyHelper` setting. It isn't in `settings.json`, the
environment rlx builds, the board or any log. Run `rlx accounts add --kimi --slot <slot>`
to replace the key in place.

Check it:

```sh
rlx accounts list            # the slot shows as Kimi, with its region and model
rlx accounts run <slot>      # Claude Code on the slot; /status shows Kimi's base URL
```

## Use it for agents

A new Kimi account stays out of automatic selection, so nothing moves onto your Kimi quota
until you say so. Until then, an agent runs on it only when you name it:

```sh
rlx fleet spawn coder --account <slot> --task <n>
rlx launch coder --account <slot>
rlx team bind coder --account <slot>    # every coder from now on
```

The TUI's Spawn dialog lists the account too. To let rlx pick it like any other account,
opt it in:

```sh
rlx accounts enable <slot>
```

## Moving an agent between accounts

A conversation stays on the provider that wrote it. Its thinking is signed by that provider
and its model names are that provider's, so the other one would refuse it. rlx records the
provider when it starts the agent, so this still holds after its account is removed, or its
number is reused by another account.

- `rlx fleet switch <label> --to <slot>` moves an agent from one Kimi account to another
  and resumes its session there. From a Kimi account to an Anthropic one, or back, it's
  refused, and nothing is stopped. To carry on with the task on another provider, stop the
  agent and spawn a new one on that account for the same task.
- A usage-limit hand-over, and `fleet switch` without `--to`, never move a Kimi agent to an
  Anthropic account. When the next account in line is an Anthropic one, the move is refused,
  nothing is changed, and the agent stays on its Kimi account.
- A restart or a fork onto another provider's account (the Spawn dialog's *Continue from*)
  starts fresh, with a hand-off prompt built from the board, and says so.

## What stands aside on a Kimi account

- **Auto mode.** Claude Code's `auto` permission mode sends each action that no allow rule
  covers to a safety check on Anthropic's own server. Behind Kimi that check never answers,
  and the agent stops on a question only a person can answer. `auto` is every fleet role's
  mode and Claude Code's own default, so `rlx launch`, `rlx accounts run` and the fleet start
  Claude Code on a Kimi account in `acceptEdits` mode instead and say so in one dim line. A mode you name yourself
  (`--permission-mode plan`) is kept.
  File edits in its folders run without asking. A shell command your allow rules don't
  cover asks you, and the fleet shows the agent as needing you. To let an agent work
  unattended, allow the commands it runs (for example `Bash(git status:*)`) in the slot's
  `settings.json`.
- **Remote Control.** Claude Code turns it on only behind the Anthropic API. A launch on a
  Kimi account leaves it off, with one dim line saying why.
- **Explainability tracing.** The tracing proxy forwards to Anthropic, so a Kimi account is
  never traced. With tracing on, a launch on a Kimi account keeps Kimi's base URL and says,
  in one dim line, that tracing is not on a Kimi account. Every other agent stays traced.
- **Not standing aside: web search and web fetch.** Claude Code's WebSearch and WebFetch
  tools work on a Kimi account: on the dev account, an agent's search found Kimi Code's own
  page and its fetch of a web page came back 200 (Claude Code 2.1.335, December 2026). The
  search goes to Kimi's endpoint like every other request, not to Anthropic.
- **Persona import.** When the manager runs on a Kimi account, `rlx persona import` asks
  Kimi with the slot's own model. If Kimi can't give a structured answer, the error says the
  call ran on Kimi, and the next engine runs on Anthropic credentials, as it would with no
  manager. That next engine, the Anthropic API, doesn't run from a shell in a Kimi agent's
  pane: see below.

## Credentials stay with their provider

- A launch on a Kimi account doesn't pass on your shell's `ANTHROPIC_API_KEY`,
  `ANTHROPIC_AUTH_TOKEN` or `CLAUDE_CODE_OAUTH_TOKEN`, or tracing's headers. Claude Code
  would send those to Kimi ahead of the slot's own key. The launch names what it left out,
  never the values.
- Claude Code passes a Kimi account's settings (its base URL and model pins) to every
  process it starts. So `rlx launch` or `rlx accounts run` typed in a Kimi agent's pane, onto
  an Anthropic account, leaves them out, and says so. Your Anthropic login never goes to
  Kimi, and a Kimi model name never goes to Anthropic.
- For the same reason, persona import's api engine (the Anthropic API, called directly)
  refuses to run in a Kimi agent's pane: the API client would follow the inherited Kimi base
  URL with your Anthropic key. The import says so and goes on to its next engine, if any. Run
  it from an ordinary shell to use the Anthropic API.

## Remove it

```sh
rlx accounts remove <slot>
```

This removes the slot, with its key file. While a fleet agent still runs on the account, the
removal is refused, because the agent's next request needs that key. Stop the agent first
(`rlx fleet stop <label>`), or pass `--force` to remove it anyway: the removal then names
the agents left without a key. To revoke the key itself, delete it in the Kimi Code Console.

## Kimi Code (native)

rlx also runs Kimi Code CLI (`kimi`, from npm's `@moonshot-ai/kimi-code`) as a fleet agent
of its own, in beta. The agent is then Kimi's harness, with its own tools and its own
permission modes, not Claude Code.

### Which one to choose

- **For unattended work, choose native Kimi Code.** On a Kimi account, Claude Code's auto
  mode stands aside (see above), so any shell command your allow rules don't cover waits
  for a person. Kimi Code's own *Ask When Needed* mode decides routine edits and commands
  itself and asks only about the rest, so an agent can work through a task with no one
  watching.
- **Choose Claude Code on a Kimi account** to keep Claude Code's tools, skills and
  settings, and rlx's account slots for it: their usage, their limits and the move to
  another Kimi account when one runs out. It suits work someone is around to answer.

### Set it up

rlx drives Kimi Code 2.9.0 or newer:

```sh
npm install -g @moonshot-ai/kimi-code
kimi login                       # signs in by a device code, in Kimi Code's own home
rlx agents connect kimi          # rlx's hooks, in that home's config.toml: a launch needs them
rlx doctor                       # kimi-version: the release, and whether it is new enough
```

Kimi Code keeps its login and settings in one folder: `KIMI_CODE_HOME` when your shell sets
it, `~/.kimi-code` otherwise. In this beta, rlx runs Kimi Code on that folder: it doesn't
keep Kimi Code account slots yet, read their usage, or move an agent between them at a limit.

### Use it for agents

```sh
rlx fleet spawn coder --agent kimi --task <n>
rlx team bind coder --agent kimi        # every coder from now on
```

In the TUI, pick *Kimi Code (beta)* in the Spawn dialog's Agent field. Its Permission field
then lists Kimi Code's own modes for each rlx permission it can run, and hides Claude Code's
*Permission mode*:

| rlx permission | Kimi Code mode |
| --- | --- |
| `workspace:auto`, every role's default | Ask When Needed (`--yolo`) |
| `read_only:auto`, a reviewer's default | Plan, Ask When Needed (`--plan --yolo`) |
| `workspace:ask`, `full:ask` | Always Ask |
| `read_only:ask` | Plan, Always Ask (`--plan`) |
| `full:never` | Never Ask (`--auto`) |

Kimi Code's Never Ask runs every command, inside the workspace or not, so it is `full:never`
alone: `rlx fleet spawn coder --agent kimi --permission-mode workspace:never` is refused, and
the refusal says what to use instead (`workspace:auto`, or `full:never`). Kimi Code starts in
its home's `default_permission_mode` when no flag names a mode, so a launch that should ask
is refused while that setting is looser than asking. The refusal names the file and the
setting, and rlx doesn't change your home's settings itself.

### What rlx does differently for it

- **Its screens.** rlx reads Kimi Code's prompt, a turn running, its approval panel and its
  own dialogs. An approval it asks for shows the agent as needing you, in `rlx fleet ls` and
  the TUI.
- **Its upgrade screen.** A fleet launch turns Kimi Code's automatic update off. When Kimi's
  service still demands a newer release, Kimi Code opens its *Upgrade Required* screen
  before it starts, and there an Enter installs. rlx doesn't type the agent's first prompt or
  a `fleet tell` into that screen: the agent shows as at a dialog of its own, and the choice
  is yours, in its pane.
- **Its commands.** rlx never types a line that opens with `/` or `!` into a Kimi Code pane:
  those are Kimi Code's own commands. `/auto` opens a picker that the next line typed answers,
  which changes the agent's permission mode, and `!` runs the rest in its shell. A `fleet
  tell` of one is refused, and so is the same line from a spawn's or a restart's prompt, the
  Remote or the captain. This stays now that rlx reads Kimi Code's screen: seeing the picker
  doesn't make it safe to type into. To run one of its commands, type it in the agent's pane
  yourself.
- **Folder trust.** A fleet launch trusts the agent's folder for it, so Kimi Code doesn't ask.
