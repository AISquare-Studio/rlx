# Run Claude Code on your Kimi Code subscription

A Kimi account in rlx is a Claude Code account whose model is Kimi's. The agent is still
Claude Code: the board, the hooks, tasks, `fleet tell`, `stop`, `restart` and the TUI work
on it as they do on any account. Its requests go to Kimi Code's Anthropic-compatible
endpoint, signed with your Kimi Code Console key, and draw on your Kimi Code membership
quota instead of an Anthropic plan.

Kimi Code is a subscription, not pay-per-token billing. Every request a Kimi account makes
counts against your membership's quota, which your other Kimi devices, the Kimi CLI and your
other API keys share. Kimi Code starts at the Plus plan. K3.1 Pro needs Plus or higher; its
1M-token context needs Pro or higher. Keys from the pay-as-you-go Kimi Open Platform
(`api.moonshot.ai`) don't work here: use a key from the Kimi Code Console.

## Add the account

Make a key in the Kimi Code Console (kimi.ai/code/console, or kimi.com/code/console in
mainland China). The console shows it once. Then:

```sh
rlx accounts add --kimi
```

rlx asks for the key with hidden input, checks it with Kimi, and makes a new account slot.
It says which slot. Nothing is made until Kimi takes the key: a key Kimi refuses, or a key
rlx couldn't check, adds nothing (see [Troubleshooting](#troubleshooting)). The check
doesn't send a prompt, so an account whose plan lacks Kimi Code can still be added. If Kimi
says so in its answer to the check, nothing is added. In the TUI, the ▾ beside *+ Add* on
the Accounts page lists *Kimi Code* (Claude Code on a Kimi Code Console key), which does the
same. Choose it once and the button itself reads *+ Add Kimi Code account*, until you choose
another kind.

- `--key-file PATH` reads the key from a file instead (`--key-file -` reads stdin).
- rlx finds your region by trying kimi.ai, then kimi.com. `--region global` or
  `--region china` names it.
- The slot runs K3.1 Pro with a 256K context. `--model 'k3.1-pro[1m]'` pins the
  1M-context model instead.
- Run it again to replace the key in place: `rlx accounts add --kimi` replaces the key of
  the Kimi account you have, and `--slot <slot>` names one when you have several. The
  account keeps its model, and rlx tries its region first, unless you name them. `--new`
  adds another Kimi account beside it. In the TUI, once you have a Kimi account, the box
  asks what the key is for: to replace one account's key, or to add another. Every Kimi row
  offers *Replace key*, which opens the box on that account; it stays in view when Kimi
  refused the account's key or the account has none.

The key is kept in one place: a file only you can read, inside the slot. Claude Code reads
it from there through its `apiKeyHelper` setting. It isn't in `settings.json`, the
environment rlx builds, the board or any log. The add also gives the slot its permission
rules: see [Permissions on a Kimi account](#permissions-on-a-kimi-account).

Check it:

```sh
rlx accounts list            # the slot shows as Kimi, with its region and model
rlx doctor --live            # its row: the key file, Kimi's endpoint, the key, the model
rlx accounts run <slot>      # Claude Code on the slot; /status shows Kimi's base URL
```

`rlx doctor` without `--live` checks only the key file, and says the rest is `--live`'s. Its
`anthropic routing` row names the slot's base URL as Kimi Code's, not as a gateway of yours:
`Kimi Code · global (kimi.ai) for account 2: https://api.kimi.ai/coding/ in
…/accounts/claude/2/settings.json (the slot's own endpoint)`. A Kimi URL anywhere else, such
as the environment of a shell a Kimi session started, reads `(Kimi's endpoint)`, with no
account.

## Use it for agents

A new Kimi account stays out of automatic selection, so nothing moves onto your Kimi quota
until you say so. `accounts add` ends by saying how to opt in (`rlx accounts enable 2`; where
a Codex account has the same number, it names the slot as commands take it then,
`claude-code:2`), and until you do,
`rlx accounts list` marks the account `(auto off)` and names the command (`--json` gives it as
the account's `provider.enable`). Until then, an agent runs on it only when you name it:

```sh
rlx fleet spawn coder --account <slot> --task <n>
rlx launch coder --account <slot>
rlx team bind coder --account <slot>    # every coder from now on
```

The TUI's Spawn dialog lists the account too. A launch that would have to pick an account
by itself, while only a Kimi account that isn't opted in could run it, stops and says how to
name it or opt it in. To let rlx pick it like any other account:

```sh
rlx accounts enable <slot>   # "… is enabled — it runs on Kimi Code, and is now in automatic selection"
```

Making it the machine's default (`rlx accounts default <slot>`) opts it in too, since the
default is what an automatic pick takes first. `rlx accounts disable <slot>` takes it out of
automatic selection again; naming it still works. On the Accounts page, *Enable* on its row
(in its ⋯ menu on a narrow terminal) opts it in.

## Usage, limits and cost

**Usage.** `rlx accounts usage` and the TUI's Accounts page read a Kimi account's quota from
Kimi's usage endpoint, in the columns every account has: *session* is the rolling 5-hour
window, *week* the weekly window on the legacy plans that have one (a dim — on the others),
and *month* the monthly quota, each with how much is used and when it resets. The *plan*
column names its membership tier, which rlx reads from Kimi once a day; until then it reads
"Kimi Code". If Kimi has no figures for the key, the account reads "Kimi's
usage endpoint has no figures for this key", and rlx learns its limits from the errors its
sessions hit instead. It never shows a figure nobody read.

**Limits.** Kimi has three limits: the 5-hour window, the weekly window (legacy plans only)
and the monthly quota. When a session hits one, Kimi says which ("You've reached your
5-hour usage limit", "… monthly usage limit for this billing cycle") and Claude Code stops.
rlx reads that as the account's limit, as it reads Anthropic's, and marks the account full
until the window resets, at the time Kimi's usage reading gives for it. Kimi's message
names no time, so with no reading rlx waits the window's own length at most: 5 hours,
7 days, or 31 days for the month. A monthly limit's line on the board says "resets with the
billing cycle" and the latest it can be, and a reading that shows the month under 100 %
lifts it sooner. Kimi's Extra Usage bills a prepaid balance past the quota, but only if you
turned it on in Kimi.

**Hand-over.** A Kimi agent that hits a limit moves to another Kimi account you opted in
that has room, and resumes its session there. With `[accounts] cross_agent_handover` on and
every such account full, it starts fresh on another agent's account instead, as any agent
does with that setting. See [Moving an agent between
accounts](#moving-an-agent-between-accounts).

**Cost.** A Kimi account's tokens are counted, never priced at Claude's prices: Kimi bills
them as part of the membership. `rlx fleet top` shows `plan` in such an agent's cost column,
with a note under the table, and its total says the same: a fleet of Kimi agents alone totals
`plan`, and a mixed one totals its priced agents and names the plan beside them
(`$1.20 + plan`). In `--json`, the totals carry `"included": "included in the Kimi plan"`.
`rlx outcomes` and the TUI's *Usage & stats* page say its tokens
are "included in the Kimi plan", not priced.

**Models and effort.** A Kimi account runs Kimi's models only. rlx's own model choices (a
role's model, a model ladder's rung, the Spawn dialog, `--model`) speak in Claude Code's tiers
(`opus`, `sonnet`, …), and every tier runs the slot's model. A Kimi model id (`k3.1-pro`,
`k3.1-pro-highspeed`, `kimi-for-coding`, …) runs as itself. `k3.1-pro[1m]` runs only on a slot
added with it: on a 256K slot it runs the slot's model. Anything else, a full Anthropic model
id first, is refused before anything starts, with the ids the slot can run. Kimi retired K3 and
K3 256K (`k3`, `k3-256k`) on 2026-12-18 ([Kimi's
notice](https://www.kimi.com/code/docs/en/kimi-code/models.html)): rlx no longer offers them,
and whatever still names one runs `k3.1-pro` in its place. A `--model k3` you type says so when
it launches. A role, a team profile or a Spawn pick saved with one is read as `k3.1-pro` when
rlx loads it, so its launch has nothing to say: the Doctor names it until its next save writes
`k3.1-pro`. Effort maps to K3.1 Pro's three levels, never below what you asked: `low` stays
low, `medium` and `high` run high, `xhigh` and `max` run max. Thinking stays on, which K3.1 Pro
requires: a shell's `MAX_THINKING_TOKENS=0` is left out of the launch, and the launch says so.

## Moving an agent between accounts

A conversation stays on the provider that wrote it. Its thinking is signed by that provider
and its model names are that provider's, so the other one would refuse it. rlx records the
provider when it starts the agent, so this still holds after its account is removed, or its
number is reused by another account.

- `rlx fleet switch <label> --to <slot>` moves an agent from one Kimi account to another
  and resumes its session there. From a Kimi account to an Anthropic one, or back, it's
  refused, and nothing is stopped. To carry on with the task on another provider, stop the
  agent and spawn a new one on that account for the same task.
- A usage-limit hand-over, and `fleet switch` without `--to`, move a Kimi agent only to
  another Kimi account you opted in, never to an Anthropic one, and never to one whose key
  Kimi refused. When there's none with room, the agent stays where it is and waits for its
  limit to lift, unless `[accounts] cross_agent_handover` is on: then a hand-over starts it
  fresh on another agent's account, since no conversation moves between agents either.
- A restart or a fork onto another provider's account (the Spawn dialog's *Continue from*)
  starts fresh, with a hand-off prompt built from the board, and says so.

## Permissions on a Kimi account

Claude Code's `auto` permission mode sends each action that no allow rule covers to a safety
check on Anthropic's own server. Behind Kimi that check never answers, and the agent stops
on a question only a person can answer. `auto` is every fleet role's mode and Claude Code's
own default, so `rlx launch`, `rlx accounts run` and the fleet start Claude Code on a Kimi
account in `acceptEdits` mode instead, and say so in one dim line.

- A mode you name on the command line (`--permission-mode plan`) is kept. A `defaultMode`
  in a settings file is not: the launch names `acceptEdits` on the command line, which wins
  over it.
- File edits in the agent's folders run without asking. A shell command no allow rule
  covers asks you, and the fleet shows the agent as needing you.

**Where its rules come from.** A Kimi account's `settings.json` is its own. It carries the
account's login, so it is never linked to your plain Claude Code's settings, as an Anthropic
account's can be. Its rules come from two places:

- **rlx's board commands.** The add writes allow rules for the commands an agent uses to
  work with its team, each by name and under both `rlx` and `aisquare`
  (`Bash(rlx task claim:*)`, `Bash(aisquare task claim:*)`, …):
  `task add/list/show/claim/next/review/done/block/release/reopen`, `note`, `board` and
  `team show/status/log/verify/focus/signals`. `team spawn` and `team bind` (which can run a
  program, or change a role's launch for the next one) and `task drop` aren't among them, so
  they ask. Every launch onto the account (a spawn, restart, resume or switch, `rlx launch`,
  `rlx accounts run`) makes sure the rules are still there, whatever `share_settings` says.
  An account added before rlx wrote them gets them at its next launch, which says "account N
  now allows rlx's board commands (…)". An account that allowed all of `task` and `team`, as
  an earlier build wrote, has those two rules taken out at its next launch, and they're
  never merged in from your plain settings. rlx itself allows these commands and nothing
  else: a test run or a commit is yours to allow.
- **Your plain Claude Code's permissions.** The `allow`, `ask`, `deny` and
  `additionalDirectories` of your plain `settings.json` (`~/.claude/settings.json`) are merged
  into the account's own: at the add, at `rlx accounts settings --sync`, and at each launch
  while `[accounts] share_settings` is on. The account's own rules stay as they are, and a
  rule it already has in one list is never added to another. A rule a merge added that your
  plain settings no longer have is taken out at the next merge.

Two kinds of plain rule are merged differently, because an agent with no person watching
runs the board commands:

- A `deny` is always merged, even one that covers a board command: what you denied stays
  denied. A launch onto the account then names the deny rule and the board commands it
  stops.
- An `ask` broader than a board command (`Bash`, `Bash(*)`, `Bash(rlx *)`,
  `Bash(aisquare:*)`) isn't merged. It was written for you at your own prompt, and would stop
  every board command the agent runs. An `allow` it was overriding isn't merged either (for
  example `Bash(rlx fleet ls:*)` under `Bash(rlx *)`), so that command asks on the Kimi
  account, as it does for you. An `ask` on one board command, such as
  `Bash(aisquare task done:*)`, is merged as written.

To let an agent run more without asking, allow the commands in your plain `settings.json` and
run `rlx accounts settings --sync`, or allow them in the account's own `settings.json`.

## What an agent's board commands can reach

A Kimi agent's board commands run with nobody asked, so rlx limits what any agent's board
command can do. This holds for every agent rlx starts (by `rlx launch`, the fleet or
`rlx accounts run`), on any account, Anthropic's too:

- `rlx task add --detail-file PATH` reads only a regular file of at most 1 MB inside the
  agent's own tree: the folder rlx launched it in. A file outside it, a link out of it or a
  `..` path is refused, and nothing of the file is read, so an agent can't put a key or a
  login on the board by naming its file. A manager also reads one from its own rlx state
  folder (`projects/<id>/manager/` in rlx's home), where it keeps its contracts, and from no
  other. On native Windows, where no rlx agent runs, an agent's board command reads no file
  by name; give the text with `--detail` instead.
- An agent's `note`, `task`, `team` and `brief` commands take `--as` only for its own session
  (left out, it's its own), and name only its own board's tasks. Anything else is refused,
  with nothing written. rlx's MCP server, when the launch mounts it (`[agents] mcp`), is bound
  the same way. A manager keeps its powers over its own board.
- A command you type at a shell no agent started is unchanged: it reads any file you name.

**After upgrading, restart your running agents:** Restart all… under ⚙ Settings does every
one, or use each agent's Restart, managers first. An agent an earlier rlx started has no
tree, so every `--detail-file` it passes is refused ("this agent's launch named no tree …:
restart it in its project from rlx (Restart all… under ⚙ Settings, or the agent's Restart,
managers first)") until it is restarted, and a manager passes its contracts by path.

## What else stands aside on a Kimi account

- **Remote Control.** Claude Code turns it on only behind the Anthropic API. A launch on a
  Kimi account leaves it off, with one dim line saying why.
- **Explainability tracing.** The tracing proxy forwards to Anthropic, so a Kimi account is
  never traced. With tracing on, a launch on a Kimi account keeps Kimi's base URL and says,
  in one dim line, that tracing is not on a Kimi account. Every other agent stays traced.
- **Persona import.** When the manager runs on a Kimi account, `rlx persona import` asks
  Kimi with the slot's own model. If Kimi can't give a structured answer, the error says the
  call ran on Kimi, and the next engine runs on Anthropic credentials, as it would with no
  manager. That next engine, the Anthropic API, doesn't run from a shell in a Kimi agent's
  pane: see below.
- **Not standing aside: web search and web fetch.** Claude Code's WebSearch and WebFetch
  tools work on a Kimi account: on the dev account, an agent's search found Kimi Code's own
  page and its fetch of a web page came back 200 (Claude Code 2.1.335, December 2026). The
  search goes to Kimi's endpoint like every other request, not to Anthropic.

## Credentials stay with their provider

- A launch on a Kimi account uses that account: it doesn't pass on your shell's
  `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` or `CLAUDE_CODE_OAUTH_TOKEN`, or tracing's
  headers, which Claude Code would send to Kimi ahead of the slot's own key. It leaves them
  out without a line saying so.
- Claude Code passes a Kimi account's settings (its base URL and model pins) to every
  process it starts. So `rlx launch` or `rlx accounts run` typed in a Kimi agent's pane, onto
  an Anthropic account, leaves them out, and says so. Your Anthropic login never goes to
  Kimi, and a Kimi model name never goes to Anthropic.
- For the same reason, persona import's api engine (the Anthropic API, called directly)
  refuses to run in a Kimi agent's pane: the API client would follow the inherited Kimi base
  URL with your Anthropic key. The import says so and goes on to its next engine, if any. Run
  it from an ordinary shell to use the Anthropic API.

## Output you can ignore

- Claude Code doesn't know Kimi's model names. In print mode (`claude -p`, which persona
  import's manager engine runs) it writes a line such as
  `[claude-code:unrecognized_model] {"model":"k3.1-pro",…}` to stderr. It's harmless: the
  request runs on the slot's model.
- Claude Code's banner reads `k3.1-pro · API Usage Billing`, as it does for any key. Kimi
  bills a Console key's requests to your membership's quota.
- `/status` lists Kimi's URL as its `Anthropic base URL`, and `Auto mode server:
  Disabled`. Both are expected on a Kimi account.
- If the slot's `settings.json` sets `"defaultMode": "plan"`, Claude Code may ask "Make auto
  mode your default permission mode?" with *Yes* chosen. Answer *No*: *Yes* writes
  `"defaultMode": "auto"` into the slot's settings, which the launch's `acceptEdits` wins
  over anyway (see [Permissions on a Kimi account](#permissions-on-a-kimi-account)).

## Troubleshooting

- **Kimi refused the key.** "Kimi refused the key" is followed by what Kimi said, and the fix
  depends on it. Nothing was added. Only a 401, or a 403 carrying Kimi's own authentication
  error, counts as a refusal.
  - *"The API Key appears to be invalid or may have expired."* The key is mistyped, revoked
    or expired. Make a new key in the Kimi Code Console. If a brand-new key is refused too,
    the refusal is on Kimi's side: ask Kimi support.
  - *"Invalid Authentication."* This is usually a Kimi Open Platform key (platform.kimi.ai,
    `api.moonshot.ai`), which doesn't work on Kimi Code. Use a key from the Kimi Code
    Console.
  - *"The account associated with these credentials was not found or is no longer active."*
    Sign in to Kimi to check the account is still active, then make a new key.

  On an account you have, `rlx accounts usage` shows "Kimi refused the slot's key (HTTP
  401)" with Kimi's words, and `rlx doctor --live` shows the key ✗. Until you replace it, no
  automatic choice takes the account. Make a new key in the Kimi Code Console and run
  `rlx accounts add --kimi --slot <slot>`.
- **The plan has no Kimi Code.** Kimi can take the key and still turn the account away with
  "Your current subscription does not have access to Kimi Code right now…". It may take the
  key at the add and answer its usage, and only refuse prompts. So the first sign may be a
  session where every prompt fails with this message. When Kimi
  gives this answer to one of rlx's own checks, rlx says "Kimi says the account's plan has
  no Kimi Code access" with Kimi's words:
  - at the add, nothing is added, and replacing a key with `--slot` leaves the account as
    it was;
  - on an account you have, `rlx accounts usage` and `rlx doctor --live` say the same, and
    no automatic choice takes the account.

  Either way, a new key won't help. Kimi Code starts at the Plus plan, and a Kimi Business
  member needs a seat that includes Kimi Code, which the workspace's admin assigns. Move the
  account to a plan, or a seat, that includes it. Once Kimi answers again, rlx uses the
  account again, with the same key.
- **Kimi's other 403s.** Kimi can say it's "unable to verify your membership benefits at
  this time", or that the plan doesn't cover a model or a context length. None of these
  means the key is wrong or the plan has no Kimi Code: Kimi took the key and wouldn't
  answer. `rlx accounts usage` says "Kimi took the key and would not answer" with Kimi's
  words, and the Accounts page shows "Kimi: could not be read", with Kimi's words when you
  hover. `rlx doctor --live` shows the key ✓, then the account ✗ with Kimi's words. The next
  read asks again. For the first one, Kimi's advice is to wait and retry. Nothing is held
  against the account: automatic choice still takes it. At the add, rlx says the key could
  not be checked, with Kimi's words, and adds nothing.
- **An error from in front of Kimi.** A 403 from Kimi's edge (a Cloudflare block page)
  or a 5xx says nothing about your key, so rlx treats it as a reading it couldn't take. At
  the add, it says "the key could not be checked with Kimi (… HTTP 403) — nothing was added",
  and the same with the reason when no answer comes (no connection, or none within 10
  seconds). On an account you
  have, usage shows the HTTP status from Kimi's usage endpoint, `doctor --live` says "nothing
  said of the key", and the next read tries again. If it persists, check your network, proxy
  or VPN.
- **The key isn't one key.** At the add, a key with spaces or line breaks inside is refused
  ("that is not one key"), and so is one cut short in copying, ending in "…" ("that is not a
  whole key"). A key file edited by hand into something that isn't one key is never sent:
  `rlx doctor`'s row and `rlx accounts usage` say the key file is not one key, and usage
  gives the fix, to re-add its key. Re-add it with `rlx accounts add --kimi --slot <slot>`.
- **An agent asks before a board command.** The launch says why in a dim line. "rlx's board
  commands are not allowed in account N's settings.json (…)" means the account's
  `settings.json` isn't a file of its own, or doesn't read as JSON, so rlx couldn't add its
  rules. "account N's settings.json denies …" names a deny rule of yours that covers them.
- **No usage figures.** "Kimi's usage endpoint has no figures for this key" means what it
  says: Kimi answered, with no window rlx knows. The account still works; rlx learns its
  limits from the sessions' errors.
- **A model is refused.** "slot N runs on Kimi Code (k3.1-pro): '…' is not a Kimi model"
  means a full Anthropic model id reached a Kimi account: a role's model, a `--model` you
  typed, or a ladder. Use a tier (`opus`, `sonnet`) or a Kimi id.
- **"There's an issue with the selected model (k3)".** That is how Claude Code shows Kimi's
  "not found"; Kimi's own "model id does not exist" is read the same way. When the model is
  `k3` or `k3-256k`, the board's line adds that Kimi retired it and to pick `k3.1-pro`: a
  session started before the retirement still asks for it. `/model k3.1-pro` in the session
  moves it, and a restart runs `k3.1-pro` already.
- **"settings.json is a link to …, which still names k3".** rlx never set a Kimi account to
  K3, but a file edited by hand can name it. rlx rewrites the account's own files at its next
  launch, never a file a link points to: change the model settings named there to `k3.1-pro`.
  Until then each launch and the Doctor name that file.

## Remove it

```sh
rlx accounts remove <slot>
```

This removes the account and deletes its key file. rlx keeps the slot's folder, renamed,
and says where, until you delete it. While a fleet agent still runs on the account, the
removal is refused, because the agent's next request needs that key. Stop the agent first
(`rlx fleet stop <label>`, or `rlx fleet reap` for agents whose pane is gone), or pass
`--force` to remove it anyway: the removal then names the agents left without a key, and
their next request fails with Claude Code's "Not logged in". To revoke the key itself,
delete it in the Kimi Code Console.

## Rolling back to 0.10.2.1

rlx 0.10.2.1 doesn't know Kimi accounts. It reads one as signed out, so it never picks it on
its own and never asks you to sign in to it. It still launches it when something names it,
though: `--account <slot>`, a role binding or a default that names the slot, or a restart of
an agent that ran on it. That launch has none of what this page describes: no Kimi model
names in place of Anthropic's, no `acceptEdits` in place of auto mode, and your shell's
Anthropic credentials and tracing headers aren't left out, so Claude Code may send them to
Kimi.

So before you roll back, remove each Kimi account (`rlx accounts remove <slot>`, above).
If you keep one, make sure nothing names it after the rollback: no `--account`, role binding
or default, and no restart of an agent that ran on it. After upgrading again, add it back
with `rlx accounts add --kimi`.
