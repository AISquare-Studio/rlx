# The relax principle

What may ring the bell or take a row in the needs-you lane, and what never does. Read this before
a change that adds a need, changes when one shows, or changes how one is drawn.

## The owner's rule

- **The bell and the needs-you lane flag only when rlx itself failed and a person must act.**
  Both halves hold, or it is no need.
- **Waiting is never a need.** An agent at its prompt, a manager waiting on its person, a card
  waiting for a reviewer, a usage limit waiting for its reset: each is rlx at work. The one
  exception is `answer` below: the person told a manager to wrap up, and it cannot without them.
- **Calm, theme-derived colours.** A need is one small dot in the theme's own muted red, never a
  bell glyph, a count, a badge, a highlight or an unread mark. Nothing new gets one.

## Where it is decided

One module decides, `services/needs.py`, and every surface reads it: the board's needs-you lane,
the board's bell, the sidebar's bell and its marks (the project card, the group header, the agent
row), `fleet ls` and `board -w`. They cannot disagree.

- `needs.KINDS`: every kind, in the order the lane lists them.
- `needs.AGENT_KINDS`: the kinds one fleet row raises (`needs.agent_need`), read off the state
  the fleet derived for the row, never the stored session row.
- `needs.PROJECT_KINDS`: the kinds a project raises, one row for the project whatever its rows
  say.
- `needs.RINGS`: the kinds whose arrival sounds the terminal bell (`needs.rings`), once per flip.
  Never on the first frame, never for an agent first seen, never again while the need stays,
  and never for a need going away.

The phone (Remote) keeps its own list of what needs you; this page is about rlx on the desktop.

## The kinds

As RA1 to RA9 leave them. Each row's words say what happened, then the one thing to do after
`needs.ACTION` (": open it"), in plain words and never a command. Where the lane is too narrow
for the whole sentence it says the short form (`needs.short_said`), which keeps the action.

| Kind | Raised by | When it shows | Rings | Mark | The row says |
|---|---|---|---|---|---|
| `fleet_down` | the project | tmux is not answering for the project: no server of any of its live rows could be asked on this read (RA5). One row for the project. A read that failed outright is not this: its host says so in a quiet notice. | yes | ✗ | tmux isn't answering: open it to see what to do |
| `manager_down` | the project | the project's manager is lost or crashed, with no manager running, paused or at its limit to take its seat, and no stop or hand-over moving it (RA5). One row for the project, in place of the manager's own `lost` or `crashed`. | yes | ✗ | the manager is down: open it to restart it (held by another tmux server: "the manager is out of reach: open it to see why") |
| `waiting` | an agent | the agent waits in its pane on a human gate, read off the fleet's derived state `attention`: a permission prompt, an MCP form, a Codex approval, an auto-mode refusal (RA2). It clears as soon as the pane moves on after a grant, not at the turn's end. Also a gate held before or outside a turn, where no hook runs (RA8, RA9): Claude Code's folder-trust question or Security notes, a Codex dialog before its first hook, a dialog Claude Code's screen reader does not know, and a first message no turn took. Also an agent that cannot be woken: something has been in its window for 15 minutes while messages wait for it (a draft, or a question Claude Code drew there), and it is a manager or Bossman, or no manager can take it; its manager is told of any other (NW2). It clears with the agent's next prompt. One that its manager may answer first is not this yet (below). | yes | ● (`needs.MARK`) | `coder-1` waits for you in its pane; for a held gate, what holds it: "asks for folder trust: open it to answer", "shows Security notes: open it to go on", "is at a dialog: open it to answer", "asks to run what was blocked: open it to answer", "asks to teach auto mode: open it", "is at a dialog rlx doesn't know: open it", "missed its message: open it to resend", "can't be woken, a draft is there: open it", "can't be woken, a survey is up: open it" |
| `answer` | an agent | a manager its person told to wrap up has asked them something, and cannot quit until it is answered or the wrap-up is taken back (MM2). Nothing broke, so it never rings and silence hides it. What a manager asks at any other time is no need. | no | ● | `docs` waits for your answer before it quits |
| `failed` | an agent | its turn ended on an API error (a login that expired, credit run out, a model its account does not have, the API overloaded past Claude Code's retries) and it has waited at its prompt since: nothing retries it (RA3). It clears with the next turn's first hook. | yes | ❗ | `coder-1`'s login expired: open it to sign in / `coder-1` is out of credit: open it to move it / `coder-1` lacks its model: open it to pick one / `coder-1`'s turn failed: open it to retry |
| `lost` | an agent | its pane is gone, or out of reach on another tmux server (RA4). Not for a row a stop or a hand-over is ending, and not once a newer row of its label took over. | yes | ✗ | `coder-1` is lost: open it to restart it (out of reach: "is out of reach: open it to see why") |
| `crashed` | an agent | its process exited with a failing status and its window still stands, and nobody asked it to stop (RA4). Not a clean exit 0, a stop by the person or its manager, or a pause; nor, while rlx brings it back, a death by a signal from outside rlx (PK1, below). | yes | ◌ (`icons.EXITED_ICON`) | `coder-1` crashed: open it to restart it |
| `handover` | an agent | it is at its usage limit, its automatic hand-over failed, and there is no reset to resume at (#104). It counts in the marks and has its row, but has never rung. | no | ⊘ (`icons.NOT_MOVED_ICON`) | `coder-1` couldn't be moved: open it to move it |
| `not_restarted` | an agent | a hand-over stopped it and its replacement did not start, with no live manager to take it (RA6). Its ended row stays in the listing while this holds, so Restart has a row; it clears when a row of its label starts again, its task closes, or an hour after its end. Of several managers it is the agent's own that takes it; one of them that did not start again is one too, for a day or until a person stops it, and no other takes it on. | yes | ◌ (`icons.EXITED_ICON`) | `coder-1` didn't restart: open it to restart it |
| `killed_again` | an agent | a signal from outside rlx ended it (exit 143, 137, 129…) within 10 minutes of rlx bringing it back from the same (PK1): rlx brings an agent back so at most once in 10 minutes, and leaves this one to the person. Its row's Restart (resume) brings it back. | yes | ◌ (`icons.EXITED_ICON`) | `coder-1` was killed again: open it to resume it |

### Never a need

Each of these is rlx at work, or another agent's to act on. None takes a row, a mark or the bell:

- an agent waiting at its prompt for its next message;
- a manager on standby, waiting on its person (RA10). It is present, never stale and never down,
  for as long as its standby holds (`team.standing_by`): the captain's queue, the watcher, the
  boards and `team prune` all read it so. Only a manager stands by. A manager really gone still
  reads gone at once: its session or its fleet row ended, or its row reads lost, exited or out of
  reach. One no fleet row holds (started by hand) is gone once the agent process its
  `team standby` ran under has ended, told by its pid and when it started, so a pid another
  process took is not it. Where no process can be told (Codex exports no pid), its standby lasts
  24 hours of quiet. Gone, its coders' questions are the owner's again, and `team prune` ends it;
- a card in review or blocked (RA1): a reviewer or the manager acts, and Work lists it;
- a question an agent or the manager asks the owner on the board (RA7): no rlx failure. Its ❓
  line on the board's Stream says it, and the Stream's filter finds it (`/❓`); the phone's
  Needs list keeps it, to answer from there;
- a usage limit with a known reset (◔ (`icons.LIMITED_ICON`)): it resumes by itself, as a hand-over that resumes at the
  reset does;
- an agent the person or its manager stopped, a clean exit 0, a paused agent, and the row a stop
  or a hand-over is ending;
- an agent a signal from outside rlx ended (exit 143, 137, 129…: another agent's `pkill`), which
  rlx resumes itself after 15 seconds, as Restart does (PK1). Its row asks nothing meanwhile, nor
  while the burst guard holds its turn for room; one notice says the batch ("9 agents were killed
  at 11:01; rlx brought them back.") in asq, the menu bar's tooltip and the board. A restart that
  refuses, a death seen too late, or one during a shutdown is `crashed` as before. So is every
  such death with `[fleet] revive_killed` off, when nothing brings the agent back;
- Claude Code's question "Teach auto mode about your environment?" in the window of an agent, which
  rlx answers itself with Esc, its least answer: nothing is read, scanned or saved. In an agent
  that rlx started it should not come up, as rlx starts Claude Code with that offer switched
  off, and `/auto-mode-setup` is not there in such an agent for the same reason. Where it comes up
  all the same (an agent started before 0.10.8, or with settings of its own), the rlx service, or
  rlx's window where no service runs, closes it within a minute, and the board says so in one line.
  rlx presses that one key once, only at this question, with nothing in the input box, and never
  where someone typed within the last minute or left the window scrolled back. If the question is
  still there after 90 seconds, or after the key, it is `waiting` as before. `rlx fleet dismiss
  <label>` is the same by hand; an agent's manager and Bossman may run it. rlx answers no other
  question by itself. `rlx config set fleet.close_teach_auto_mode false` turns it off: the question
  then comes up and waits for you, and `/auto-mode-setup` is there in agents started from then on;
- a question in the window of a Claude Code or Codex agent that a manager started, while that
  manager may answer it (QM1): a permission, a plan, or Claude Code's panel "Run anyway?" over what
  auto mode blocked. rlx tells the agent's manager on the board within half a minute, and the row
  says "asks its manager". The manager can only say no, with how to go on instead (`rlx fleet
  dismiss <label> --question <id> "…"`); every yes is yours, in the window. A manager's own
  question goes to Bossman in the same way, where he runs. It is `waiting`, yours, at once where
  nobody can answer it: no manager runs, or it is paused, at its limit, out of reach or at a
  question itself; you asked for the agent, or the captain did at your word, whoever started it
  again since; it is a folder's trust. So is one that rlx cannot read, within a minute, and any that
  still stands after 10 minutes (`rlx config set fleet.manager_answers_minutes`; `0`: every question
  is yours at once). Once it is yours it stays so until it is gone, though a manager that is there
  again is told of it and may still say no. The board says each no in one line: who, to what, and
  what the agent was told;
- a read that failed outright (a store locked for a moment fails it as well as tmux would): its
  host says so in a quiet notice.

## Silence mode (OA2)

A one-click toggle at the end of the sidebar's Settings row: ♪ (`icons.SOUND_ON_ICON`) while
off; while on, ♪ (`icons.SOUND_OFF_ICON`) struck through in the muted ink. It is
the same switch as App settings ▸ Display's bell setting (`[ui] bell`), saved in one place, and it
lasts across restarts.

While it is on:
- rlx rings no terminal bell;
- no needs-you dot is drawn anywhere (`needs.drawn`: an agent whose state is `attention` is drawn
  at the state it waits at). So the lane lists no `waiting` agent, and says "silence hides agents
  waiting" in place of "nothing needs you", which it cannot tell then;
- the other kinds keep their rows and their own marks (the table's): they are no dot.

What needs the person does not change, and the bell compares the rows as they are
(`needs.frame`). So turning silence off brings each dot back without ringing for a flip the bell
already saw.

### Critical needs still show while silenced (SM1)

The switch under the bell's in App settings ▸ Display (`[ui] critical_while_silenced`, off by
default, so silence is as above) lets the critical needs through silence: `needs.CRITICAL`, every
kind but `waiting`, where an agent waits on the person and nothing broke. While silence is on
with it ticked:
- a critical need rings the bell once when it starts, if its kind is in `needs.RINGS` (so a
  failed hand-over never does, as with silence off);
- the project's card and its group's header draw the dot while a critical need stands;
- an agent waiting on the person stays silent, as in silence: no bell, no dot, no lane row;
- the toggle keeps its struck-through icon, and its words say "critical only".

`needs.heard_kinds` says what each choice hears. The bell remembers every frame whatever it
hears, so turning silence off, or changing the choice, rings for nothing it already saw.

## The calm dot (OA3)

`needs.MARK` (●) is how a need is drawn wherever rlx shows one: the project card, the group
header, an agent's row, the lane, `fleet ls` and `board -w`. One cell and no count. It replaced
the bell glyph and the count beside it.

- **Ink:** `cli.ui.theme.needs_you_colour`, the theme's `error` at a muted level
  (`NEEDS_YOU_STRENGTH` over the card's `surface`), lifted only as far as it must be to read
  on each ground it is drawn on. Under a theme of the terminal's own colours it is the terminal's
  red, never bold.
- **Words:** `needs.WORDS` ("needs you") says what the dot means: beside it where a surface has
  room, in the tooltip where it has none. A screen reader reads the words.

## The GitHub star ask (ST1)

Now and then, at a good moment, rlx asks for a GitHub star on
[AISquare-Studio/rlx](https://github.com/AISquare-Studio/rlx). It is never a need: one calm
toast, top-right with the others, and nothing else. No bell, no needs-you dot or lane row, no
phone push, no OS notification, no sound, no tray badge.

**What it looks like.** One line of words, one button, *★ Star rlx*, and the usual ✕, drawn
dimmer than other toasts'. It stays 30 seconds, its time stopped while the pointer is over it.

- *★ Star rlx*: rlx stars itself through `gh` when `gh` is installed and signed in, and says
  "Starred. Thank you! ★". Otherwise (no `gh`, signed out, or a token without the right to star)
  it opens rlx's GitHub page in the browser and says "Opened rlx on GitHub. Thank you!", or,
  where no browser can open (over SSH), gives the address. After the page opened, rlx asks
  nothing for 30 days, and then only if `gh` says rlx is not starred.
- ✕, or the 30 seconds running out: no ask for 8 days, then at the next good moment.
- Once rlx is starred, it never asks again, and never asks `gh` again.

**When it asks.** At most once each time rlx is opened, at one of these moments:

| Moment | When |
|---|---|
| A win | a task reaches done on a board, once at least 3 have since rlx first saw this home |
| An update | rlx was updated, once no other toast has shown for about 10 seconds (the update's own notes included); not after an update whose reopen said a warning or an error, nor when toasts still show a minute on |
| A calm moment | every agent comes to rest (waiting, or exited) with nothing that needs you, after 30 minutes of agent work; an agent at a usage limit, paused or unknown is no calm moment |
| The 5th day | the 5th distinct day rlx was opened |

And only when all of these hold: rlx is not starred; the setting is on; it is not resting; rlx
first saw this home at least 2 days ago; no CI, and rlx runs at a terminal; silence mode is off;
nothing needs you; no dialog is open; rlx opened at least 2 minutes ago (not for an update).

**What it calls.** `gh` alone, and only on `github.com` whatever `GH_HOST` names:
`gh api --hostname github.com /user/starred/AISquare-Studio/rlx` to see whether rlx is starred
(at most once a day, just before an ask shows), and the same with `--method PUT` to star it,
each with a 10-second limit and never a prompt. Nothing is sent to rlx or AISquare: what rlx
knows of the star stays in `star.json` in rlx's home ([the layout](home-layout.md)).

**Turning it off.** App settings ▸ Display ▸ *Ask for a GitHub star now and then*
(`[ui] ask_for_star`). Off, rlx never asks and never calls `gh` for it. It still notes each
day it is opened in `star.json`, so the 5th day counts once it is turned back on.

For testers, a hidden command shows and resets the state: `rlx star status` (with `--json`, one
object, including whether rlx may ask now and why not) and `rlx star reset` (`--now` also takes
the first use 3 days back and lifts the 2 minutes, so the next good moment asks).

## Your week, pointed out (SHR1)

Like the star ask, never a need: no bell, no needs-you row or mark, no phone push, no tray badge.
A small card in the corner says what got done in a week and has three answers: *See your week*,
*Not now*, *Don't ask again*. It says nothing of sharing, which is a folded part of the page.

It shows only at a milestone, found when the agents have come to rest or 2 minutes after rlx opened
with none at work, and then at your next key or click, so never while you are away: the most
agent-hours of any week (with 3 weeks before it to beat), a round number of agent-hours in all (100,
250, 500…), a month just over, or your first full week. Each milestone is said once. And only when
all of these hold: the setting is on; at least 30 days have passed since the last one, and 7 since
the star ask; rlx first saw this home at least a week ago; silence mode and power saver are off;
nothing needs you; no dialog is open. *Not now* rests it 30 days, a second in a row 180, and after a
third rlx does not point it out again. No answer rests it 30 days and counts for nothing.

The figures are read from this machine alone, and nothing is sent: what rlx knows of the answers
stays in `share/share.json` in rlx's home. Opening the page (⚙ Settings ▸ Your week) counts your
merged pull requests through `gh`.

**The agent of *Make it your own*** is started by a click and opens nothing by itself: a page opens
only in a turn you started by typing in its pane, with a message that tells it to and says nothing
else (*post it on LinkedIn*), within 10 minutes. When it has made something, one toast says so.

**Turning it off.** *Don't ask again* on the card, or App settings ▸ Display ▸ *Point out a week worth
a look* (`[ui] offer_your_week`). The page stays in Settings.

## What's new after an update (WN1)

Never a need either: no bell, no needs-you row or mark, no push, no toast, no badge, and nothing left
behind that says "unread". After an update into a release that has notes, a dialog with at most five
highlights opens once, as rlx starts, and closes with Escape or *Got it*.

It gives way to everything: another dialog, a card that asks something, an agent that waits for you,
a pane or a field you have begun to type in, any key or press in the last 3 seconds, and a window it
does not fit whole. It looks for its moment for a minute after the start; not shown, it is not counted
as shown, and the next start tries again. In a run where it opened, the star ask does not come for the
update too.

Its small scenes are calm as well. One plays once, for ten seconds at most, and rests on its last
picture; none blinks, and none starts by itself after the first. With power saver on, or animation
off, nothing moves.

**Turning it off.** App settings ▸ User preferences ▸ *Show what's new*
(`[ui] show_whats_new`). *What's new* stays in Settings and in the command palette while the
release has notes. How to write them: [What's new](whats-new.md).

## A pull request that adds a kind

1. **Is it a need?** Did rlx itself fail, and must a person act? If an agent merely waits, or
   another agent acts on it, it is no need: say it where its own surface is (a feed line, a
   chip, Work), not in the lane.
2. **Name it in `services/needs.py`.** Add the constant to `needs.KINDS` at its place in the
   lane, and to `needs.AGENT_KINDS` (one fleet row raises it) or `needs.PROJECT_KINDS` (one row
   for the project). Read it off what the fleet already derived: no new pane, store or network
   read per tick.
3. **Decide if it rings.** Add it to `needs.RINGS` only if its arrival is rlx failing in a way a
   person must act on now. Once per flip, never on the first frame.
4. **Word its row.** What happened, then `needs.ACTION` and what for, in plain words and no
   command. Check it whole at 100 columns and its short form at 70 to 80.
5. **Draw it calmly.** The needs-you dot, or the mark the sidebar's row already shows for that
   state, in theme-derived colours. No new badge, highlight, count or unread mark.
6. **Say what silence does with it** (`needs.drawn`), and whether its critical-only choice
   still hears it: every kind is critical (`needs.CRITICAL`) unless taken out there by name.
7. **Add its row to the table above.** `tests/test_relax_principle_doc.py` fails for a kind in
   the code that this page does not name, and for a row whose "Rings" or "Raised by" disagrees
   with `needs.RINGS`, `needs.AGENT_KINDS` or `needs.PROJECT_KINDS`.
8. **Test every surface:** it shows and clears in the lane, the sidebar's marks, `fleet ls` and
   `board -w` alike, and it rings once per flip, or never.
