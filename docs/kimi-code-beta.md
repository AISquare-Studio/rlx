# Kimi Code CLI agents on a Kimi Business seat (beta)

This page is for a developer whose team gave them a seat in a Kimi Business workspace and
who wants rlx's agents to run on it. It takes about fifteen minutes, start to finish.

The route is rlx's native Kimi Code agent: rlx runs Kimi's own `kimi` binary, which signs
in with Kimi's own `kimi login`. That agent lives on the `rc/kimi-cli` branch and is in beta.
It is not in a release yet.

**A Business seat works both ways.** A Kimi API key made in your Business workspace's
console runs Claude Code on Kimi (`rlx accounts add --kimi`, see [Kimi Code](kimi-code.md)):
a Business-plan key passed rlx's live check on 2026-12-15. Kimi's own sign-in runs Kimi Code
CLI, which is what this page sets up.

If Kimi refuses a key (every Kimi Code endpoint answers 401 "The API Key appears to be
invalid or may have expired"), the key was made outside the Business workspace, or the seat
has no Kimi Code. Make the key in the Business workspace's console, or ask your admin for a
seat that includes Kimi Code.

## 1. Install rlx from rc/kimi-cli, and turn Kimi Code on

rlx installs as a uv tool, as the one-line installer makes it. Reinstall it from the
branch, then turn the native Kimi Code agent on:

```sh
uv tool install --force --python 3.13 --with tiktoken \
  "aisquare-cli @ git+https://github.com/AISquare-Studio/rlx@rc/kimi-cli"
uv tool list --show-version-specifiers    # aisquare-cli v0.10.4 [required: git+…@rc/kimi-cli]
rlx config set experimental.kimi true
rlx doctor                                # experimental: … kimi on
```

On macOS, write `aisquare-cli[tray]` in place of `aisquare-cli` to keep the menu-bar icon.

- **Native Kimi Code is experimental, and off until you turn it on.** While it's off, rlx
  offers no Kimi Code agent or account anywhere, and `--agent kimi` is refused with the
  command above. If you ran this branch before it had the switch, your Kimi Code accounts
  are hidden and no new Kimi Code agent starts until you run it. An agent that is already
  running stays on the board and is handled as before. `rlx config set experimental.kimi
  false` turns it off again. Claude Code on a Kimi key (`rlx accounts add --kimi`) isn't
  behind the switch.

- `rlx --version` reads 0.10.4 for the branch and the release alike. `uv tool list
  --show-version-specifiers` says which one you have.
- **To go back to the release:** run `uv tool install --force --python 3.13 --with tiktoken
  aisquare-cli==0.10.4`. `rlx upgrade --version 0.10.4` won't do it, because it reads the
  branch as 0.10.4 already.

## 2. Install Kimi Code CLI

Kimi Code CLI is an npm package and needs Node.js (rlx's CI uses Node 22).

```sh
npm install -g @moonshot-ai/kimi-code
kimi --version
```

rlx drives Kimi Code 2.9.0 or newer. 2.9.0 is the oldest rlx drives and the release its
native tests run on. It has `/workspace`, the command that moves a login to a Business
workspace. The owner's machine runs the beta on 2.10.0, but rlx's full native tests haven't
been run on it yet. 2.10.0 fixes "valid `config.toml` configurations causing errors during
sign-in, sign-out, or workspace switching". rlx writes its hooks into that file, which is why
step 3 comes before step 5.

## 3. Sign in, then move to your Business workspace

Kimi Code keeps its login in its home folder: `KIMI_CODE_HOME` if your shell sets it,
`~/.kimi-code` otherwise. rlx runs its Kimi agents on that home until you add Kimi Code
accounts of rlx's own (step 5), so this page signs in once, there.

```sh
kimi login --region global          # a kimi.ai account; --region mainland-cn for kimi.com
```

It prints a URL and a code. Open the URL on any device where you're signed in to the Kimi
account that holds the seat, and approve. It ends with one of:

- `Logged in to <workspace>. Run /workspace to switch.`: you're in a workspace, and others
  are listed;
- `Logged in to <workspace>.`: the account has a Business workspace and no other;
- `Logged in to managed:kimi-code.`: Kimi Code found no Business workspace for the
  account, or couldn't read its list. `/workspace` below says which: "No business
  workspaces available for this account." means you need an invitation from your admin.

On WSL, `kimi login` can fail with "OAuth request to https://auth.kimi.ai/api/oauth/token
failed: fetch failed:". WSL has no IPv6 route, and Node gives up when its IPv4 try is slow.
Run it again. If it keeps failing, make Node use IPv4 only:

```sh
NODE_OPTIONS="--dns-result-order=ipv4first --no-network-family-autoselection" kimi login --region global
```

**A sign-in is scoped to one workspace, and a fresh one may land in your personal
workspace.** There the plan is Free, and Kimi refuses every request with 403 "Your current
subscription does not have access to Kimi Code right now". To move to your Business
workspace, start Kimi Code and use its own command:

```sh
kimi
```

1. Type `/workspace` and pick your Business workspace. Kimi Code answers `Switched to
   <workspace>. Usage will be billed accordingly.`
2. Type `/status`. Its *Workspace* row reads `<your name> · <workspace>`, and its *Plan*
   row names the plan.
3. Type `/usage` to see the plan's quotas.
4. Type `/exit`.

rlx never switches a workspace for you. Kimi Code's own command does it. It rewrites the
login in your home, and every Kimi agent rlx starts afterwards uses that workspace. A later
`kimi login` can land in the personal workspace again, so run `/workspace` after every
sign-in.

## 4. Check that the seat works (one minute)

In a repository you work on:

```sh
cd ~/code/your-repo
kimi
```

1. If Kimi Code asks whether to trust the folder, say yes. It asks once per folder.
2. Type `/status`. Its *Workspace* row names your Business workspace.
3. Type `Reply with the single word: ready`. The answer is `ready`.
4. Type `/exit`.

To run the same check from a script: `kimi -p "Reply with the single word: ready"` prints
the answer and exits.

| What you see | What it means | What to do |
| --- | --- | --- |
| `ready` | The seat works | Go on to step 5 |
| 403 "Your current subscription does not have access to Kimi Code right now" | The login's workspace has no Kimi Code | `/workspace`, and pick the Business workspace. If you're already in it, the seat has no Kimi Code: ask your Business admin. On 2026-12-13 an account inside its Business workspace still read plan Free. |
| "No business workspaces available for this account." | The account belongs to no Business workspace | Ask your admin for an invitation, then `kimi login` again |
| "You have been removed from Business Membership…" | The admin took the seat away | Ask your admin |
| "Not logged in to Kimi Code." | No login in this home | `kimi login --region global` |
| *Upgrade Required* | Kimi's service wants a newer Kimi Code | Choose *Skip for this run*, or upgrade, and say which release on the board |

## 5. Connect rlx and spawn a Kimi agent

```sh
rlx agents connect kimi        # rlx's hooks in your Kimi Code home's config.toml
rlx agents status kimi
rlx doctor                     # its kimi-version row says whether the release is new enough
```

Then spawn it on a task, as any agent:

```sh
rlx fleet spawn coder --agent kimi --task <n>
rlx fleet ls
```

- **In the TUI:** pick *Kimi Code (beta)* in the Spawn dialog's Agent field. Its Permission
  field then lists Kimi Code's own modes.
- **Every coder on Kimi:** `rlx team bind coder --agent kimi` makes every later coder a Kimi
  agent. `rlx team bind coder --clear` undoes it.
- **What it starts with:** K3.1 Pro (thinking high) in *Never Ask* (`--auto`), so it works
  with no one watching. A reviewer runs the same way, with its Write and Edit tools refused by
  rlx. It can still change files through its shell, the same as a Claude Code reviewer, which
  is denied Edit and Write and keeps Bash. The Spawn dialog's Model and Permission fields,
  `--model`, `--permission-mode` and a role's own settings each change that for a spawn or a
  role.
  [Kimi Code (native)](kimi-code.md#kimi-code-native) has the whole table.

What to expect from a Kimi agent in this beta:

- **With no Kimi Code accounts of rlx's own, every Kimi agent runs on your one home,** on
  its login, workspace and plan quota, and stops as limited when that quota runs out. Add and
  enable accounts (`rlx accounts add --agent kimi`, `rlx accounts enable <slot>`), and when an
  agent's account reaches its monthly quota, rlx moves the agent to another enabled one with
  room, where it starts fresh with a hand-off brief. On a Business seat, each such account must
  be on the Business workspace: `rlx accounts list` shows the workspace each login is on, and
  `rlx accounts workspace <slot>` opens Kimi Code in its home for `/workspace`.
- **Approvals show the agent as needing you,** in `rlx fleet ls` and the TUI. Answer in its
  pane.
- **It asks you before a force push, a remote branch or tag delete, a merge (a pull
  request's, or a branch's through GitHub's API) or a repository delete,** in Always Ask and
  Ask When Needed. The command runs only on your yes. In Never Ask (`--auto`), which an agent
  starts in, nobody answers, so rlx refuses it. [What it asks you first](kimi-code.md#what-it-asks-you-first)
  lists every form. It reads the commands the agent runs, not the scripts they run, so keep
  branch protection on the branches that matter.
- **The Kimi keys in your environment don't reach it:** `KIMI_API_KEY`, the web search and
  fetch keys, and every `KIMI_MODEL_*`. The agent runs on its home's own sign-in and model.
- **rlx never types a line that starts with `/` or `!` into a Kimi agent.** Kimi Code takes
  those as its own commands (`/auto` changes its permission mode). So `rlx fleet tell <agent>
  "/workspace"` is refused. Type such a command in the agent's pane yourself.
- **A forced *Upgrade Required* screen holds the agent.** rlx doesn't type its first prompt
  into that screen. The agent shows as at a dialog of its own until you choose in its pane.

## What's left before rc/kimi-cli ships in a release

- **KB4, the hand-over resumes the same Kimi Code session** instead of starting fresh with
  a brief. Its draft branch, `fleet/solar-sparrow/01m933cf-kimi-kb4-carry`, isn't in a PR yet.
- **The older Kimi PRs:** [#864](https://github.com/AISquare-Studio/rlx/pull/864),
  [#866](https://github.com/AISquare-Studio/rlx/pull/866) (Claude Code on a Kimi key behind
  `[experimental]`, which isn't this switch: that route is released, and never behind one)
  and [#772](https://github.com/AISquare-Studio/rlx/pull/772). Task #6 posted a decision on
  each for the owner, who closes them.
- **Kimi's real refusal reasons:** [#958](https://github.com/AISquare-Studio/rlx/pull/958)
  (task #2) is in rc/0.10.5 and reaches this branch with the 0.10.5 sync; the workspace
  reporting reuses its wording.
- **Measured live, on a Business seat:**
  - a sign-in and a usage read on a throwaway slot;
  - Kimi's access-token lifetime;
  - Kimi Code's footer and quota screens on a real model;
  - Kimi Code 2.10.0, whose workspace-switch fix rlx's hooks may need.

  rlx's native tests run a loopback model with a fake key, so none of this is covered yet.
- **Owner's call:** whether a Kimi agent whose Kimi accounts are full may start fresh on a
  Claude Code or Codex account (`[accounts] cross_agent_handover`), and the reverse. The
  agent ships behind `[experimental] kimi`, off by default (the owner, 2026-12-15).
- **The release itself:** the branch moves onto a release train, with its CHANGELOG entries
  and the full Linux, macOS and Windows matrix and install checks green.
- **Console keys:** settled. A key made in a Business workspace's console runs Claude Code
  on Kimi: a Business-plan key passed rlx's live check on 2026-12-15.
