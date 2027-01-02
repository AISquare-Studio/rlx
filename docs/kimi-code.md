# Kimi Code

rlx runs [Kimi Code](https://www.kimi.com/code/), Kimi's own coding agent, beside Claude Code
and Codex: on the board, in the fleet, in Spawn and on the Accounts page. Each agent is a real
`kimi` session with its own tools and its own permission modes.

It runs on your Kimi membership's quota, which your other Kimi devices share. Kimi Code starts
at the Plus plan. On a Kimi Business seat, [pick its workspace](#on-a-kimi-business-seat) after
you sign in.

Do you run Claude Code on a Kimi key from an earlier rlx? It works as before: see [Claude Code on
a Kimi key](#claude-code-on-a-kimi-key-if-you-already-have-one).

<a id="kimi-code-native"></a>

## Set it up

**1. Install Kimi Code.** It is an npm package, and rlx drives 2.9.0 or newer:

```sh
npm install -g @moonshot-ai/kimi-code
kimi --version
```

Kimi Code 2.12.0 needs Node.js 24.15 or newer. On Node.js 22, install 2.9.0:
`npm install -g @moonshot-ai/kimi-code@2.9.0`. Where `kimi` isn't installed, rlx says so where it
would offer it, and where to get it.

**2. Add an account.** rlx keeps each Kimi Code account in a folder of its own, as it does for
Claude Code and Codex:

```sh
rlx accounts add --agent kimi    # a new account, signed in with Kimi Code's device code
rlx accounts enable <slot>       # let rlx pick it by itself too
```

In the TUI, choose *Kimi Code* from the ▾ beside the Accounts page's add button. Kimi Code prints
a URL and a code: open the URL on any device where you're signed in to the Kimi account, and
approve. The sign-in is on kimi.ai unless you add `--region china` (kimi.com).

A new account stays out of automatic selection until you enable it: the Accounts page shows it as
*not enabled*, and `rlx accounts` marks it `(auto off)` and names the command that enables it.
`--account <slot>` runs it before that. An account that you enabled in 0.10.6 or 0.10.7, and then
turned Kimi Code off, waits for you in the same way.

**Or use the login you have.** Kimi Code keeps its login and settings in one folder:
`KIMI_CODE_HOME` when your shell sets it, `~/.kimi-code` otherwise. With no Kimi Code account of
rlx's own, rlx runs its Kimi agents there, all on that one login and its quota:

```sh
kimi login                       # if you haven't signed in yet; --region mainland-cn for kimi.com
rlx agents connect kimi          # rlx's hooks, in that home's config.toml: a launch needs them
rlx accounts enable -3           # -3 is your own login: lets rlx pick it by itself
```

That folder stays yours. Besides the hooks, rlx adds three things to it. The first two hold for
the `kimi` you start yourself too:

- `cache_expiry_hint = false` in `tui.toml`, where you have set none. Without it Kimi Code can open a
  dialog over a message that comes after a long pause, and a message from rlx would wait behind it.
- An empty file, `.skip-migration-from-kimi-cli`, so that no agent stops at Kimi Code's offer to
  bring over an older kimi-cli's settings. Delete it when you want that offer; the next launch of an
  agent there makes it again.
- `.aisquare-kimi-profile.json`, the name and plan that Kimi gives for your login, which rlx shows
  in your list of accounts. Your login itself is not in it.

`rlx agents disconnect kimi` takes all three out again. Where your login is still in rlx's list of
accounts, rlx makes the last one again when it next reads its usage.

**3. Check it, and start an agent:**

```sh
rlx doctor                       # kimi-version: the release, and whether it is new enough
rlx fleet spawn coder --agent kimi --task <n>
```

On WSL, `kimi login` can fail with "OAuth request to https://auth.kimi.ai/api/oauth/token failed:
fetch failed:". WSL has no IPv6 route, and Node gives up when its IPv4 try is slow. Run it again.
If it keeps failing, make Node use IPv4 only:

```sh
NODE_OPTIONS="--dns-result-order=ipv4first --no-network-family-autoselection" kimi login --region global
```

## On a Kimi Business seat

A Kimi Code sign-in is for one **workspace**: your personal one, or a Kimi Business workspace
your account is a member of. A login on the wrong one looks exactly like a seat without Kimi
Code: Kimi names its plan Free, reports no usage, and answers every prompt with a 403, "Your
current subscription does not have access to Kimi Code right now". A fresh sign-in may land in
your personal workspace, so look after each one.

1. **Sign in** with the Kimi account the seat is for, in an account rlx keeps or in
   Kimi Code's own home:

   ```sh
   rlx accounts add --agent kimi        # an account of its own: `kimi login` runs in it
   kimi login                           # or your own home: KIMI_CODE_HOME, else ~/.kimi-code
   ```

2. **See which workspace and plan the login is on.** `rlx accounts list` shows it in the plan
   column (`Kimi Ultra · Acme Studio`, or `Kimi Free · Personal`), the Accounts page shows
   the workspace under the plan, and `rlx accounts workspace <slot> --list` lists every
   workspace the login can switch to (`●` marks the one it is on). `<slot>` is the login's
   number in `rlx accounts list`. Your own home is `-3` there, once `rlx agents connect kimi`
   has connected it.

   A list with no Business line means Kimi lists no Business workspace for this login: the
   workspace's admin hasn't invited this Kimi account, or you signed in with another one. If
   it says the login is on "a workspace rlx could not read" and lists nothing, rlx's own read
   of `/workspaces` failed. That says nothing about your seat, and step 3 still works: Kimi
   Code's `/workspace` reads the list itself.

3. **Switch it if it's on the wrong one**, with Kimi Code's own `/workspace`:

   ```sh
   rlx accounts workspace <slot>
   ```

   rlx opens Kimi Code in that login's home (`-3` for your own) and says the step: type
   `/workspace`, pick your Business workspace, then leave with `/exit`. rlx then reads the
   workspace and plan again and says what they are now. rlx never switches a login itself. The
   switch exchanges the login's token at Kimi's sign-in service, and only Kimi Code does
   that.

4. **Enable the account** for automatic choice when you want agents to land on it without naming
   it: `rlx accounts enable <slot>`.

**How rlx tells a login has no Kimi Code.** Either Kimi refused one of its sessions in those
words, or the login is on its personal workspace and Kimi names its plan Free. Then
`rlx accounts list`, `rlx accounts usage`, the Accounts page and `rlx doctor` (a
`kimi-account-<slot>-plan` warning) say "no Kimi Code" with the fix. The fix is the switch
when the login lists a Business workspace it isn't on. Otherwise it is the plan: ask the
Business workspace's admin for a seat that includes Kimi Code, or move a personal account to a
plan that includes it. An agent that hit this is shown as "has no Kimi Code", not as a failed
turn to retry. No automatic choice takes the login until it is switched, signed in again,
Kimi reports usage for it, or a turn ends on it. So once the admin has added Kimi Code to
the seat, open the login with `rlx accounts run <slot>` and send one prompt. On a Business
workspace, Kimi's plan name alone decides
nothing: Free there is not proven to mean the seat lacks Kimi Code, so only Kimi's refusal
of a session counts.

rlx reads three things for a Kimi Code login, with your login's token and rlx's own
User-Agent: `/me` (the name and plan it shows), `/workspaces` (the workspace names, never
their ids) and `/usages`. It never calls Kimi's sign-in or token endpoints, and never sends
Kimi Code's client id or identity headers.

### A one-minute live check

On a machine with Kimi Code and a Business seat. Keep the output to yourself: it names
your account and your workspace.

```sh
rlx accounts add --agent kimi              # 1. sign in with the account the seat is for
rlx accounts workspace <slot> --list       # 2. which workspace the login is on
rlx accounts workspace <slot>              # 3. only if 2 has no ● on it: /workspace, pick it, /exit
rlx accounts run <slot> -p "Reply with OK" # 4. the check
```

What each step says:

- **2** prints `… is on <workspace> · plan <tier>`, then one row per workspace: `● <name> ·
  Business workspace` for the one the login is on, `○` for the others. No Business row means
  Kimi lists no Business workspace for this login (step 2 above says what that means). "a
  workspace rlx could not read" means rlx's own read failed, not that there's no seat: go
  on to 3.
- **3** opens Kimi Code. After `/exit`, rlx prints step 2's lines again. The `●` should now be on
  your Business workspace.
- **4** is the only step that proves the seat. A reply (`OK`) means the seat has Kimi Code.
  If it prints Kimi's 403, "does not have access to Kimi Code", while step 2 shows `●` on your
  Business workspace, the seat has no Kimi Code: ask the workspace's admin. `rlx accounts
  list` shows the plan column as `Kimi <tier> · <workspace>`. On a Business workspace neither the
  tier nor the usage columns tell you whether the seat has Kimi Code.

| What you see | What it means | What to do |
| --- | --- | --- |
| A reply | The seat works | Start agents on it |
| 403 "Your current subscription does not have access to Kimi Code right now" | The login's workspace has no Kimi Code | `/workspace`, and pick the Business workspace. If you're already in it, the seat has no Kimi Code: ask your Business admin. An account inside its Business workspace can still read plan Free |
| "No business workspaces available for this account." | The account belongs to no Business workspace | Ask your admin for an invitation, then sign in again |
| "You have been removed from Business Membership…" | The admin took the seat away | Ask your admin |
| "Not logged in to Kimi Code." | No login in this home | Sign in: `rlx accounts add --agent kimi`, or `kimi login` in your own home |
| *Upgrade Required* | Kimi's service wants a newer Kimi Code | Choose *Skip for this run*, or upgrade |

## Use it for agents

```sh
rlx fleet spawn coder --agent kimi --task <n>
rlx team bind coder --agent kimi        # every coder from now on
```

In the TUI, pick *Kimi Code* in the Spawn dialog's Agent field, or pick a Kimi Code account in
its Account field: that field lists every agent's accounts, each marked by its agent (⬢ for Kimi
Code), and the one you pick sets the Agent field. The Permission field then lists Kimi Code's own
modes for each rlx permission it can run, and hides Claude Code's *Permission mode*:

| rlx permission | Kimi Code mode |
| --- | --- |
| `full:never`, every role's default | Never Ask (`--auto`) |
| `read_only:never`, a reviewer's default | Read-only, Never Ask (`--auto`) |
| `workspace:auto`, `full:auto` | Ask When Needed (`--yolo`) |
| `read_only:auto` | Read-only, Ask When Needed (`--yolo`) |
| `workspace:ask`, `full:ask` | Always Ask |
| `read_only:ask` | Read-only, Always Ask |

**What a Kimi agent starts with.** Its kickoff is typed at its prompt, which a busy machine can
take a minute to draw: rlx waits for it, two minutes at the most. Where nothing says otherwise,
rlx starts a Kimi agent on K3.1 Pro (`--model kimi-code/k3.1-pro`) in Never Ask (`--auto`). Each
is a default only:

- The Spawn dialog's Model and Permission fields, `rlx fleet spawn --model` and
  `--permission-mode`, the spawn's own arguments after `--`, a role's
  `fleet.roles.<role>.agent_args.kimi` and `fleet.roles.<role>.permission`, and
  `[agents.models.kimi]` each win over it.
- Kimi Code takes no thinking effort at a launch. A model runs at its home's
  `[thinking] effort` in `config.toml`, and at the model's own default without one. K3.1
  Pro's own default is high. Kimi Code's own default model after a `kimi login`, K2.8
  Preview, thinks at max.
- A home whose `config.toml` doesn't list `kimi-code/k3.1-pro` starts on its own default
  model, and the spawn's receipt says so. Kimi Code lists the models of the account a home is
  signed in to, and refuses to run on one it doesn't list. A restart asks the home again, and
  so does a hand-over to another account on a quota: K3.1 Pro is rlx's default, never
  recorded as the agent's own choice, so each start is on it only where its home lists it.

**Read-only.** A reviewer's brief says never to change files, and rlx refuses the two tools
that write them. That is not a sandbox: a Kimi reviewer can still change files through its
shell, the same as a Claude Code reviewer, which is denied Edit and Write and keeps Bash.
Kimi Code's own read-only state is its Plan mode, and a plan there always waits for a person
to approve it ("Ready to build with this plan?"), in every permission mode. So rlx starts no
agent in Plan mode. It marks a read-only agent in its environment
(`AISQUARE_KIMI_READ_ONLY=1`), and its hook (below) refuses that agent's Write and Edit
tools, the two Plan mode refuses. The agent is told: *rlx started this agent read-only, so
its Write tool changes no file.* Its shell runs as its mode has it, as it does in Plan mode.

Kimi Code's Never Ask runs every command, inside the workspace or not, so there is no
`workspace:never`: `rlx fleet spawn coder --agent kimi --permission-mode workspace:never` is
refused, and the refusal says what to use instead (`workspace:auto`, or `full:never`). Kimi
Code starts in its home's `default_permission_mode` when no flag names a mode, so a launch
that should ask is refused while that setting is looser than asking. The refusal names the
file and the setting, and rlx doesn't change your home's settings itself.

**Usage and limits.** `rlx accounts list`, `rlx accounts usage` and the Accounts page show an
account's 5-hour and monthly windows, the name it signed in as and its plan. When an agent's
account reaches its quota, rlx moves the agent to another enabled Kimi Code account with room,
where it starts fresh with a hand-off brief, not in the same conversation. With no such account
left, it starts fresh on another agent's account that has room, unless you turned `[accounts]
cross_agent_handover` off; otherwise it waits for the quota to reset. `rlx fleet top` shows `plan`
as its cost: Kimi bills its tokens as part of the membership.

## What it asks you first

In the commands rlx can read (see [what gets past it](#what-gets-past-it)), a Kimi
Code agent asks a person before any of these in Always Ask and Ask When Needed (`--yolo`),
and is refused them in Never Ask (`--auto`), the mode it starts in, where nobody answers:

- a force push: `git push --force`, `-f`, `--force-with-lease`, `--mirror`, or a `+` refspec
  (`git push origin +main`); `gh repo sync --force`; `gh api -X PATCH` on a `git/refs/` path
  with `force`; GraphQL's `updateRef` with `force`;
- deleting a remote branch or tag: `git push --delete` (or `-d`), a `:` refspec
  (`git push origin :old`, `git push origin :refs/tags/v1`), `git push --prune`,
  `gh release delete --cleanup-tag`, `gh pr close --delete-branch` (or `-d`),
  `gh api -X DELETE` on a `git/refs/` path, or GraphQL's `deleteRef`;
- merging a pull request: `gh pr merge`, `gh api -X PUT` on a `pulls/<n>/merge` path, or
  GraphQL's `mergePullRequest`, `enablePullRequestAutoMerge` or `enqueuePullRequest`;
- deleting a whole repository: `gh repo delete`, `gh api -X DELETE repos/<owner>/<repo>`, or
  GraphQL's `deleteRepository`;
- merging branches on the remote through the API: a POST to `repos/<owner>/<repo>/merges`
  or `…/merge-upstream`, or GraphQL's `mergeBranch`;
- a command it can't read whole: a word that is `git` or `gh`, or a path that ends in one, with
  a `$VARIABLE` after it. rlx can't tell what the variable holds, so it asks about a harmless
  command too, such as `cp -r ~/.config/gh "$BACKUP"`. Written out, without the variable, it runs.

`git push`'s long options count however far they're abbreviated, as git takes them (`--del`,
`--mirr`), and `git-push` counts as `git push`. The API forms count through `curl`, `wget`,
`http` or `xh` to `api.github.com` (or a GitHub Enterprise `/api/v3/`) as well as `gh api`,
and GraphQL's at `graphql` or a URL that ends in `/graphql`.

**Why.** None of these can be undone from the agent's side: a force push or a deleted branch
drops other people's commits from the remote, and a merge ships the change. Claude Code
agents get these asks from Claude Code's own auto mode. Kimi Code's Ask When Needed decides
routine commands itself, and a `git push` is routine to it. Kimi Code's Never Ask asks
about nothing at all.

**How.** `rlx agents connect kimi`, and every launch, put two things in the home's
`config.toml`: a `PreToolUse` hook on Bash, Write and Edit
(`python -E -P -m aisquare hook kimi-asks`), and one `[[permission.rules]]` ask rule. Write
and Edit go through it for a read-only agent alone (above); a home connected by an earlier
rlx has the hook on Bash only, and its next launch adds the other two. The hook joins lines
continued with a backslash, drops comments as a shell would, splits each command into shell
words, and reads every command in it: after `&&`, `;`, pipes and new lines; inside `if`,
`while`, `until`, `for`, `case`, functions, `{ }` and `( )`; in `sh -c` and `bash -c`
(whatever options come before or after the `-c`) and other shells' `-c` (`zsh`, `ksh`,
`mksh`, `fish`, `csh`, `tcsh`, `nu`, `xonsh`), with options given together read as that
shell reads them (bash, sh and dash take a word for each `o`, zsh and ksh the rest of the
word, and another shell is read both ways); in `eval`, `trap`, `$(…)` and backquotes, inside
double quotes too; behind variable prefixes, wrappers such as `env`, `sudo`, `setsid` or
`flock`, the string `env -S` splits, `find -exec`, `script -c`, `su -c`, `npx -c`, `watch`,
`hyperfine`, `nix-shell --run`, and `git -C <dir>`; in what git runs for
`git submodule foreach`, `git rebase -x`, `git bisect run` and `git filter-branch`, and the
commands git's settings name (`GIT_SSH_COMMAND`, `GIT_EDITOR`, `GIT_PAGER` and the like, set
before a command or exported); in the command `ssh` runs on another machine and the one its
`ProxyCommand` runs here (and `scp`'s, `sftp`'s and `rsync -e`'s), and what `tmux` types into
a pane or runs; in PowerShell's `-Command` and cmd's `/c`; and behind
a launcher it has no list for, such as `uv run git push -f` or `poetry run`, from the `git`,
`gh` or `sh -c` among its words, with what a pipe or a here-document feeds the launcher
(`docker exec -i c sh`, `uv run python -`, and `ssh host python3 -`). It reads short options
given together (`curl -sX DELETE`), `$'…'` quoting and brace lists (`{a,b}`) as the shell
expands them. A program counts by its name in any case and at any path (`/usr/bin/GIT` runs
git on macOS), and a URL's host in any case. A here-document's body is taken out of its
command first, as a shell takes it, and read as a script of its own. It isn't a shell, so
where it can't know, it asks (see below). When it finds one of the commands above:

- In Always Ask or Ask When Needed, it puts a no-op line in front,
  `: rlx asks a person first, a force push &&`, and the ask rule makes Kimi Code show its
  own approval with the whole command. rlx shows the agent as needing you, and the command
  runs only on your yes.
- In Never Ask (`--auto`), Kimi Code would approve that ask itself, so the hook refuses the
  command. The agent is told it wasn't run: *rlx asks a person before a force push, and
  this Kimi Code session runs in Never Ask (--auto), where Kimi Code approves every ask
  itself and nobody answers.* To let it through, run it yourself, or start the agent in Ask
  When Needed or Always Ask.
- When rlx can't be sure which mode the session runs in (a session folder or journal it
  can't open, a line cut short, or a mode it doesn't know), or the ask rule isn't in
  `config.toml` (a `[permission]` that writes `rules = [...]` inline can't take it), the
  hook refuses too, and the reason names what's missing.
- Once a session has run in Never Ask, rlx reads it as Never Ask for the rest of that
  session, even after a switch back to asking, which rlx can't be sure Kimi Code made, and
  whatever another of the session's records says. Two records that give one agent two other
  modes leave its mode unknown, which is refused as above. Start a new session to be asked
  again.
- The no-op line works in bash and sh, which is where Kimi Code runs Bash commands: bash or
  `/bin/sh`, and Git Bash on Windows. If `KIMI_SHELL_PATH` points Kimi Code at another
  program on Windows, the hook refuses these commands instead.

A plain `git push`, `git push origin feature`, `gh pr view` and `gh pr create` run as
before. What it can't know is handled like the commands above, so it may ask about a
harmless command rather than let through one it can't read:

- a push word only the shell knows: `git push origin $BRANCH`, `git push "$@"`, or
  `git push origin "$(git branch --show-current)"`. This is by design: under Never Ask such a
  push is refused, and the agent is told to write the branch, or `HEAD`, instead;
- code only the shell has, where the text names `git push` or `gh pr merge`/`delete`/`api`:
  `$CMD`, `eval $CMD`, `bash -c "$CMD"`, `eval "$(printf …)"`, `source <(…)`, `bash <(…)`, a
  shell fed by `xargs`. A program at a path under a variable, such as `"$VENV/bin/python"`,
  counts as that program, as `./bin/python` would;
- `git $CMD` or `gh pr $ACTION`, `xargs` or `parallel` feeding `git` or `gh`, a GraphQL
  query read from a file, stdin, a variable or a command's output (a JSON body is read as
  GitHub decodes it, escapes and all), a `curl` config file (`-K`), and text it can't split
  into words that names `git` or `gh`, or an HTTP client beside GitHub's API or a write to a
  URL in a variable. An API path is read as GitHub routes it and curl sends it:
  percent-escapes decoded, `.` and `..` taken out, and `repositories/<id>` as the
  repository;
- a script fed to a shell or to another language on stdin (a pipe, a group a pipe feeds,
  `< <(…)`, `/dev/stdin`, behind a launcher or `ssh` too), a `git config` value or a
  `git clone -c` setting that runs a command, when the text names `git` and `push`, `gh` and
  a merge or delete, or a write to GitHub's API; a pipe counts what the command before it
  writes;
- a script run from a path in a variable, or from a file the same command writes (by a
  shell, `source`, its own path or another language), when the text of the commands that may
  write it names `git` and `push`, `gh` and a merge or delete, or a write to GitHub's API.
  `git` and `gh` commands are read as commands, so a plain push beside one, as in
  `bash "$DIR/check.sh" && git push origin main`, runs;
- a brace list in the words of a `git push`, a git setting or a `gh` command (outside the
  text of a field, a query, a body or a title), such as `git push origin {main,dev}`: read
  as the shell expands it, and asked about too;
- another language's code given on its command line or in a here-document, such as
  `python3 -c`, `perl -e`, `node -e`, `tsx -e`, `ruby -e` or `osascript -e`, and a command
  line given to a program that runs it in a language of its own (IPython, Julia, Expect,
  Vim, Emacs, a debugger, sqlite3's dot-commands that run one) or to a shell rlx reads only
  roughly (`csh`, `nu`, `xonsh`), when its text names `git` and `push`, `gh` and a merge or
  delete, or a write to GitHub's API (a method named `push`, as in JavaScript's
  `out.push(x)`, counts only beside a force or a delete); the same for a git setting given
  with `git -c` that runs a command;
- an API request whose method is a variable, such as `gh api -X "$METHOD"`, on a path some
  method rewrites or deletes;
- a `DELETE`, `PATCH`, `PUT` or `POST` (or a body) through `curl`, `wget` or `http` to a URL
  in a variable, such as `curl -X DELETE "$API/git/refs/heads/main"`, or through `curl` to a
  URL it expands itself (a `{…}` set or a `[…]` range, without `-g`). Under Never Ask the
  refusal says to write the URL out;
- a script nested more than six deep (`eval` in `eval` in …), whatever it holds; a command
  of more than 32,768 characters, which rlx doesn't read at all; and one that would take rlx
  more than a few seconds to read. The hook also refuses on its own 20 seconds after it
  starts, whatever it is doing, well before Kimi Code's 60-second limit, past which Kimi Code
  would run the command unasked. Under Never Ask the refusal says the command is too long
  and to run it as shorter commands;
- a setting that makes a later plain push rewrite or delete: an alias that pushes, a
  remote's push refspecs, or mirroring. That covers one set with `git -c`, in
  `GIT_CONFIG_PARAMETERS` or `GIT_CONFIG_KEY_<n>`, by `git config`, or by
  `git remote add --mirror`, a `gh alias set` whose alias would push, delete or merge, and
  `gh alias import`;
- shell syntax it doesn't follow (a here-document's body, a function that runs git by a
  variable) wrapped around a risky word anywhere in the text: `push` with a force, delete,
  mirror or prune flag, a `+`, `:` or `$` refspec, `pr merge`, `pr` with `--delete-branch`,
  `mergePullRequest`, `deleteRef`, `updateRef`, or `git/refs` beside `DELETE` or `PATCH`.
  So a commit message or a file written through a here-document is asked about when its
  text spells one of these out;
- a hook run that fails, when the command names `git` or `gh` at all or does any of the
  above, and a call the hook can't read. The hook refuses these itself, in every mode.

In Never Ask, the refusal of such a command tells the agent to write it plainly, and a plain
command that does none of the above runs unasked. In `kimi -p` runs, Kimi Code refuses every
ask itself, since nobody can approve one.

### What gets past it

It is a check, not a sandbox. It reads the commands the agent runs, not the files they run,
so some things still get past it: a push from inside a script the agent wrote, another
language's code that does not spell the command out, or that reaches the program through a
pipe or a file, an alias or a function set up by one command and used by the next (git's,
gh's or the shell's), a command another program runs from its own settings, its own files or
its input rather than from its words, a program it has no list for that runs a command line
it is given (or a program option that hands its results to another program), output written
into a command the shell starts for it, the words of a command that come after a process
substitution in it, quoting nested inside a variable's default value, a request to GitHub's
API through a client it doesn't know, or an agent that edits its own session's records other
than by adding to them. So keep branch protection on the branches that matter.

The hook uses only the standard library and runs before rlx's command line loads, because
Kimi Code lets a hook that times out through. `rlx agents disconnect kimi` takes out the hook
and the rule together, and the settings rlx's launches wrote in `config.toml` and `tui.toml`
where you had set none: each such line is marked as rlx's, and one you changed is kept. Your
own files keep their line endings, and a file rlx made (`config.toml` when connect made it,
`tui.toml` and the migration marker when a launch did) is removed once nothing else is in it.

## What rlx does differently for it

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
- **Its suggestions.** Since 2.12.0 Kimi Code suggests your next prompt, faint, in its empty input
  box, and asks the model for one after every turn. In the accounts you add in rlx, rlx turns that
  off, because nobody sits there to take it: it writes `prompt_prediction = { enabled = false }` into
  the account's `config.toml`. To have the suggestions, change that line to `true` and take rlx's
  comment off its end, as the line is then yours and stays. Don't add a `[prompt_prediction]`
  section, which the file may not hold twice. In your own `~/.kimi-code` rlx leaves the suggestions
  as they are. It never takes one for something you typed.
- **Kimi's own instructions.** From 2.12.0 on, where you signed in with a Kimi account, Kimi's server
  may send instructions for the model that take the place of the ones built into Kimi Code. rlx
  leaves that as it is. To turn it off, put `cloud_instructions = false` at the top of the account's
  `config.toml`, above its first `[section]`: Kimi Code then doesn't ask for them.
- **Its credentials.** Kimi Code passes its whole environment on to every Bash command, MCP
  server and hook it starts. So every session rlx starts on Kimi Code leaves out the Kimi keys
  it reads from the environment: `rlx launch` and the fleet, `rlx accounts run`, and a slot's
  sign-in. That's `KIMI_WEB_SEARCH_API_KEY`, `KIMI_WEB_FETCH_API_KEY`, `KIMI_API_KEY`, and
  the env-defined model whole, every `KIMI_MODEL_*` variable. They go together because
  `KIMI_MODEL_NAME` without its `KIMI_MODEL_API_KEY` would still be Kimi Code's default model
  and fail every turn. It holds whether your shell exported them or a role binding sets them,
  and rlx says which it left out and that the agent runs on its home's own model. To run a
  model of your own, put it in the home's `config.toml` (`[providers.…]`, `[models.…]`,
  `default_model`). A file isn't handed to every command the way the environment is. The
  agent runs on its home's own sign-in, which stays on disk and never goes into the
  environment.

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

## Claude Code on a Kimi key, if you already have one

Up to 0.10.7, rlx could also add a Claude Code account whose model is Kimi's, from a Kimi Code
Console key. It no longer offers that: add a Kimi Code account instead. `rlx accounts add --kimi`
says so.

An account you have stays as it is. It is listed as *Claude Code on Kimi*, so that you can tell it
from Kimi Code. It is picked, run and resumed as before, you can replace its key, and you can remove
it. The agent is Claude Code: the board, the hooks, tasks, `fleet tell`, `stop`, `restart` and the
TUI work on it as they do on any account. Its requests go to Kimi's Anthropic-compatible endpoint,
signed with your key, and draw on your Kimi membership's quota instead of an Anthropic plan.

For work nobody watches, Kimi Code suits better. Claude Code's auto mode can't run on a Kimi
account ([below](#permissions-on-a-kimi-account)), so a shell command that your allow rules don't
cover waits for a person. Kimi Code's *Never Ask* mode decides every edit and command itself.

### Replace its key

Make a key in the Kimi Code Console (kimi.ai/code/console, or kimi.com/code/console in
mainland China). The console shows it once. Then name the account's slot:

```sh
rlx accounts add --kimi --slot <slot>
```

rlx asks for the key with hidden input, checks it with Kimi, and puts it in the account. Nothing is
changed until Kimi takes the key (see [Troubleshooting](#troubleshooting)). The check doesn't send a
prompt, so a key whose plan lacks Kimi Code can still be taken. If Kimi says so in its answer to the
check, nothing is changed. In the TUI, *Replace key* on the account's row does the same; it stays in
view when Kimi refused the key or the account has none.

- `--key-file PATH` reads the key from a file instead (`--key-file -` reads stdin).
- The account keeps its model, and rlx tries its region first. `--region global` or
  `--region china` names another.
- `--model 'k3.1-pro[1m]'` pins the model with a 1M-token context, which needs the Pro plan or
  higher; `--model k3.1-pro` the one with 256K.
- Keys from the pay-as-you-go Kimi Open Platform (`api.moonshot.ai`) don't work here.

The key is kept in one place: a file only you can read, inside the slot. Claude Code reads
it from there through its `apiKeyHelper` setting. It isn't in `settings.json`, the
environment rlx builds, the board or any log.

Check it:

```sh
rlx accounts list            # its row: Claude Code on Kimi, with its region and model
rlx doctor --live            # its row: the key file, Kimi's endpoint, the key, the model
rlx accounts run <slot>      # Claude Code on the slot; /status shows Kimi's base URL
```

`rlx doctor` without `--live` checks only the key file, and says the rest is `--live`'s. Its
`anthropic routing` row names the slot's base URL as Kimi's, not as a gateway of yours:
`Kimi · global (kimi.ai) for account 2: https://api.kimi.ai/coding/ in
…/accounts/claude/2/settings.json (the slot's own endpoint)`. A Kimi URL anywhere else, such
as the environment of a shell a Kimi session started, reads `(Kimi's endpoint)`, with no
account.

### Use the account for agents

An account you never enabled stays out of automatic selection, so nothing moves onto your Kimi
quota until you say so: `rlx accounts list` marks it `(auto off)` and names the command (`--json`
gives it as the account's `provider.enable`). An agent runs on it only when you name it:

```sh
rlx fleet spawn coder --account <slot> --task <n>
rlx launch coder --account <slot>
rlx team bind coder --account <slot>    # every coder from now on
```

The TUI's Spawn dialog lists the account too. A launch that would have to pick an account
by itself, while only a Kimi account that isn't opted in could run it, stops and says how to
name it or opt it in. To let rlx pick it like any other account:

```sh
rlx accounts enable <slot>   # "… is enabled — it runs on Kimi, and is now in automatic selection"
```

Making it the machine's default (`rlx accounts default <slot>`) opts it in too, since the
default is what an automatic pick takes first. `rlx accounts disable <slot>` takes it out of
automatic selection again; naming it still works. On the Accounts page, *Enable* on its row
(in its ⋯ menu on a narrow terminal) opts it in.

### Usage, limits and cost

**Usage.** `rlx accounts usage` and the TUI's Accounts page read a Kimi account's quota from
Kimi's usage endpoint, in the columns every account has: *session* is the rolling 5-hour
window, *week* the weekly window on the legacy plans that have one (a dim — on the others),
and *month* the monthly quota, each with how much is used and when it resets. The *plan*
column names its membership tier, which rlx reads from Kimi once a day; until then it reads
"Kimi". If Kimi has no figures for the key, the account reads "Kimi's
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

### Moving an agent between accounts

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

### Permissions on a Kimi account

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

- **rlx's board commands.** rlx writes allow rules for the commands an agent uses to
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
  into the account's own: when its key is replaced, at `rlx accounts settings --sync`, and at
  each launch while `[accounts] share_settings` is on. The account's own rules stay as they are,
  and a rule it already has in one list is never added to another. A rule a merge added that your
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

### What else stands aside on a Kimi account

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

### Credentials stay with their provider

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

### Output you can ignore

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

### Troubleshooting

- **Kimi refused the key.** "Kimi refused the key" is followed by what Kimi said, and the fix
  depends on it. Nothing was changed. Only a 401, or a 403 carrying Kimi's own authentication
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
  key and answer its usage, and only refuse prompts. So the first sign may be a
  session where every prompt fails with this message. When Kimi
  gives this answer to one of rlx's own checks, rlx says "Kimi says the account's plan has
  no Kimi Code access" with Kimi's words:
  - when you replace the key, the account stays as it was;
  - otherwise, `rlx accounts usage` and `rlx doctor --live` say the same, and no automatic
    choice takes the account.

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
  against the account: automatic choice still takes it. When you replace the
  key, rlx says it could not be checked, with Kimi's words, and changes nothing.
- **An error from in front of Kimi.** A 403 from Kimi's edge (a Cloudflare block page) or from a
  company's proxy, or a 5xx, says nothing about your key, so rlx treats it as a reading it
  couldn't take. When you replace the key, it says "the key could not be checked with Kimi (…
  HTTP 403)", and the same with the reason when no answer comes (no connection, or none within 10
  seconds). On the account, usage shows the HTTP status from Kimi's usage endpoint, `doctor
  --live` says "nothing said of the key", and the next read tries again. If it persists, check
  your network, proxy or VPN.
- **The key isn't one key.** A key with spaces or line breaks inside is refused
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
- **A model is refused.** "slot N runs on Kimi (k3.1-pro): '…' is not a Kimi model"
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

### Remove it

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

It can't be added again: rlx offers Kimi Code instead. If you only want agents off it, disable it
(`rlx accounts disable <slot>`).

## Going back to an earlier rlx

- **0.10.6 and 0.10.7** offer Kimi Code only while it is turned on there (`rlx config set
  experimental.kimi true`). With that off, your Kimi Code accounts are out of sight, not gone. rlx
  0.10.8 leaves that setting in your config as it was. It reads it for one thing: an account that
  you enabled in 0.10.6 or 0.10.7 is still picked by itself only where the setting is `true`. Once
  you enable the account in 0.10.8, the setting no longer matters.
  With Kimi Code 2.12.0 or newer, both take its suggestion of your next prompt for something you
  typed. A message to an agent that shows one becomes a note on the board and does not wake it. Press
  Enter in its window, which only clears the suggestion, and send the message again. An account you
  added in rlx has the suggestions off there too, once 0.10.8 has started an agent on it.
- **0.10.5 and older** don't know Kimi Code. Run `rlx agents disconnect kimi` before you go back:
  rlx's check stays in Kimi Code's own config otherwise, and with no rlx that knows it, Kimi Code
  refuses every Bash, Write and Edit call, in the sessions you start yourself too. If you already
  went back, install 0.10.6 or newer again, disconnect, and then go back. Your Kimi Code accounts
  are out of sight there too.
- **0.10.2.1 and older** don't know a Claude Code account on a Kimi key either. They read one as
  signed out, but still launch it when something names it, and then your shell's Anthropic
  credentials may go to Kimi. Before you go back that far, make sure that no role binding, default
  or restart names it.
