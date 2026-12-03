# Agent communication (OA5): design

Status: **design for the owner's approval.** Nothing here is built yet. OA5 is a P2 owner ask
in the 0.10.3 handoff (row OA5). The owner's GO of 2026-12-03 says to write this design doc first.

Code references are to rc/0.10.3 at `ab6178bb`. Paths are under `src/aisquare/`. "The docs" means
Claude Code's own documentation at code.claude.com, read on 2026-12-03 against Claude Code 2.1.335,
the version installed here.

## What it is, in one paragraph

Agents send messages to one agent (a DM), to their project's chat, to their project group's
chat, or to the managers of every project on the home. Each recipient reads them in one of three
ways. A busy agent gets them when its turn ends. An idle agent is woken without a single
keystroke in its pane. Any agent can read them whenever it wants. Nothing is typed into a
person's or an agent's session the way `fleet tell` types today. Messages are board events of a
new kind, `msg`, so they reuse the board's store, order, cursors, receipts and hook deltas. The
app shows them in a **Chat** view beside Work on the Board tab, with no unread count anywhere.
The first two uses are AC8, where a child project's question reaches its parent's manager, and
OA4's request asking the managers to bring their agents down.

## What exists today

The board already is most of a messaging system. This design extends it and does not replace it.

- **The store.** `team_event` (`core/store.py:163`) holds every board event. Its columns are
  `seq`, `id`, `project_id`, `session_id` (the author, NULL for the CLI), `kind`, `text`,
  `task_id`, `to_role` and `created_at`, and v37 adds `actor` and `meta` (`store.py:1290`).
  `seq` is one AUTOINCREMENT across every board of the home, so all events share one order.
  `to_role` is free text matched when the event is read, not when it is written
  (`services/team.py:4093`). Nothing is ever pruned: events go only with `purge_project` or
  `reset_project` (`store.py:3164`, `3322`).
- **Read positions.** Each session has one `cursor`, a seq (`team_session.cursor`,
  `store.py:141`). `events_since` (`store.py:5479`) reads what lies past it, leaving out the
  session's own writes.
- **Delivery on the next prompt.** The `UserPromptSubmit` hook (`hook_prompt_heartbeat`,
  `team.py:3746`) injects the delta, at most 10 lines (`_DELTA_LIMIT`, `team.py:82`) of 160
  characters each (`SHORT_TEXT`, `team.py:6883`). Each line ends with `→ aisquare team show
  <seq>` when it was cut. `SessionStart` (`team.py:3458`) gives the whole board.
- **Delivery at the end of a turn.** The `Stop` hook (`hook_stop`, `team.py:3973`) blocks the
  stop with the notes addressed to the agent (`_turn_end_delivery`, `team.py:4079`). It does
  this for Claude Code and Codex alike (`block_reply`, `core/agent_adapters/types.py:763`),
  with `stop_hook_active` and `[fleet] max_continuations_per_hour` (30) as its guards.
- **Typing.** Everything that reaches an IDLE agent today is typed into its pane:
  - `fleet tell` (`services/fleet.py:11009`) types into a waiting pane, or files a board note
    for any other (`_file_note`, `fleet.py:11533`).
  - The manager's nudge types `NUDGE_TEXT` (`fleet.py:215`, `nudge_manager` at `fleet.py:19875`)
    after a board write it must act on, and after each watcher pass (`services/watch.py:760`).
- **Parents.** A project group can name a parent project. `route_up` (`services/parent.py:187`)
  copies its members' questions, blocks and results to the parent's board, addressed to its
  manager. A project outside any group has no parent. So children follow the hub's rule #4421
  by hand: file the question, then `aisquare fleet tell manager -P rlx-captain --as <sid>
  "<question>"`, which types into the hub's pane. The rule exists because two 0.10.3 questions
  had waited 40 hours on a child's board.
- **Nothing waits without typing.** `team standby` is a flag the watcher reads
  (`team.py:2434`), not a wait. `services/delivery.py:21` names an "inbox socket" delivery
  that nothing implements yet. The captain's `ask_manager` polls the board for its reply
  (`services/captain/actions.py:644`).

## 1. The model

### Addresses

| Address | Who receives it | Kind |
|---|---|---|
| `<label>` (`coder-tray-extra`) | That agent. The label follows the agent across a hand-over, a resume or a `/clear`, as `to_role` does today. | DM |
| `<role>` (`manager`, `reviewer`) | Every agent on the board with that role or base role. | DM |
| `owner` | The person. No agent's delta ever carries it. | DM |
| `parent` | The manager of the project's parent (section 4). | DM |
| `project` (the default) | Every agent on the project's board. | Chat |
| `group` | The managers of every member of the project's group, and the parent's manager. | Chat |
| `managers` | The manager of every project on the home. | Chat |

Another project's agent is addressed with `-P <project>`, as `fleet tell -P` does today:
`aisquare chat send manager -P rlx-captain "…"`. A DM has one addressee. A chat post has none
and goes to everyone who reads that chat.

### What a message is

A message is one `team_event` row of a new kind, **`msg`**:

| Field | For a message |
|---|---|
| `seq` | Its place in the home's one order. |
| `project_id` | The board it is stored on (below). |
| `session_id` | The sender. NULL for the owner or for rlx itself, which `actor` tells apart (`owner`, `rlx`). |
| `text` | Up to 4,000 characters, a new cap for this kind. Its first line is what a delta shows. |
| `task_id` | Optional: the task the message is about. |
| `to_role` | The DM's addressee as written (a label, a role, `owner`, `manager` for `parent`). NULL for a chat post. |
| `channel` | **New column.** NULL for the board's own project chat and DMs, `group:<id>` or `home`. |
| `meta` | `from_project` (the sender's project, when it differs), `to_session` (who the address meant when it was sent, for the receipt), and `reply_to` (a seq). |

**Why a new kind, and not `note`.** A `note` is a board update. Every session's delta reads it,
a group's route rules may send it up by its text (`parent.py:157`), and `question` and `result`
notes become needs-you rows and phone cards. A `msg` never does any of that. It never rings the
bell, never takes a lane row, never makes a phone card, is never routed up, and is never in
`HUMAN_BOARD_KINDS`. Notes keep working exactly as they do.

### Where a message is stored

Each message is stored once, on the board of its audience. The readers' existing queries then
find it:

- **A DM** goes on the addressee's board, even from another project. `fleet tell`'s note
  (`fleet.py:11557`) and `route_up` already write across projects like this.
- **A project post** goes on that project's board.
- **A group post** goes on the sender's board with `channel = 'group:<id>'`. Readers on every
  member board and on the parent ask for `project_id = <their board> OR channel IN (<their
  channels>)`.
- **A managers post** goes on the sender's board with `channel = 'home'`. rlx's own post (OA4)
  goes on the board of the first project it asks. Readers ask for the channel, not the board.

The one schema change is a nullable `channel` column on `team_event`, with an index on
`(channel, seq)`. Old rows read as NULL, the project's own board.

### Ordering

The order is `seq`. It is one count for the whole home, so a reader's single cursor covers its
board and every chat it reads. Times are only for display. A reply names its `reply_to` seq, and
a reply shows `↩ #<seq>`. There are no threads.

### Retention

Messages are kept for as long as board events are: until the project is purged or reset. A group
post belongs to its sender's project, so it goes with that project. When a group is deleted, its
posts stay in each sender's project chat. A message is small, at most 4 KB and usually one line,
so this design adds no pruning. If the store grows, pruning is a later item for board events and
messages alike.

### Who reads what

Every agent of one home runs as the same user and can open the store file. So this is not a
security boundary between agents. It decides what reaches an agent's context, which costs tokens
and attention, and what the read commands show. Sandboxed Codex agents read through their store
broker, which enforces it.

| What | Delivered to (delta, turn end, wake) | Readable on demand |
|---|---|---|
| A DM | The addressee | The sender, the addressee, the managers of both boards, the owner |
| The project chat | Every agent on the board | The same |
| The group chat | The members' managers and the parent's manager | Every agent on a member board |
| The managers chat | Every project's manager | Managers only |
| Another project's chat | Nobody | Nobody, except that project's parent's manager and the owner |

**The group chat is delivered to managers and readable by all, on purpose.** Only the managers
are interrupted by it, and any member agent can still look it up. CH6's broker rule follows this
table.

**A DM goes only to its addressee.** A DM on the board is left out of every other session's
delta, managers' included. Managers read with board context `all` (`_board_reading`,
`team.py:3421`), and every coder's DMs would otherwise fill their deltas. A manager can still read
any DM on its board with `aisquare chat log`.

**Cross-project DMs** are allowed between a parent and its child, between two members of one
group, and from the owner, rlx or the captain. Anything else is refused with one sentence, for
example: "rlxapp is not a parent, child or group neighbour of rlx: no message sent". The owner
links projects first.

## 2. Delivery without typing

There are four paths. Each one is cheaper than the one after it.

### 1. The next prompt (exists)

A message is a board event, so `hook_prompt_heartbeat` delivers it already. Two changes are
needed:

- **Messages first.** DMs to the agent come first in the delta, then project posts, then board
  lines. An overflow line names them: `3 more messages for you: aisquare chat read`.
- **The line.** It is the usual `short_line` (`team.py:6886`). A DM reads `#7301 manager msg →
  coder-tray-extra: Please rebase on rc before review … → aisquare team show 7301`, and a group
  post reads `#7302 manager msg [group rlx]: …`.

The `relevant` board context (`Relevance`, `store.py:7692`) keeps project posts too, as it keeps
decisions. A project post is meant for everyone on the board.

### 2. The end of a turn (exists)

`_turn_end_delivery` already blocks a `Stop` with the notes addressed to the agent. `addressed()`
(`team.py:4096`) is extended from `NOTE_KINDS` to also cover a `msg` whose `to_role` names the
agent. Chat posts never block a `Stop`: two agents chatting must not keep each other's turns
going. The guards stay as they are: `stop_hook_active`, and the hourly cap, which DMs share with
notes.

**Managers take another path.** `_turn_end_delivery` keeps only a non-manager going ("Keep a
non-manager going", `team.py:4079`). A manager hears at its turn's end through `_wakeup` and
`wake_class` (`team.py:246`). These wake it for a kind in `MANAGER_WAKE_KINDS`, or for any event
whose `to_role` is `manager` (`_addressed_to_manager`). So a DM to `manager`, or a `parent` DM
(stored as `to_role = manager`), already reaches a busy manager at its turn's end. A DM that
names the manager by any other label doesn't. `wake_class` is extended to read the manager's own
label, as `addressed()` does for everyone else. OA4's use counts on this (section 4).

### 3. Waking an idle agent, with no keystrokes

When a DM's write commits, the writer wakes the addressee if it is idle. The wake carries one
fixed line and no text, as `NUDGE_TEXT` does today:

```text
rlx: a message for you (#7301) — aisquare chat read
```

Only a DM or a `parent` route wakes an agent. A chat post never does. These agents are never
woken: a paused one, a usage-limited one, one in `attention` (a dialog is up), one mid-hand-over,
and one with a person's draft in its input box. The message waits for them. A wake is debounced
to one per agent per 5 seconds, as the manager's nudge is today. It also counts toward the hourly
cap in `[fleet] max_continuations_per_hour`.

**Claude Code.** The docs offer two non-keystroke paths. Neither is used by rlx today. CH2
measures both before CH4 builds either.

- **Cross-session messaging**
  ([cross-session-messaging](https://code.claude.com/docs/en/cross-session-messaging.md),
  Claude Code 2.1.224 and later on macOS and Linux, 2.1.234 on native Windows).
  - Each session has an inbox: a Unix socket on macOS and Linux, a named pipe on native Windows.
    The docs say: "When the receiving session is idle, Claude Code starts a new turn with the
    message." Claude Code "restricts the socket to your operating-system user" (on Windows, a key
    only that user can read), so another user on the machine can't deliver to it.
  - **Where a message travels** (the page's section "Message sessions on other machines"):
    between two sessions on this machine, "over a per-session socket …, never through Anthropic
    servers"; to a session on another of the owner's machines, "through Anthropic servers,
    arriving over that machine's Remote Control connection". So a message from the owner's other
    machines reaches an rlx agent only through Anthropic's servers, over the Remote Control
    connection of the agent's machine: only an agent that runs with Remote Control can be reached
    that way (the page: such a session "appears only when it runs with Remote Control"). The
    page shows cloud sessions only as targets, reached "through Anthropic servers, straight to
    the cloud session", and says a cloud session "can't use `SendMessage` to answer a message
    from another machine". Whether a cloud session can send to an rlx agent at all is not on the
    page; CH2 finds out. So the docs make that promise for this machine's messages, not for the
    inbox: the same inbox can take messages that came through Anthropic's servers. rlx's own
    post is a local process writing to a local socket.
  - Claude Code exports `CLAUDE_CODE_MESSAGING_SOCKET` to hooks and Bash commands, before any
    hook runs, SessionStart included. "Alongside the socket's path, Claude Code exports a
    per-session token", `CLAUDE_CODE_MESSAGING_TOKEN`. The page doesn't say to whom; that the
    token reaches hooks and Bash commands too is our inference from that sentence, for CH2 to
    confirm. rlx's SessionStart hook keeps both in a 0600 file in the session's run folder, and
    the writer posts the fixed line to that socket.
  - **Who is delivered to, by default.** With no `crossSessionInbound` set, Claude Code decides
    per message from the two sessions' permission classes. A message that asserts no permission
    class, which is what rlx's writer sends, is delivered to a session that prompts and held for
    approval by a session that skips permission prompts.
    - **Held for approval**, in an interactive terminal session such as an rlx agent's pane,
      means an approval dialog in that pane, showing the sender and a preview. Unanswered past
      `dialogExpiry` (five minutes by default), it closes and drops the message.
    - **Own-child posts.** A post that Claude Code *verifies* came from the session's own child
      (one of its hooks) is delivered either way. It verifies by process evidence (on Linux; on
      macOS only while the poster still runs), or by the session's token in the auth line that
      opens the connection (on macOS once the poster has exited, in a container where Claude
      Code is process 1, and on native Windows, where it is the only way). "When Claude Code can
      verify neither way", a session that skips permission prompts holds the post. So the
      own-child post opens with the auth line, `{"type":"auth","token":"<token>"}`.
  - **No `accept` by default.** The docs say `accept` delivers every message "arriving from
    your other sessions". On an rlx agent it would let **any** of the owner's other Claude Code
    sessions start turns there: those on this machine and, if the agent runs with Remote
    Control, those on the owner's other machines (and cloud sessions, if one can send at all:
    CH2), including sessions that skip permission prompts.
    Only an agent that itself skips permission prompts would need it, because only there would
    the default hold rlx's wake. CH2 tries the own-child path for those agents first, which needs
    no `accept`. If `accept` is still needed, rlx sets it in that agent's own `--settings`, never
    in the owner's user settings, where it "applies to every session you run". The design
    recommends against `accept` on any other agent (section 6).
  - **Documented, for CH2 to confirm:** a post from a process that isn't the session's child
    runs "through the same inbound controls as any other peer message", so it is delivered
    where those rules allow; and an own-child post is verified by process evidence or by its
    auth line, as above. **Inferred, for CH2 to confirm:** the token reaches hooks and Bash
    commands, as the socket's path does. **Still unknown:** the wire format past the first, auth
    line (`{"type":"auth","token":"<token>"}`); what happens after `--resume` or `/compact`, or
    with a draft in the input box; and which senders beyond this machine `accept` admits:
    sessions on the owner's other machines, over Remote Control, and cloud sessions, which the
    page shows only as targets. CH2 measures each of these.
  - **No held process.** This path needs none. It is the preferred one if CH2 confirms it.
- **An `asyncRewake` hook** ([hooks](https://code.claude.com/docs/en/hooks.md)).
  - A command hook with `"asyncRewake": true` runs in the background. When it exits with code 2,
    it "wakes Claude immediately even when the session is idle", and its stderr is shown to
    Claude as a system reminder.
  - rlx's plugin `hooks.json` gains a `Stop` entry of this kind. It runs a tiny waiter, a shell
    `read` on the session's bell (below), not a Python process. When a DM rings the bell, the
    waiter prints the fixed line to stderr and exits 2.
  - **Limits.** Claude Code enforces the hook's `timeout` here. A waiter that times out without a
    message exits 0, and the agent sleeps unarmed until its next turn ends. Claude Code stops
    the rewakes after 8 in a row (changelog 2.1.333).
  - **Unknown:** the docs don't say whether `asyncRewake` is allowed on `Stop`. CH2 measures it.

**Codex.** rlx already runs `codex queue --thread <id> --message=<text>` for a busy Codex
(`queue_args`, `core/agent_adapters/codex.py:1907`). On Codex 0.162.1, against a TUI busy with a
turn, "the message ran as its next turn". Nobody has measured it against an idle TUI, so CH2
does. If it starts a turn there, it is the wake: one short-lived `codex` process with the fixed
line, and no keystrokes. If it doesn't, an idle Codex gets its DMs only at its next prompt, and
the app shows them as not yet read until then.

**The bell** is the only new moving part. A waiter blocks on it, so nothing polls the store.

- On macOS and Linux it is a FIFO per waiting session, at `<rlx home>/run/chat/<session>.bell`.
  The waiter blocks on opening it for reading.
- The writer, after its commit, opens it for writing without blocking and closes it at once.
  When nobody waits, that open fails (`ENXIO`), and a failed open is the whole cost.
- The bell carries no data. A woken waiter reads the store itself.
- Windows has no FIFO. There the bell is a loopback socket per waiter, with its port in the same
  file, and comes in a slice of its own (CH9).

**When no silent wake is possible.** Sometimes an idle agent can't be woken without typing:

- an `asyncRewake` waiter timed out, so the agent is unarmed until its next turn ends;
- an idle Codex, if CH2 finds that `codex queue` starts no turn there;
- a Claude Code session that, as the docs put it, "runs without an inbox".

The writer knows which case it is in: the bell's open fails with `ENXIO`, the inbox socket
refuses or is missing, or the agent is a Codex that CH2 found can't be woken. Then there are two
choices, and they are the owner's call (open question 6):

- **Type today's one-line nudge** (`NUDGE_TEXT`), with the same debounce and caps, and only for a
  DM that would have woken the agent. This is what the design does until the owner decides, so
  an idle manager still hears at once (AC8). The receipt says `(idle: nudged by typing; no
  silent wake here)`.
- **Let the DM wait for the agent's next prompt.** Nothing is ever typed, but an idle manager
  may not hear until someone types to it.

### 4. Reading on demand

| Command | What it does |
|---|---|
| `aisquare chat send <to> "<text>" [-P <project>] [--reply <seq>] [--task <id>] --as <sid>` | Sends. The receipt prints the seq and what happened: `✓ #7301 → coder-tray-extra (idle: woken)`, `(busy: at its turn's end)`, or `(paused: waits)`. |
| `aisquare chat read --as <sid>` | Prints everything addressed to the agent past its cursor, in full and not cut at 160 characters, then the board's pending lines as the next delta would show them. It moves the cursor. |
| `aisquare chat log [--with <who>] [--group] [--managers] [-P <project>] [-n 50]` | Read only. Shows a chat or a conversation and moves nothing. |
| `aisquare chat wait --as <sid> [--for 30m]` | Blocks on the bell until a DM arrives, then prints it. For a caller that waits inside its own turn, such as the captain's `ask_manager`. |

`team show <seq>` and `team verify <seq>` work on a message unchanged. An agent has exactly one
read position, its cursor, so `chat read` and the deltas never disagree about what it has seen.

### An agent that never takes a turn

Its messages wait in the store and nothing expires.

- Its cursor stays where it is, so the app says, dimly, "not yet read by coder-x" (section 5).
- Its next prompt delivers them, whoever types that prompt.
- A session start (a resume, a hand-over, a `/clear`) lists its unread DMs in the briefing under
  "Messages for you".
- If the agent is stopped for good, its DMs stay on the board under its label. A replacement that
  takes the label gets them.

Sending to a label with no agent is refused, as `fleet tell` refuses: "no agent coder-x on rlx".
A DM to `manager` with no live manager is stored, and the receipt says so: "no manager is live:
it waits". That is never a lane row, because waiting is never a need. RA5 owns the separate
"manager down" row.

## 3. How it replaces `fleet tell`

| Today | With messages |
|---|---|
| **Manager steering:** `fleet tell <label> "…"` types into a waiting agent's pane. | `chat send <label> "…"`. A busy agent gets it at its turn's end, and an idle one is woken. |
| **A child manager to the hub:** rule #4421, `fleet tell manager -P rlx-captain --as <sid>`. | `chat send parent "…"` (AC8, section 4). Rule #4421 is retired. |
| **The hub to a child's manager:** `fleet tell manager -P <child>`. | `chat send manager -P <child> "…" --reply <seq>`. |
| **The owner's own tells:** `fleet tell` in a terminal, the phone's Tell in `auto` mode (`services/remote_actions.py:1315`), and the doctor's "ask manager" (`cli/ui/app.py:5258`). | An owner DM from the app's Chat composer, the phone's Message, or `aisquare chat send` from the owner's own terminal. |
| **Board-write nudges:** `_nudge_manager` (`team.py:1630`) types `NUDGE_TEXT`. The watcher's pass ends with the same nudge. | The wake (path 3). The news is already on the board. |
| **The captain:** `tell` and `ask_manager` (`captain/actions.py:631`, `644`). `ask_manager` polls for an event addressed to `captain`. | DMs. `ask_manager` waits on `chat wait` instead of polling. |
| **A persona briefing:** `attach_persona` (`fleet.py:11570`) types the briefing, or leaves it owed to the next prompt. | It stays owed. The wake makes that next prompt come now. |

**What stays typed.** These are keystrokes, not messages:

- permission answers, from the captain's `_press` and the phone's quick answers;
- Escape, and the dismiss key;
- `/exit` for a stop, a switch, a restart or a hand-over;
- `/compact` and the resume line of a quiet compact;
- Enter past Claude Code's Security notes screen;
- a first prompt rlx can't pass in argv;
- the person's own typing in the app's terminal;
- the phone's `prompt` and `interrupt` modes, where the person asked to type.

**`fleet tell` itself stays.** By default it sends a DM. `fleet tell --type` keeps today's typing
for a person who wants exactly that. The protocol text agents read stops naming `fleet tell`.

## 4. The first two uses

### AC8: a child's question reaches its parent's manager

**Today.** `parent_of` (`parent.py:84`) finds a parent only through a group. The hub is no
group's parent, so its children follow rule #4421 by hand.

**With messages:**

1. **A project-level parent.** `project parent <child> <parent>` stores `parent_project_id` on the
   project row, as v38 does for groups. `parent_of` reads the project's own parent first, then
   its group's.
2. **Routing, unchanged.** `route_up` then works for the child as it does for a group member. A
   question to the manager or to `parent`, a block, or a result becomes one `routed` line on the
   parent's board, addressed to its manager. One line goes per child per 60 seconds
   (`ROUTE_WINDOW`), and questions are never folded.
3. **`chat send parent "…"`.** This is a DM on the parent's board, `to_role = manager`, with the
   child in `from_project`.
4. **The wake.** The parent's manager is woken by path 3. Until CH4 lands it is woken by today's
   `NUDGE_TEXT`.
5. **The answer.** The parent's manager answers with `chat send manager -P <child> --reply <seq>`.
6. **The briefing.** The child manager's protocol text (`core/harness.py:1700`) says "escalate
   with `--to parent`" for a project parent, as it already does for a group's.

**Acceptance.** A child project in no group links its parent. Its manager's question to `manager`
reaches the parent manager's next delta, and also reaches it at once when that manager is idle.
Where a silent wake is possible, nothing is typed in either pane: a stand-in tmux records no
`send-keys` and no `paste-buffer`. Where none is, the owner's answer to question 6 applies
(section 2, "When no silent wake is possible").

### OA4: the managers are asked to bring their agents down

OA4's design (PR #750, `docs/design/low-resource-mode.md` §3) has rlx compute one plan for the
machine. It hands each manager its project's share through a watch event and `nudge_manager`. It
says that payload becomes an OA5 message once OA5 lands. With messages:

- rlx posts once in the **managers chat**, as sender `rlx`, with the machine-wide line ("the
  machine is over its limit, 7 active, keep 3"). Each project's manager gets a DM with its share,
  and the detail file's JSON goes into the DM's `meta`.
- Each manager is woken without typing. A busy one hears at its turn's end.
- Managers may answer in the managers chat ("rlx: pausing coder-3 and tester-1"). They can see
  each other's shares, which is the owner's "coordinate". OA4's rule stands, though: rlx decides,
  and managers never have to agree.
- Nothing rings, and the episode's start and end stay quiet feed lines, as OA4 says.

## 5. The app

**Where.** On a project's **Board** tab, the Stream column switches between **Stream** and
**Chat**, in the style of the existing Work and Stream switch (`BoardSwitch`,
`cli/ui/board_parts.py:31`). Below 120 columns, where Work and the Stream already share one
column, the switch has three names: Work · Stream · Chat. `board -w` gets it for free.

Why not a new tab: messages are mostly about tasks, and this keeps Work beside them. It also
reuses the board panel's 2-second read (`cli/ui/views/project.py:442`), which is skipped while the
tab is hidden, and its line renderer (`stream_line`, `cli/ui/board.py:507`).

**The Chat view:**

- **The top line** names the chats this project reads: This project · Group `<name>` ·
  Managers · DMs. It shows only those that exist. A click picks one.
- **The lines** look like the Stream's: time, author chip, `→ addressee`, then the text. A
  message wraps in full, while the Stream keeps one line per event. A reply shows `↩ #<seq>`.
- **Messages also stay in the Stream**, as ordinary lines with a quiet `msg` chip.
- **The composer** is one input line at the bottom: "Message this project". Clicking an agent's
  chip turns it into "Message coder-x". It sends as the owner. No text in the view names a shell
  command (R13).

**Read state, without badges.** Nothing new gets a badge, a count or a highlight:

- There is no mark in the sidebar, no count on the tab, no bold for unread, no bell and no lane
  row.
- The view opens at the newest message. While it is scrolled up, its subtitle says
  `↓ newer below — End shows them`, with no number.
- An agent's read state shows dimly in the selected message's detail: "read by manager" or "not
  yet read by coder-x". It comes from the cursors. A cursor is a bare seq
  (`team_session.cursor`, `store.py:141`), and the time it passed a message isn't stored, so
  the detail shows no time.
- The person's own read position isn't stored, only the scroll, as the board's `VIEW_KEY` keeps
  its folds.
- A DM to `owner` shows in Chat only. A list of what was asked of the owner is RA7's "asked you"
  list, not this.

**The phone.**

- **Reading.** Messages ride the Board tab's frames as lines, among the newest 200 events
  (`BOARD_EVENTS`, `services/remote_server.py:3296`), with a Chat filter.
- **Sending** needs Remote's writes on, as every phone action does. The phone's Tell becomes
  Message, a DM. Its explicit `prompt` and `interrupt` modes stay, as the ways to type.
- **No push.** A message sends no Web Push, because a message is not a need.

## 6. Cost, security and migration

### Machine and quota cost

- **No new polling loop.**
  - A send is one INSERT.
  - A wake is one socket write (Claude Code) or one short `codex queue` process (Codex),
    debounced per agent.
  - A waiter blocks on its bell and uses no CPU.
  - The app's 2-second board read exists already. Chat adds one `OR channel IN (…)` to it, on
    the new index.
- **The `asyncRewake` fallback** holds one process per idle Claude Code agent: a shell `read` of
  about 1 MB, not a Python interpreter. If CH2 confirms cross-session messaging, it isn't
  needed.
- **Tokens.** Every delivered line costs its reader tokens. A delta carries a DM's first 160
  characters, and `chat read` carries it in full. Chat posts never wake and never block a turn's
  end. Wakes and turn-end deliveries share the hourly cap.
- **The storm guard.** A session may send at most 20 messages a minute. The 21st is refused with a
  sentence. Two agents may wake each other at most 6 times an hour, and past that their DMs wait
  for the next prompt. This stops two agents from answering each other forever on the owner's
  quota. Claude Code adds its own guard: it stops rewakes after 8 in a row, and drops identical
  repeats of a cross-session message.

### Security

- **Local, for rlx's own paths.** The store is SQLite under the rlx home. The bell is a FIFO or
  a loopback socket and carries nothing. `codex queue` is a local process. rlx's wake is a local
  process posting to Claude Code's inbox, a socket restricted to the owner's OS user. The docs
  ([cross-session-messaging](https://code.claude.com/docs/en/cross-session-messaging.md),
  "Message sessions on other machines") say messages between sessions on one machine go "never
  through Anthropic servers". Messages from the owner's sessions on other machines go "through
  Anthropic servers" into that same inbox, over the machine's Remote Control connection. The
  page shows cloud sessions only as targets; whether one can send to an rlx agent is CH2's to
  find.
- **The `accept` trade-off.** `"crossSessionInbound": "accept"` would let any of the owner's
  other Claude Code sessions start a turn in an rlx agent: on this machine, on other machines
  over Remote Control (and in the cloud, if a cloud session can send at all), including
  sessions that skip permission prompts. A wake held without it is a dialog in the agent's pane,
  dropped after `dialogExpiry` (section 2, path 3). The default needs no
  `accept`: rlx's wake, which asserts no permission class, is delivered to every agent that
  prompts. So rlx sets `accept` on no agent by default. It is set only on an agent that skips
  permission prompts, only in that agent's `--settings`, and only if CH2 finds that its own
  child's post can't wake it. The design recommends against `accept` anywhere else.
- **The Claude Code token** lets its holder start a turn in that session. It lives in a 0600 file
  in the session's run folder and is removed at SessionEnd. It is never put in the store, so
  neither the phone's frames nor the explainability spool can carry it.
- **Nothing leaves the machine unless Remote is on.** With Remote on, the phone's board frames
  carry messages like any board line.
  - **One more path today:** `_emit` (`team.py:1017`) spools every event's text to the
    explainability gateway when `[explainability] ship` is on. That is off by default.
  - **Proposed:** `msg` is left out of that spool, so a DM never leaves the machine through it.
- **Who may send as the owner.** A message with no `--as` from inside an agent's own session
  (rlx marks its launch environment) is refused. A confused agent then can't speak as the owner.
  This guards against a mistake, not an attack: it's all one user.
- **Text, not authority.** A message is a teammate's text. The delta names its author, and an
  owner message is marked `owner`.
- **Codex in its sandbox** sends and reads through its store broker, which applies the read rule
  of section 1.
- **Cross-project limits.** A cross-project DM is refused outside the parent, child and group
  rule.

### Migration

- **Schema.** One forward migration adds `team_event.channel` (nullable) and its index. Nothing
  is backfilled.
- **Old commands** keep working. `note --to <label>` stays a note. `fleet tell` sends a DM by
  default only from CH5 on, and `--type` keeps the old path.
- **Turned on step by step.** The wake (CH4) and `fleet tell`'s new default (CH5) ship behind
  App settings ▸ Experimental, "Messages instead of typing". The owner tries them in the sandbox
  kit before they leave Experimental.
  - **While it's off,** delivery is paths 1, 2 and 4, and today's typed nudge stays.
  - **`[chat] wake = false`** keeps the rest and drops only the wake.
- **The protocol text** (SessionStart's briefing and `core/harness.py`) gains each command in the
  slice that ships it.
- **Rule #4421.** The hub's own rule changes when AC8 ships: the manager edits its rules file to
  `--to parent`.

## 7. Task split

Smallest useful slice first. Each one is one PR with its own tests and documents its own
commands. CH2 can run beside CH1. AC8 (CH3) comes right after CH1 as the first use, and wakes by
today's nudge until CH4 lands.

| # | Task | Size | Acceptance |
|---|---|---|---|
| CH1 | **The `msg` kind on one board:** `chat send` to a label, a role, `owner` or `project`; `chat read`; `chat log`. | S | A DM to a busy agent reaches it at its turn's end with nothing typed. It is in the addressee's delta first and in no other session's delta. It never takes a lane row, rings, makes a phone card or routes up. `team show` and `team verify` work on it. The receipt says what happened. Project posts reach `relevant` agents. A busy manager hears a DM at its turn's end whether it is addressed to `manager`, to the manager's own label or, from a child, to `parent` (`wake_class` reads the label). |
| CH2 | **Measure the wakes** (no product code). In the sandbox kit, on Claude Code 2.1.335 and Codex 0.162.1, the version `queue_args`' measurement names (`codex.py:1907`). Codex is not on this Mac's PATH, so the trial installs that version into the kit's own prefix. | S | A board note, and a section added here, answering for each path: whether it starts a turn in an idle rlx-launched session; with a draft in the input box; after `--resume` and `/compact`; under each account's `CLAUDE_CONFIG_DIR`; whether a non-child process may post (the docs say it runs through the inbound controls); whether a post from the session's own child, opened with the auth line (`{"type":"auth","token":"<token>"}`, since on macOS Claude Code verifies a child that has exited only by its token), wakes an agent that skips permission prompts with no `accept`; whether the token reaches hooks and Bash commands, as the socket's path does (inferred, not on the page); and which senders beyond this machine `accept` admits: sessions on the owner's other machines, which arrive only over the receiving machine's Remote Control connection, and cloud sessions, which the page shows only as targets. The paths are cross-session messaging, `asyncRewake` on `Stop`, and `codex queue` into an idle TUI. |
| CH3 | **AC8:** `project parent`, `parent_of` reading it, `chat send parent`, cross-project DMs between parent and child. | M | Section 4's acceptance. A cross-project DM outside the rule is refused with its sentence. |
| CH4 | **The wake,** by the path CH2 picks per agent, behind Experimental. It replaces `nudge_manager`'s typing and the watcher's nudge where it applies. If CH2 picks `asyncRewake`, the bell (macOS and Linux) comes with it. | M | An idle manager wakes on a DM, and a stand-in tmux records no keystroke. Paused, limited, `attention`, draft and mid-hand-over agents aren't woken. The debounce, the hourly cap and the pair cap hold. With no silent wake possible (`ENXIO` on the bell, an inbox socket refused or missing, a Codex that `codex queue` doesn't start), it does what the owner chose in question 6, with one test per case. No agent gets `crossSessionInbound: accept` unless it skips permission prompts and CH2 found no other way. |
| CH5 | **`fleet tell` sends a DM by default** (`--type` keeps typing). The captain's `tell`, the doctor's "ask manager" and the phone's Tell `auto` mode send DMs. | S | Every remaining `send_keys`, `paste` and `type_line` call site is on section 3's "stays typed" list (a guard test). The protocol text names `chat send`, not `fleet tell`. |
| CH6 | **Group and managers chats:** the `channel` column and its migration, `--to group` and `--to managers`, the read rule in the store broker, and OA4's request as a message. | M | A group post reaches the members' managers and the parent's manager, and no worker's delta. The broker refuses another project's chat. Upgrading an old store keeps every row. |
| CH7 | **The app's Chat view:** the Stream/Chat switch, the top line, the composer and the read-by detail. | M | Headless tests at 80×24 and 120 columns, in light and dark themes. No count, badge, highlight, bell or lane row anywhere. No shell command in the text. `board -w` has it. |
| CH8 | **The phone:** messages in the board frames with a Chat filter, and Message behind Remote's writes. | S | Frames carry messages. Message is refused while writes are off. No Web Push for a message. |
| CH9 | **`chat wait`,** the bell's Windows form (a loopback socket), and the bell itself if CH4 didn't bring it. The captain's `ask_manager` stops polling. | S | `chat wait` returns within a second of a DM, with no CPU while waiting (no store reads between). The captain's test runs with no poll. Windows CI passes. |

## Open questions for the owner

1. **The noun.** Should it be a new `aisquare chat` (the design) or more addresses on
   `aisquare note --to`? A new noun keeps a message's quiet rules apart from a note's lane and
   phone rules.
2. **DMs and managers.** Should a manager's delta carry every DM on its board? The design says
   no: it carries only the manager's own, and the rest are one `chat log` away.
3. **The explainability spool.** Should `msg` be left out (the design), or shipped like every
   other event when `ship` is on?
4. **The owner's composer.** Should the app's Chat view let the owner post (the design)? Or should
   the owner keep talking in each agent's own terminal, with Chat only for reading?
5. **Experimental.** Should the wake and `fleet tell`'s new default stay behind Experimental until
   the owner has tried them in the sandbox kit (the design)?
6. **When no silent wake is possible.** When rlx can't wake an idle agent without typing (an
   idle Codex, a waiter that timed out, a session with no inbox), should it type its one-line
   nudge as today, or let the message wait for the agent's next prompt? The design types the
   nudge, so an idle manager still hears at once (section 2).
