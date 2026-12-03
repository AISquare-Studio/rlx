# Run Claude Code on your Kimi Code subscription

A Kimi account in rlx is a Claude Code account whose model is Kimi's. The agent is still
Claude Code: the board, the hooks, tasks, `fleet tell`, `stop`, `restart` and the TUI work
on it as they do on any account. Its requests go to Kimi Code's Anthropic-compatible
endpoint, signed with your Kimi Code Console key, and draw on your Kimi Code membership
quota instead of an Anthropic plan.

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
  Claude Code on a Kimi account in `acceptEdits` mode instead and say so in one dim line. A
  mode you name on the command line (`--permission-mode plan`) is kept. Auto mode is also
  turned off in the session (Claude Code's `disableAutoMode` setting), so a permission
  dialog never offers "Yes, and switch to auto mode". Where your machine can run Claude
  Code's own sandbox, an agent's shell commands run there without asking instead: see
  [Claude Code's sandbox](#claude-codes-sandbox).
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

## Claude Code's sandbox

In `acceptEdits`, file edits in the agent's folders run without asking, and a shell command
no allow rule covers asks. Where your machine can run Claude Code's own sandbox, a fleet agent
on a Kimi account runs its shell commands in it instead, and they run without asking: tests,
builds, linters. What a sandboxed command can do:

- **Write** the agent's worktree and the temp directory, and nothing in the repository's
  `.git`. Every agent's branches and every commit live there, so a command that could write it
  could move another agent's branch or delete a commit. `git add`, `git commit`, a branch move
  and a fetch fail in the sandbox, and when the agent retries one outside it, it asks you.
- **Read** your files, except where a login or a key is kept: every Claude Code and Codex
  home (`~/.claude`, `~/.codex`, and every rlx account, each Kimi account's key with it),
  rlx's own credentials, `~/.config/rlx-dev`, `~/.kimi`, `~/.kimi-code`, `~/.config/gh`,
  `~/.ssh`, `~/.gnupg`, `~/.aws`, `~/.config/gcloud`, `~/.azure`, `~/.kube`,
  `~/.docker/config.json`, `~/.netrc`, git's credential files, `~/.npmrc` and `~/.pypirc`.
  The variables that carry a token (`GH_TOKEN`, `GITHUB_TOKEN`, `ANTHROPIC_API_KEY`,
  `OPENAI_API_KEY`, the AWS keys and others) are unset for it. Claude Code itself still signs
  in with the account's key: it reads the key outside the sandbox.
- **Reach** no network. A push, a `gh` call, a fetch or an install fails in the sandbox, and
  its retry outside it asks you, unless a rule of yours allows it.

rlx's board commands (`rlx task`, `note`, `board`, `team`) run outside the sandbox, allowed by
the account's own rules. Run one alone: chained with another command it stays inside, where the
board is read-only. Outside, `rlx task add --detail-file` reads only a file in the agent's
worktree.

**These always ask on a Kimi account**, in the sandbox or not, even where your own rules allow
`git push` or `gh`: a force push (`--force`, `--force-with-lease`, `-f`, a `+` refspec), a
push that deletes (`--delete`, `-d`), `--mirror` and `--prune`, `gh pr merge`,
`gh repo delete`, `gh release delete`, and `gh api` with `DELETE`. On an Anthropic account auto
mode's check weighs these; on Kimi nothing does. A deletion written as
`git push origin :branch` has no rule of its own (Claude Code reads a rule's trailing `:*` as
"any arguments"): in the sandbox it fails, with no network, and outside it, it asks unless
your rules allow `git push`.

The sandbox runs on macOS, and on Linux and WSL 2 with bubblewrap and socat installed
(`sudo apt-get install bubblewrap socat` on Debian and Ubuntu). Without them the agent stays
in `acceptEdits`, and the launch and `rlx doctor` say what to install. rlx also checks that
socat starts and that bubblewrap can make a sandbox; where either can't, the agent stays in
`acceptEdits`, and the launch and `rlx doctor` show the error. A mode you name yourself, and a
reviewer's read-only seat, are never sandboxed.

### Ubuntu's AppArmor restriction

On Ubuntu 23.10 and later, AppArmor refuses unprivileged user namespaces to programs it has no
profile for, and Claude Code makes one inside bubblewrap. There the launch and `rlx doctor` say
which switch your machine has on, and rlx leaves it on. Lifting it is yours to decide:

- **What it protects.** Not Claude Code alone: every program on the machine. An unprivileged
  user namespace hands a program, one an attacker runs as you included, kernel interfaces that
  are otherwise root's, a common route for kernel privilege-escalation exploits. Lifting the
  restriction takes that protection away from every program until the next reboot.
- **What it takes**, if you decide to: `sudo sysctl -w
  kernel.apparmor_restrict_unprivileged_userns=0`, and on Ubuntu 25.04 and later also
  `sudo apparmor_parser -R /etc/apparmor.d/bwrap-userns-restrict`, which unloads Ubuntu's
  profile for bubblewrap. CI's throwaway Ubuntu runner needs both. Both last until the next
  reboot.
- **Without it**, nothing breaks: the agent runs in `acceptEdits` and asks you before each
  shell command no rule allows.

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
