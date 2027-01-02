# rlx's home: where it is and how it is laid out

rlx keeps its configuration and state in one folder, its home. Since 0.10.2 the home is
`~/.rlx`. A home from before 0.10.2 (`~/.aisquare`) keeps working where it is and in its own
layout, until you move it ([Moving a home from before 0.10.2](#moving-a-home-from-before-0102)).

## The layout

```text
~/.rlx/
  config.toml               the configuration (rlx config, Settings)
  state.json                small runtime state: the switches, the pinned project, the theme
  star.json                 whether rlx asked for a GitHub star, and when it may ask again
  trust-shown.json          the projects whose code you let an agent run that rlx has told you of
  agents.json               the agents rlx found and connected
  rlx.db                    the store: projects, groups, fleet rows, boards, tasks, notes, memory
  accounts/
    claude/<slot>/          one Claude Code login per managed account (its CLAUDE_CONFIG_DIR)
    codex/<slot>/           one Codex login per managed account (its CODEX_HOME)
    aisquare/credentials    the AISquare sign-in's credentials
  projects/<project-id>/    a project's own files: its manager's state (manager/state.md),
                            its code index (code/), its explainability key
  fleet/
    tmux.conf               the options the fleet's tmux server starts with
    launch-seals/           one launch record per agent: where the fleet may act for it
  run/
    instances/              the rlx instances running on this home
    locks/                  locks held while one process does a thing (a sweep, a shipment)
  remote/                   Remote: remote.json, its audit log, the phones' push keys, the page
  watch/                    what the watcher keeps
  logs/
  cache/                    regenerable: each account's scratch, the usage readings' cache
  tmp/<key>/                each agent's own TMPDIR, removed when the agent ends
```

`place.json` at the top says which home it is, once the home has been in a folder of your choice.

Some folders are the same in both layouts and not listed above: `briefs/`, `reports/`,
`captain/`, `personas/`, `explainability/`, `launchers/`, `handoffs/`, `screenshots/`, `share/`
(Your week's: when rlx may point it out, and what an agent of yours made for it). The plain
Claude Code login stays in `~/.claude`, and the plain Codex login in `~/.codex`. rlx never moves
either.

## Projects, managers and agents

The hierarchy lives in the store, not in folders:

- a **group** holds projects (`project_group`);
- a **project** has a board: its tasks, notes and sessions;
- a project's **fleet** is its agent rows: the **manager** and the coders, testers and reviewers
  it runs, each with its label, role, account and session.

Folders hold only what has to be a file:

- account homes (`accounts/`);
- launch seals (`fleet/launch-seals/`);
- a project's manager state and code index (`projects/<project-id>/`);
- logs and sockets.

An agent's worktree is in its project's repository, never under the home.

## Where the home is

The first of these that applies:

1. `$RLX_HOME`, if it is set.
2. `$AISQUARE_HOME`, if it is set. This is the name from before 0.10.2, still honoured.
3. `~/.rlx`, if it exists.
4. `~/.aisquare`, if it exists: a home from before 0.10.2.
5. `~/.rlx`, for a new user. rlx makes it, laid out as above, the first time it needs it. It
   never makes `~/.aisquare`.

When both variables are set, `RLX_HOME` wins. rlx hands the home to every agent it starts, by
both names.

## A named home shares the plain logins (a known limit in 0.10.2)

A home that `RLX_HOME` or `AISQUARE_HOME` names, anywhere other than `~/.rlx` or `~/.aisquare`, is
a **named home**. It has its own store, its own settings and its own added accounts
(`accounts/claude/<slot>/`, `accounts/codex/<slot>/`). It does not have plain logins of its own:

- The plain Claude Code account is `~/.claude`, and the plain Codex account is `~/.codex`,
  whichever home rlx runs on. Only `CLAUDE_CONFIG_DIR` or `CODEX_HOME` points them elsewhere.
- So in a named home, *Log in* on the plain account (the Accounts page) and *Sign in* (Welcome)
  sign Claude Code or Codex in for the whole computer. The login is shared with your other rlx
  homes, and with every plain `claude` or `codex` you start. Both buttons say so there.
- To give a named home logins of its own, set `CLAUDE_CONFIG_DIR` and `CODEX_HOME` to folders of
  its own before you start rlx. Or add accounts to it (`rlx accounts add`, or the ▾
  beside + Add on the Accounts page) and use those.

A named home never connects another home's folder. Since 0.10.2, the Doctor, Welcome and the
Accounts page leave a Claude Code or Codex folder alone when it belongs to another home: the
default home lists it as connected, or its rlx hooks run another install of rlx and this home
never connected it. The Doctor says whose it is and offers to add an account instead. To connect
it anyway, run `rlx agents connect <agent> --config-dir <folder> --take-over`. The folder's rlx
hooks then run this install in every session started there, including the other home's.

## How a home is laid out

The variable says **where** the home is. The folder says **how** it is laid out:

- A home a variable names is in the new layout if it has `rlx.db` at its top.
- It is in the old layout if it has any of the old layout's own names there: `context.db`,
  `launch-seals/`, `instances/`, `log/`, `fleet-tmux.conf`, `remote.json`, `credentials`, or an
  agent's accounts folder (`claude-accounts/`, `codex-accounts/`). A home whose store was moved
  aside is still read as old.
- A home with neither, an empty or new folder, gets the new layout.
- `~/.aisquare`, when there is no `~/.rlx`, is in the old layout.

So an rlx and every agent it starts read one home the same way, whichever name they were handed
it by.

The old layout keeps everything at the top of the home:

| | Old layout | New layout |
|---|---|---|
| The store | `context.db` | `rlx.db` |
| Logs | `log/` | `logs/` |
| Claude Code accounts | `claude-accounts/<slot>/` | `accounts/claude/<slot>/` |
| Codex accounts | `codex-accounts/<slot>/` | `accounts/codex/<slot>/` |
| AISquare sign-in | `credentials` | `accounts/aisquare/credentials` |
| Launch seals | `launch-seals/` | `fleet/launch-seals/` |
| The fleet's tmux options | `fleet-tmux.conf` | `fleet/tmux.conf` |
| Running instances | `instances/` | `run/instances/` |
| Locks | `usage-sweep.lock`, `usage-share.lock`, `active-ping.lock`, `quit-choices.lock`, `one-model.lock` | `run/locks/` |
| Remote | `remote.json`, `remote-audit.log`, `remote-dist/`, `remote-needs.json`, `remote-push.json`, `ngrok-authtoken`, `remote-ngrok-v*.yml` | `remote/remote.json`, `remote/audit.log`, `remote/dist/`, `remote/needs.json`, `remote/push.json`, `remote/ngrok-authtoken`, `remote/remote-ngrok-v*.yml` |

Everything else has the same name in both.

## A home on another disk

rlx's home can grow to many gigabytes, so it can live in a folder of your choice, on another
disk too. `~/.rlx` then is a link that leads there. Every path rlx and your agents use stays
spelled `~/.rlx/…`, and no setting holds the place.

On a machine rlx has never set up, the installer asks once: *Where should rlx keep its files?*
Enter keeps `~/.rlx`. In a script, name the folder: `… | sh -s -- --home /Volumes/SSD`. Without a
terminal, with `--yes`, and where `RLX_HOME` or `AISQUARE_HOME` is set, nothing is asked. Installed
another way (uv, pipx, Homebrew), run `rlx move-home --to /Volumes/SSD` before the first start.

rlx always makes a folder of its own, `rlx-home`, in the one you name. It tries the disk first,
and says in one sentence why a folder will not do:

- the disk cannot keep files private, or lacks links, sockets or locks: exFAT and FAT disks. Use
  one formatted as APFS on a Mac, as ext4 on Linux;
- there is less than 1 GB free;
- the folder is on another computer, in a git repository, or copied by a cloud service (iCloud,
  Dropbox, OneDrive, Google Drive);
- an `rlx-home` folder there has something in it already;
- the folder is in an older copy of rlx's files, or among rlx's files themselves.

Whoever holds the disk can read the sign-ins on it, so encrypt it. macOS often sets a disk up so
that every user of the Mac can read everything on it, encrypted or not. rlx says so before you say
yes. To change that, select the disk in Finder, choose File ▸ Get Info and untick *Ignore ownership
on this volume*. The small file
`~/.rlx-place.json` says which folder the link leads to and which home was there. On Windows rlx
cannot do this yet.

### Moving it later, and back

Settings ▸ App settings ▸ User preferences ▸ Disk shows where rlx's files are and how much room is
left there. *Change…* moves them. In a terminal it is `rlx move-home --to /Volumes/SSD`, and
`--dry-run` says what it would take. `~/.rlx` as the folder brings them back. Where `RLX_HOME` or
`AISQUARE_HOME` names the home, the row says so, and you change the place there.

Before anything happens rlx says how much it copies, how long that may take at the speed of that
disk, and what it pauses. It offers to free first what `rlx tidy` would free, large scratch folders
of sessions that are over included: `rlx tidy --dry-run` lists it. Then:

1. it copies everything while your agents go on working. This is the long part. Ctrl-C stops it, and
   nothing has changed;
2. it pauses your agents, the watcher and the service, as the move of an old home does
   ([below](#what-runs-on-the-home-is-paused)), and copies what has changed since;
3. it makes `~/.rlx` lead to the new folder, in one step, and resumes everything.

The files as they were stay where they were: beside `~/.rlx` as `~/.rlx-before-<date>`, or on the
other disk as `rlx-home-before-<date>`. rlx does not use that folder any more and never deletes it by
itself. Once all is well, *Delete…* in the same place in Settings deletes it, unless something was
written to it since or another home of rlx's is in it: then it stays, and rlx says why. To have your
files in your own folder again, name `~/.rlx`, not the older folder. Programs rlx does not
know of that still have the old files open are not stopped: what they write to the old store is
refused, and a file they change in the last moment comes along.

If rlx or the computer stops in the middle, your files are whole in one of the two places, and
`~/.rlx` leads to them. The next start says **Resume your agents** where some were paused;
`rlx move-home` does the same. So it is too when the disk is taken out just as `~/.rlx` was led to it:
nothing is lost, and `rlx move-home` finishes it once the disk is back.

A move that stopped right before its last step can leave a whole copy, as `rlx-home` on the disk or
`.rlx-home-part-…` beside `~/.rlx`. rlx cannot know later that you never used it, so it keeps it and
names it. Delete it yourself if you do not need it.

A git worktree that an agent made inside rlx's own folder while it was on another disk is known to
its repository by that disk's path. After a move, run `git worktree repair <folder>` in that
repository if git calls it missing.

### When the disk is not connected

rlx makes no new files then, and starts nothing. Each command says where the files are, hooks of
running agents do nothing, and the service, the watcher and the app wait and go on by themselves once
the disk is back. What agents write on their board until then is not kept.

Quit rlx and stop its agents before you take the disk out. A program that reads its store at the
moment the disk goes is ended by the system, rlx too. Nothing that was saved is lost by that.

If the disk does not come back, the app's page offers two ways on:

- *Use those of 2027-01-01…*, while a `~/.rlx-before-2027-01-01` is there: rlx goes on from the files
  as they were that day;
- *Start empty…*: a new, empty rlx. It asks you to type `start empty`, and you sign in to your
  accounts again.

Agents that ran when the disk went keep running, in windows that the files you go on from know nothing
of. rlx starts none of them a second time, and a new agent takes none of their names. Doctor names
each one and the way on, also one that was made after these files were last used. In the
app that is Restart, which closes that window and starts the agent here, with its tasks. In a terminal
it is `rlx fleet stop` and then `rlx fleet restart`: a stop puts its tasks back on the board.
The agent goes on from its conversation as these files have it, which is how it was when they were
last used. What was said since may be only in that window: let it write down first what you still need.

Neither touches the disk. To go back to what is on it later, quit rlx and stop its agents, put the
`~/.rlx` you have then aside under another name, and run `rlx move-home --to` with that disk. An agent
that still runs then is not started a second time either.

rlx uses only the files that were there. Another rlx's folder, an older copy, or a copy of the disk is
never taken without a word: it says what is different, and asks where that may be right.

`rlx uninstall --purge` deletes the folder `~/.rlx` leads to and the link, and nothing beside them. It
names the older folders, which stay. With the disk away it deletes only the link, and says so.

Before you go back to 0.10.7, bring your files home with `rlx move-home --to ~/.rlx`, or keep the
disk connected: with it out, 0.10.7 shows no projects and says that `~/.rlx` is in the way. Never
delete `~/.rlx` then. Nothing is lost, and everything is there again once the disk is connected.

### Trying it with your own disk (a Mac, two minutes)

macOS asks once whether a program may read a removable disk, and rlx's service runs without a
window, so look at this once with the disk you mean to use:

1. In Settings, *Change…* to a folder on the disk. Once rlx is open again, the same row shows that
   folder.
2. If macOS asks whether rlx, your terminal or Python may use files on a removable volume, allow it.
3. Run `rlx service status`: it runs. Run `rlx doctor`: nothing about the home is red.
4. Log out and in again, with the disk connected, and run `rlx service status` once more.

If macOS refused the service, rlx says *this computer does not let rlx read them* and names the
setting: System Settings ▸ Privacy & Security ▸ Files and Folders, under Removable Volumes. It does not
say that the disk is not connected. Allow it there. If the service still does not run, log out and in
once.

## Moving a home from before 0.10.2

An old home works where it is and as it is, and rlx does not ask you to move it. To move it,
run `rlx move-home`: `~/.aisquare` becomes `~/.rlx` in the new layout, and a home `RLX_HOME` or
`AISQUARE_HOME` names is laid out anew where it is. Nothing else moves a home: no update, no other
command, no hook and no start of rlx does.

Up to 0.10.7 an update moved it too, and the app offered **Move rlx's home** at every start. An
upgrade is run by the release you upgrade from, so the one from 0.10.2 to 0.10.7 up to this
release still says that it moves an old home, and moves it.

A variable that names `~/.aisquare` itself (`RLX_HOME` or `AISQUARE_HOME`; every window the fleet
opens has both) still means the default home: it moves to `~/.rlx` and is linked, as without the
variable. After the move, a variable that still names `~/.aisquare` (a shell's startup file, a
shell started from a fleet window) means `~/.rlx`, with every account's folder spelled from it,
so each account reads signed in. It does so by any spelling of `~/.aisquare`: a link to it, a
trailing slash, or resolved. Such a variable is read in every way as no variable: on a machine
with no home yet rlx makes `~/.rlx`, and a `~/.aisquare` left as a link to nothing is passed by.

Doctor's `home-layout` row says that a home is laid out as before 0.10.2, as a plain fact. A move
that began and did not end is another matter. `rlx move-home` finishes one that stopped part-way,
or puts it back with `--rollback`, and `rlx upgrade` finishes it too. When the move was made, but
stopped before it resumed the agents it had paused, the ⬆ row under Settings offers **Resume your
agents**, and Doctor says it.

### What runs on the home is paused

At a terminal `rlx move-home` says what runs on the home and asks. With your yes, or with `--yes`,
it pauses it, moves the home and resumes it. It pauses the agents of every project, the watcher,
Remote and the rlx service. It asks other open rlx windows to quit, and ends the agents you started in a terminal with
`rlx launch`, `rlx accounts run` or `rlx team spawn --exec`: rlx cannot resume those, and says so
before it asks.

What it cannot pause it names, and then it refuses before it has paused anything:

- an older rlx, or one it cannot read, that runs on the home;
- a window on rlx's tmux server, or on a server a launch record names, that is no agent's;
- Remote, served from a terminal.

Close them, then run `rlx move-home` again.

Some agents leave no record, so the move cannot see them: stop them first. On Windows,
`rlx accounts run` and `rlx team spawn --exec` start the agent and leave no record. An agent
started by rlx 0.10.1, by any of the three commands, left none either.

The rlx service (`rlx service`, [service.md](service.md)) is not in that list: the move stops it
first and starts it again afterwards, on the home where it then is. A service that does not stop
refuses the move.

Only one move of a home runs at a time, and a drop of its cache counts as one. While it runs,
the move holds a lock file beside the home, in the folder that holds it, outside the folders the
move renames: `~/.rlx-home-move-<digest>.lock` for `~/.aisquare`. The file is removed when the
move ends. A move that was killed leaves its lock file, and the next run takes it and removes it.
If rlx can't make that file, because the folder that holds a home named by a variable isn't
yours to write, the move refuses and names the file.

### What it does

Each step is written down first in a journal, `backups/home-migration/journal.json` in the home,
so a crash at any step is finished by the next run:

1. **The store is backed up**, by SQLite's own backup, to `backups/home-migration/context.db`. It
   stays there until the next release, then you can delete it.
2. **Each Claude Code login is copied in the Keychain** (macOS). Claude Code names a managed
   account's Keychain item after its folder, and the folder moves. So rlx copies each item to the
   name its new folder gives, as Claude Code writes one, and reads the copy back with Claude
   Code's own lookup. The secret goes to `security` on its input, never on a command line.
   `security` reads one line of input at most 4,096 bytes long, so a login over about 1,990
   bytes (a Claude Code login with several MCP sign-ins can be) is not copied. That account is
   pinned instead: its marker records the folder its old item is named by, and every launch on
   it sets `CLAUDE_SECURESTORAGE_CONFIG_DIR` to it, so Claude Code and rlx keep reading the old
   item. Its old item is not deleted.
3. **The folders are renamed** to their new places (the table above), on the same disk: a rename,
   never a copy. The store goes last in a named home. In the default home, `~/.aisquare` is then
   renamed to `~/.rlx`.
4. **Stored paths are rewritten**: the store's (projects, fleet rows, sessions, accounts, briefs,
   settings), `agents.json`, `state.json`, `config.toml` and `remote.json`. Each launch record is
   re-issued by the fleet's own seal code with its paths moved. A path outside the home is never
   changed.
5. **The move is checked**: every fleet agent that could be restarted from its launch record
   before can still be, by the same check a restart passes, and every account signed in before is
   signed in now. If not, the whole move is rolled back.
6. **Hooks are written again** in each managed account, for its new folder (Codex's trust of them
   included).
7. **`~/.aisquare` is left as a link to `~/.rlx`** until the next release, so an old reference (a
   running agent's environment, a shell snapshot, a script) still finds the home. On Windows it is
   a junction. If neither can be made, the move says so.
8. **The old Keychain items are deleted.**

Before step 8, the move can be rolled back whole: the link removed, each rewritten file put back,
the store restored from its backup, each rename reversed, and the Keychain copies deleted. A
failure at any of those steps does this by itself. After a crash, `rlx move-home --rollback`
does it. The roll-back is written down as it goes, so a crash during it is finished by the next
run. From step 8 on, the move can only be finished.

The cache moves with the home, as a rename costs nothing. After the move, `rlx upgrade` at a
terminal offers to drop it, saying its size; off a terminal it says how. `rlx move-home
--drop-cache` drops it, after the move as well: rlx makes it again as it needs it. The cache holds
each account's scratch (a live session's files, a background task's output), so it is dropped
only while nothing runs on the home, the rlx service stopped and started again around it.
Otherwise it is refused, naming what runs.

`asq-statusline`, which Claude Code runs to draw its status line, is not a command of rlx's. It
may write a file under `cache/statusline/` while a move is unfinished, which is harmless:
`cache/` has that name in both layouts. If something makes `~/.aisquare` again before the move
links it, what was made is kept beside it (`~/.aisquare-made-during-the-move-<when>`), and the
link is made.

While a move is unfinished (a crash stopped it), no other rlx command runs: each says how to
finish it (`rlx move-home`) or put the home back (`rlx move-home --rollback`). A help page and
`rlx uninstall --dry-run` still answer, and an agent's hook does nothing meanwhile. A journal
this rlx cannot read, or a newer release's, is refused the same way by every command and by the
move: finish that move with the release that began it, or check the home and move the journal
aside. A journal this rlx cannot read includes one that cannot be opened, one whose bytes are
not UTF-8, and one too deeply nested to parse. Otherwise a command would make a new, empty
store where the old one was, and the move could not be finished.

### A journal rlx cannot read

The move writes its journal (`backups/home-migration/journal.json`) twice: the journal itself,
then a copy beside it (`journal-copy.json`). When the journal cannot be read and its copy can,
nothing is lost. Every command says the move is part-way, and `rlx move-home` finishes it from
the copy, writing the journal whole again. Something at either place that is not a file (a
folder, a link) is renamed aside first, as `journal.json.unreadable-<when>`, and kept. A copy a
newer rlx wrote is that release's move: finish it, or roll it back, with that release.

When neither can be read, rlx cannot tell from them how far the move got. Every command stops,
names the file, and says what the home itself shows:

- **Nothing moved yet:** no name is in the new layout's places (the table above), and there is
  no `accounts/`, `logs/` or `remote/` at the home's top. Move the journal aside, and rlx runs
  again; `rlx upgrade` then moves the home from the start.
- **Part-way:** names in both layouts' places. A move renames one name at a time, so this is a
  move stopped in the middle. Do not move the journal aside: rlx would then read a home with
  some of its folders gone (an account's logins among them), and no later move could finish
  it. Leave the home as it is. The journal's folder holds the store as it was before the move
  (`context.db`).
- **Moved:** every name in its new place, though a step after the renames (the paths stored in
  the home, the hooks, the link from `~/.aisquare`) may be left. Leave it as it is too.

In those last two cases rlx cannot finish the move or put it back by itself. Report it at
[issues](https://github.com/AISquare-Studio/rlx/issues), with what the home's top holds; the
home itself is not changed meanwhile.

If this user may not read the journal (its permissions changed), rlx says so: make the file and
its folders readable again, and rlx takes the move up from it.

An install rlx does not upgrade itself (Homebrew, pipx) has its home moved by `rlx upgrade`
too, which then says how that install upgrades.

### What it leaves

- **Notes, task text and other prose** that mention the old home keep their text. The move counts
  them, and the link keeps those paths working until the next release.
- **Claude Code's shell snapshots** in each account keep the old home's path. They work through
  the link, and Claude Code writes new ones.
- **No move back.** An rlx from before 0.10.2 keeps its home in `~/.aisquare`, in the old layout.
  Run after the move, it finds no `context.db` there and starts empty. `rlx upgrade --version`
  warns of this before it moves back.

### Linux and Windows

Claude Code keeps its login in `.credentials.json` in the account's folder there, so it moves with
the folder and no credential store is touched. A Codex account's login is its `auth.json`, which
moves with its folder on every platform. A Codex account set to keep its login in the system's
keyring (`cli_auth_credentials_store = "keyring"`) is keyed by its folder, and is not moved: sign
in to it again after the move.

No Windows CI run moves a home: the move's tests use a stand-in for `security`, a POSIX script,
and run on macOS and Linux only. On Windows the renames, the roll-back and the junction
`~/.aisquare` → `~/.rlx` are not exercised by any test; the Windows fleet runs in WSL in
0.10.2, where the move runs as on Linux.

### Checking the Keychain copy by hand

The tests run against a stand-in for `security`. To check the copy against a real Keychain, use a
throwaway macOS user or a VM, never your own login Keychain:

1. In the throwaway user, install rlx 0.10.1, add a managed Claude Code account
   (`rlx accounts add`), and sign in to it.
2. Note the item: `security find-generic-password -s "Claude Code-credentials-<hash>"` names it,
   where `rlx accounts list --json` shows the account's folder.
3. Upgrade to 0.10.2 and run `rlx upgrade` again to move the home.
4. Check that `rlx accounts list` shows the account signed in, that `claude` launched on it
   (`rlx launch --account <n>`) asks for no login, and that Keychain Access shows the item under
   its new name and no longer under the old one.

## For contributors

Every path under the home is built in one file, `src/aisquare/core/paths.py`, by a helper named
for what it holds (`paths.db_path()`, `paths.launch_seals_dir()`, `paths.agent_accounts_dir(...)`).
No other module joins the home with a name of its own, and a test guards it.
