# Low-resource mode (OA4): design

Status: **design for the owner's approval.** Nothing here is built yet. OA4 is a P2 owner ask
in the 0.10.3 handoff (row OA4 and "OA4, a proposed layout"). The owner's GO of 2026-12-03 says
to write this design doc first. The mode ships behind App settings ▸ Experimental, and stays
there until the owner has tried it in the sandbox kit and confirmed it.

Code references are to rc/0.10.3 at `ab6178bb`. Paths are under `src/aisquare/`.

## What it is, in one paragraph

Developers on a shared Mac asked for this: while they are in meetings, rlx's fleet should leave
the machine room to breathe. Low-resource mode runs during work hours, switched on by hand or
by a schedule, and works in three steps:

1. **Guard new spawns.** It keeps a share of CPU and RAM free, 50% and 50% by default, as the
   guard for new spawns. Gated test runs wait for it and run on one worker (section 2).
2. **Ask the managers.** If the machine still stays over that limit, it asks the project
   managers to bring their active agents down.
3. **Reduce.** If that hasn't worked after a few minutes, it keeps one agent active and pauses
   the others (or stops them, if the owner prefers). It pauses each one only at a safe point.

When the window ends, it resumes what it paused. The person sees only quiet feed lines and one
small mark. There is no bell and no red.

## 1. Settings and UI

The owner's proposed layout, kept with one change: a stepper slider, because `cli/ui` has no
slider widget today. The reason is under "Keep free".

### App settings ▸ Experimental

The new row sits in `ExperimentalSection` (`cli/ui/views/settings_captain.py`), after the
captain and Remote rows, and is built the same way: a compact Checkbox, a dim "about" line, an
immediate save, and an undo through the page's `kept(...)`.

```text
[x] Low-resource mode  ▸
    Keeps part of this Mac free while you work: fewer agents, paused at safe points.
```

The ▸ opens a small sub-section in place, under the row. It folds like the agent settings'
Advanced section, and the captain row's agent Select is the precedent for a control under a
row.

```text
    Keep free      CPU  ◂━━━━━━━━━●━━━━━━━━▸  50%
                   RAM  ◂━━━━━━━━━●━━━━━━━━▸  50%
                   7 of 14 CPUs, 24 of 48 GB stay free for you
    When           (•) By hand   ( ) On a schedule
                   Mon Tue Wed Thu Fri [Sat] [Sun]   09:00 – 17:00
    If agents stay over the limit
                   ask the managers, then after [10] minutes keep one agent
                   active and  [pause ▾]  the others
```

- **Keep free.** Two sliders, CPU % and RAM %, from 10% to 90% in steps of 5. Each has a sticky
  detent at 50%, the default:
  - Keys: ←/→ step by 5, and Home returns to 50. A step that would cross 50 stops there first,
    and the next press goes on past it.
  - Mouse: a drag snaps to 50 within ±3 points.
  - The value shows "50% (default)" at the detent.

  `cli/ui` has no slider, so this is one small widget, built in the UI task (T7). If the
  widget isn't wanted, the fallback is a number field per value (`CommitInput`, as "max agents
  per project" is today) with the same range and step. It loses the detent, so the slider is
  the recommendation.
- **The line under the sliders** says what the settings mean on this machine:
  - CPUs: `round(cpus × keep%)` of `cpus`, from `os.cpu_count()` as `core/load.py` reads it.
  - GB: `keep% × total` of `total`, from `hw.memsize` on macOS or `MemTotal` on Linux, as
    `core/memory.py` reads them.

  With the owner's Mac at 14 CPUs and 48 GB, that reads "7 of 14 CPUs, 24 of 48 GB stay free
  for you". Where a figure can't be read, the line says so: "RAM can't be read on this system"
  on native Windows, whose `headroom()` is `UNKNOWN`.
- **When.** By hand (the switch alone), or on a schedule:
  - Days, plus a start and end time in local time.
  - An end earlier than the start is an overnight window, e.g. 22:00 – 06:00.
  - One window to start with. A list in the config allows more later without changing the
    shape.
  - Each start and end is one quiet feed line (section 4).
- **If agents stay over the limit.** The managers are asked first (section 3). After N minutes
  (default 10), rlx keeps one agent active and pauses the others (default) or stops them.
  - Choosing "stop" shows a dim note: "stop releases their claims; pause keeps them".
- **Where it can act.** A dim line under the sub-section: "Asks and pauses while rlx is open, or
  its service or watcher runs." The guard needs none of them; see "Who runs the loop". The line
  shows no command, by product rule R13.
- **Not available.** On a system where neither the CPU load nor the RAM can be read (native
  Windows today), the Checkbox is greyed with the reason, as the captain row is when an
  environment variable forces it.

### The config it saves

The mode has its own table, plus the Experimental flag. Each save goes through `save_config()`
as the Experimental rows save today.

```toml
[experimental]
low_resource = false

[low_resource]
keep_cpu_percent = 50      # 10..90, step 5
keep_ram_percent = 50      # 10..90, step 5
when = "hand"              # "hand" | "schedule"
schedule = [{ days = ["mon", "tue", "wed", "thu", "fri"], start = "09:00", end = "17:00" }]
ask_minutes = 10           # grace after the managers are asked
then = "pause"             # "pause" | "stop"
margin_percent = 10        # hysteresis: how far under the limit counts as calm again
```

"By hand" means that the switch, while on, is the window. "Schedule" means the switch arms the
schedule, and the window is open only inside it.

### The mark in the bottom area

While the mode's window is open, a small mark sits among the status marks at the bottom of the
sidebar (`OthersSection` in `cli/ui/sidebar.py`), beside OA2's silence mark wherever OA2 places
it. The app's `ShellFooter` shows key bindings only, so the status marks live there.

- The mark is `◐ low-resource`, in muted text, theme-derived, never red or yellow.
- While the mode is asking or holding agents paused, it adds a count: `◐ low-resource · 3 paused`.
  It stays in the same calm colour.
- A click opens App settings ▸ Experimental with the row's sub-section open. It is an
  `Activatable` row like `SettingsRow`, whose `message()` names the page.
- Its tooltip says the window, e.g. "until 17:00", and the last reading, e.g. "CPU 38% free,
  RAM 51% free".

## 2. The decision loop

### Readings

All readings go through one new seam, `services/low_resource.reading()`. It returns free CPU %,
free RAM %, the time of the reading, and whether each part is known. Every decision reads that
seam, so the sandbox kit can stub it (section 6). Under it:

| Reading | Source today | Use |
|---|---|---|
| CPU free % | `core/load.cpu_load()`: 5-minute load average per logical CPU, `os.getloadavg()[1] / os.cpu_count()`. Not on win32. | `100 × max(0, 1 − load5/cpus)` |
| RAM free % | `core/memory.headroom()`: on macOS, free + inactive + speculative pages and `hw.memsize`, plus pressure; on Linux, `MemAvailable` / `MemTotal` and PSI | `100 × available / total`. Critical pressure counts as over, whatever the %. |
| Linux CPU pressure | `core/load.py`, `/proc/pressure/cpu` `some avg60` | Over when ≥ `busy_cpu_psi`, as admission reads it |
| macOS thermal | `core/load.py`, `notifyutil` thermal level | `heavy` or worse counts as over, as admission reads it |
| Per agent | `services/fleet_top.sample()`: CPU % of one core summed over the pane's process tree, RSS, from one `ps` | Who to pause, and how much a pause should free (projection) |

**PL9 comes first, and is built.** PL9 (task #20, PR #765 at `ef80e690`, in review) makes
`fleet gate` CPU-aware. On rc it waits on memory only. As built, `wait_for_room` in
`services/fleet.py`:
- reads memory and the CPU every 5 s (`GATE_POLL_SECONDS`), until both have room or
  `[fleet] test_gate_wait_minutes` (default 15) pass;
- reads the CPU with `core.load.cpu_signals` at `busy_thresholds(settings())`, the thresholds
  spawn admission uses: the 5-minute load per CPU at `busy_load_per_cpu`, and Linux's CPU
  pressure at `busy_cpu_psi`;
- at the bound, **with memory still short**, runs nothing and exits 75 (`GATE_EXIT`);
- at the bound, **with only the CPU still busy**, runs the command anyway and says so once
  (`cpu_busy_at_the_bound`): "a slow run beats none";
- passes a reading it can't take, as admission does.

A gated pytest also gets at most `[fleet] test_gate_workers` xdist workers (default 3; 0 for no
cap), through `cap_test_workers`. The mode reuses all of it: task T1 is PL9 itself.

An unknown reading is never "over", the rule `core/load.py` already keeps. If both readings are
unknown, the mode can't act, says so once (section 4), and only the spawn guard's memory half
stays in force where it can read.

### The guard: stricter thresholds while the window is open

The spawn guard applies the moment the window opens. It needs no loop: admission evaluates the
window from the config and the clock at spawn time.

- **CPU.** `busy_load_per_cpu` becomes `1 − keep_cpu_percent/100`, so 0.5 at the default,
  where it is 1.0 today. The busy hold (`_admit_by_load`) then holds new agents while the
  machine has less than 50% CPU free.
- **Memory.** The memory floor becomes `max(min_free_mb, keep_ram_percent × total)`: 24 GB at
  the default on a 48 GB Mac. Admission then refuses spawns below it, with the refusal code
  `capacity_memory`. The window changes only the value `_memory_floor` starts from, so its rule
  stays: within 5 minutes of a memory refusal, the floor is 512 MB higher.
- **Floor.** `busy_floor` becomes 1. A project with no live agent may still start one, so a
  project can always get its first agent (usually its manager). Every agent after that is
  checked against the stricter thresholds.
- **`fleet gate`.** T3 moves the gate through PL9's three seams:
  - `busy_thresholds`, the one place that moves admission and the gate together, so the CPU
    line is 0.5 per CPU for both;
  - `gate_floor()` (`test_gate_mb`, else `min_free_mb`), raised to the window's RAM floor;
  - `test_gate_workers`, down to 1 through `cap_test_workers`.

  The gate keeps PL9's rule at the bound, so in a window the two halves act differently:
  - **CPU:** a gated run waits up to `test_gate_wait_minutes` (15) for the CPU to be over 50%
    free, then runs anyway, on one worker. The window delays and narrows test runs, but it
    doesn't keep the CPU free of them.
  - **Memory:** a gated run that still finds under 50% RAM free at the bound runs nothing and
    exits 75. On the owner's Mac RAM read about 50% free at 01:47 and 55% at 04:13 on
    2026-12-03, so refusals would be common.

  Whether test runs should be held for the CPU as well is open question 5.
- **The refusal says why**, in the hold's own words, plus "low-resource mode keeps 50% CPU free
  until 17:00". `fleet capacity` shows the mode's thresholds beside the normal ones.

Unchanged: manager spawns and live 1:1 replacements still skip the busy hold, as they do today,
and resumes still pass only the memory floor and the fleet cap (`admit=True`,
`auto_admit=False`).

### Hysteresis

The loop runs once a tick, 60 s by default (the watcher's `interval_seconds`). It keeps a small
state in `team_meta` (`low_resource:state`), so asq, the service and the watcher see the same
state.

```text
CALM ──(over for 3 ticks)──▶ OVER ──(asked, ask_minutes pass, still over)──▶ REDUCING
  ▲                            │                                               │
  └──(calm with margin for 5 ticks)◀──────────────────────────────────────────┘
```

- **Over** means CPU free < keep **or** RAM free < keep, or critical memory pressure, or Linux
  CPU pressure or macOS thermal over its line.
- **Calm with margin** means CPU free ≥ keep + margin **and** RAM free ≥ keep + margin. The
  margin is 10 points by default, so 60% free at a 50% setting.
- Between the two lines the state stays where it is. Entering over takes 3 ticks and leaving
  takes 5, so one spike or one dip never flips it. The CPU figure is a 5-minute average, which
  already smooths it.
- **Projection while reducing.** load5 lags several minutes behind a pause, so after each pause
  the loop doesn't wait for load5 to catch up. It subtracts the paused agent's sampled CPU and
  RSS from the last reading and works from that projection until the next real reading shows at
  least as much free. Then the real reading takes over again. This keeps the loop from pausing a
  second agent that wasn't needed.
- **One pause per tick, at most.** Each pause is followed by a re-read.

### What "active" means here, and how OA7's rule fits

There are two different questions, with two answers:

- **For the resources this mode counts,** an agent is active when it has a process: the fleet's
  `PROCESS_STATES` (working, waiting, attention, limited, unknown). A paused agent has no
  process and uses no CPU or RAM, so it is not active here. A limited agent has a process (and
  RAM) while it waits for its reset, so it is active here, and is the first to be paused.
- **For "never a second manager",** OA7's rule stands unchanged: a live, paused or limited
  manager is the project's manager. The mode never spawns, so it never meets that question.
  When it pauses a manager, the project still has that manager, paused, and the spawn dialog
  then opens on (none), by OA7.

### Which agent stays active, and in what order the rest pause

The plan is made once, when the loop enters REDUCING, and made again only if the set of agents
changes. Every project's agents on this home are read in one pass, with `read_listings` and
`list_agents_many` (`services/fleet.py`).

**The keeper**, the one agent that stays active, is the first of these that exists:

1. an agent the owner resumed by hand during this window (the owner has chosen it);
2. an agent `working` on a claimed (`doing`) task, the most recently active first;
3. an agent `waiting` that holds a `doing` claim, the most recently active first;
4. the manager of the project with the most open tasks.

The keeper is the agent most likely to finish useful work soon. A coder keeps its standing
cycle (`task next`) while its manager is paused, so it can move its task to review and pick up
the next one without the manager.

**The others pause in this order,** the heaviest first within each step (by sampled CPU, then
RSS). Each step frees what costs least to lose:

1. **limited:** parked at its prompt until a reset, doing nothing (a safe point, below);
2. **waiting with no claim:** idle, with nothing to finish;
3. **waiting with a claim:** between turns;
4. **managers that are waiting:** a manager is mostly idle; its coordination waits until the
   window ends. A hub's managers come last in this step (below);
5. **working agents:** only at their next safe point (below).

The loop stops as soon as the machine is calm with margin, by projection or reading. It also
stops when only the keeper is left active, which is the owner's "at most one agent stays
active", or when every agent still active is one the mode never pauses (next section). Then
the "can't reach the target" line says so (section 4).

**A hub's managers.** Under a hub (`AISQUARE_TEAM_HUB`), several fleet projects share one
board, and each fleet's manager reads it. A manager there may be paused, in step 4, but after
every manager that isn't on a hub, since its pause stops coordination for every project on the
hub. The ask doesn't depend on it: each project's request carries its `project_id`, so it
reaches that fleet's own manager on the hub (`watch_event`, `_for_its_fleet`). At the end, a
hub's managers resume first of all. For keeper rule 4, a hub counts as one project with the
open tasks of all its projects.

### What is never paused

- **The captain.** `bulk` already skips it, and it lives on the home board.
- **An agent mid hand-over:** its session is marked `team.HANDOVER_STATE` within
  `fleet.HANDOVER_GRACE`, the same predicate OA7 uses. It is skipped until the hand-over ends.
- **An agent in `attention`:** it is waiting on the person (a permission or a question), and a
  pause would throw that prompt away. It uses next to no CPU.
- **An agent in `unknown`:** tmux couldn't say what it is doing, so there is no safe point to
  find. It is skipped but still counted as active, so the target of one active agent can be
  out of reach, and the "can't reach the target" line then says so.
- **An agent not at a safe point** (below). It is asked to reach one, never killed.
- **An agent with background work:** a `run_in_background` Bash or a background subagent of
  Claude Code's, or an exec session of Codex's, as `hooks._background_work`
  (`services/hooks.py`) reads them for the before-limit hand-over. A pause kills its window,
  and with it that work.
- **The keeper,** and any agent the owner resumed by hand during this window.
- **Another home's agents.** This home can't see them. Their load counts in the reading,
  though; see the risks.

**A manager mid-merge** is covered by the safe-point rule. A `gh pr merge` in the foreground
means the manager is `working`, and one in the background is background work.

### Safe-point pause (a build requirement)

Today `pause_agent` types `/exit`, waits its 5 s grace, then kills the window, whatever the
agent is doing. For Codex, `_exit_withheld` kills it at once when it is mid-turn. No guard
exists for a running turn, a commit or a test. So the mode adds one (task T4):

- **Pause only an agent at its prompt:** state `waiting`, or `limited` (parked at its prompt
  until its reset), with no draft and no dialog (the readiness `nudge_manager` already checks),
  and no background work.
- **A limited agent the mode pauses** doesn't come back at its reset. It resumes only at the
  window's end, with the rest of the ledger.
- **A `working` agent the plan names** first gets a board note addressed to its label, kind
  `note`. It arrives in the agent's next delta and says: "low-resource mode: finish your current
  step (commit or stash), then end your turn; rlx pauses you at your prompt." The loop pauses it
  when it next reads `waiting`.
- **The bound:** if the agent hasn't reached a safe point after `2 × ask_minutes`, it is left
  running for this window and named in the summary line. It is never killed.
- **"Stop"** uses the same safe point. It goes through `fleet stop`'s path, so the agent's
  claims are released, which is the difference the setting's note explains.

### How the window ends, and what resumes

- **End:** the schedule's end, the switch turned off, or the Experimental flag cleared. The
  guard lifts at once.
- **What resumes:** only what the mode paused. Its ledger, `team_meta`
  `low_resource:paused`, lists the agent ids it paused. An agent the owner paused by hand is
  never resumed by the mode, because it isn't in the ledger.
- **Staggered:** one agent per tick, managers first (a hub's first of all), so each project's
  manager is back before its workers. A resume storm at 17:00, with the person still at the machine, would be the
  opposite of the mode's point. Each resume goes through `restart(..., verb="resume")` with
  normal admission (the memory floor and the fleet cap). A refused resume is retried on the next
  tick.
- **A paused agent whose task closed** in the meantime has its pause ended instead, as `bulk`
  already does.
- **Calm returning mid-window resumes nothing.** The paused agents wait for the end. That keeps
  the mode from flapping through a meeting. The owner can resume any agent by hand, which makes
  it owner-kept for the rest of the window (keeper rule 1).
- **After sleep:** a Mac that slept through the end time ends the window at the first tick after
  it wakes.

### Who runs the loop

There is one actor per home. The tick is a look in the watcher (`Watcher.look_all` in
`services/watch.py`, one watcher per home under its lock, 60 s ticks), a `Part` in the rlx
service (`ServiceHost`), and a step in asq's 30 s housekeeping. Each takes a lease in
`team_meta` (`low_resource:lease`, its holder and an expiry three ticks ahead) before it acts,
so two asq instances, or asq plus the service, never both act. If none of them runs, the guard
still holds (it is read at spawn time), but nobody asks and nobody pauses. The settings line
says so.

## 3. The manager protocol

### The message

When the loop enters OVER and the managers haven't been asked in this episode, it sends one
request per project that has active agents. It uses the existing structured-request channel:
`team.watch_event(board, text, urgent=True, project_id=...)` with a detail file, followed by
`nudge_manager`. That is the pattern `capacity_freed` uses (`services/watch.py`): a 0600 JSON
detail file plus one line on the board. The nudge never types over a draft or a running turn,
and a busy manager gets the line at the end of its turn. `urgent=True` because a manager on the
`schedule` wake policy would otherwise hear only at its next pass, up to 15 minutes later.

The line the manager reads:

```text
low-resource: the machine is over its limit (CPU 31% free, RAM 44% free; keep 50% / 50%).
Bring rlx-0-10-3-2 to 1 active agent by 14:20; after that rlx pauses tester-1 and coder-3
at their next safe point. Details: (detail file path)
```

The detail file holds the whole plan, so the manager can act without guessing:

```json
{
  "kind": "low_resource",
  "reading": {"cpu_free": 31, "ram_free": 44, "at": "2026-12-04T14:10:00-05:00"},
  "keep": {"cpu": 50, "ram": 50, "margin": 10},
  "window": {"until": "17:00", "source": "schedule"},
  "machine": {"active": 7, "target_active": 3},
  "project": {"active": ["manager", "coder-1", "coder-3", "tester-1"], "target_active": 2,
              "would_pause": ["tester-1", "coder-3"], "then": "pause", "deadline": "14:20"},
  "keeper": {"project": "rlx-0-10-3-2", "label": "coder-1"}
}
```

### Who decides, across several projects

rlx decides, not the managers between themselves. The loop sees every project on the home in
one read, so it computes one plan for the whole machine: the keeper, the pause order and the
projection. It then hands each manager only its own project's share, plus the machine-wide
count for context. Managers never have to agree with each other: their shares already add up to
the target. This keeps OA4 free of any negotiation protocol.

### What a manager does with it

The text goes into the manager's standing instructions in `core/harness.py`, beside its
`fleet-paused` rule:

1. **Spawn nothing new** while the request stands. The guard would hold it anyway.
2. **Bring the project to its share** by the deadline, in the cheapest way it knows:
   - stop finished workers (testers and reviewers whose verdict is in);
   - tell a busy worker to reach a safe point and end its turn;
   - pause a worker itself with `fleet pause <label>`, the single-agent pause this design adds
     to the CLI (task T4). `pause_agent` already exists in the service; the CLI has only
     project-wide pause today.
3. **Choose different agents if it knows better.** rlx counts the result, not which agents went.
   If the project is at its share by the deadline, rlx pauses nothing there.
4. **Optionally reply** with a board note of kind `note` saying what it did. rlx doesn't wait
   for one. Not kind `result`: that is a manager wake kind (`MANAGER_WAKE_KINDS`), so on a
   shared board each reply would wake the other managers, the cost this section avoids. A
   `note` rides along as info.

One request per episode, and at most one reminder. If the machine is still over after a full
REDUCING pass, which happens when the load isn't rlx's, the loop sends nothing more. Asking
costs tokens and CPU too.

### Overlap with OA5

OA5, the agent communication protocol, would carry this as a group message to every manager on
the home, read when convenient, with nothing typed into a session. The minimal form here needs
none of that. It is a watch event plus a detail file, on channels that exist at `ab6178bb`. When
OA5 lands, the same payload becomes an OA5 message, and the loop's decision logic doesn't change.

## 4. What the person sees (relax principle)

The mode is the owner's own setting, working as asked. Nothing in it is rlx failing, so nothing
in it rings, turns red or enters the needs-you lane.

- **Feed lines,** kind `notice`: `team.hook_notice`, one of `HUMAN_BOARD_KINDS`, which never
  reaches an agent's delta, never wakes anyone and never rings. One line each, at most:
  - start: "Low-resource mode on until 17:00: keeping 50% CPU and 50% RAM free";
  - asked: "Low-resource: asked 2 managers to bring their agents down (CPU 31% free)";
  - each pause: the existing ⏸ `agent_paused` line, which wakes nobody;
  - reduced: "Low-resource: 1 agent active (coder-1), 4 paused";
  - can't reach the target: "Low-resource: still over the limit, mostly from other programs;
    rlx is at 1 active agent". Where the agents left are ones the mode never pauses, it names
    them instead: "rlx is at 3 active agents: 1 it can't read, 1 asking a question". Said once per
    window.
  - end: "Low-resource mode off: resuming 4 agents".
- **The mark** in the sidebar's status area (section 1), muted.
- **Never:** the terminal bell, a 🔔 or OA3's dot, a toast that stays, a red or yellow colour,
  or a needs-you row.
- **The one exception the principle allows:** a resume at the end that rlx itself couldn't
  complete after it retried until the next window would start. Here rlx failed and a person
  must act, so that agent gets the normal attention treatment, with the reason.

## 5. Risks

| Risk | What could happen | What the design does |
|---|---|---|
| Killing work | `pause_agent` kills the window 5 s after `/exit` whatever runs, and Codex at once mid-turn. A paused agent loses its turn. | Safe-point pause only (section 2). A working agent is asked, never killed. |
| Pausing mid-commit or mid-test | A half-written commit, or orphaned pytest-xdist workers. The 2026-11-27 incident had multiprocessing children that outlived their parent. | A foreground command means `working`; a background one is background work. Neither is paused. `fleet gate` runs count as working. |
| Test runs in a window | CPU: PL9 runs a gated test after `test_gate_wait_minutes` (15) whatever the load, so tests still take CPU in a window. Memory: under the window's RAM floor at the bound, a gated run is refused (exit 75), which on a busy Mac is often. | In a window a gated pytest runs on one worker. Whether the CPU should hold tests as memory does is open question 5. |
| The shared Mac (ws2 and the person's own apps) | Load from another home's fleet or from meeting software shows in the reading, but this home can't reduce it. The mode would pause everything chasing a target it can't reach. | It never goes below one active agent (the keeper), says "mostly from other programs" once, and stops asking. Two homes each running the mode both reduce, each acting only on its own agents. |
| Flapping | Pausing and resuming through a meeting. | Over for 3 ticks, calm with a 10-point margin for 5 ticks; nothing resumes until the window ends; one pause per tick with projection. |
| A manager ignores the request | No reduction. | Step 3 acts after `ask_minutes`, whatever the manager did. |
| Claims held while paused | A paused agent's claims are leased for 100 years (`PAUSED_LEASE`), so nobody else takes its task during the window. | That's intended for a work-hours window. "Stop" releases claims for owners who prefer that. |
| Two actors | asq twice, or asq plus the service, both pause. | One lease per home (section 2). |
| Load average lags | load5 takes minutes to fall after a pause, so the loop over-pauses. | Projection from `fleet_top.sample()` per agent. |
| Clock: DST, sleep, time zones | A window missed or doubled. | Local time, evaluated each tick from the config; overnight windows handled; an end passed during sleep ends at the first tick after wake. |
| Windows | No `os.getloadavg`, and `headroom()` is `UNKNOWN` on native Windows. `fleet_top`'s `ps` reads `None`. | The mode is unavailable there, with the reason on the row. Unknown is never over, so it never pauses blind. Windows support waits for a reading. |
| Linux | `ps` `pcpu` is a lifetime average, not ~1 minute as on macOS, so the projection is weak. | On Linux, project from RSS and the agent count; CPU PSI and `MemAvailable` are good machine readings. |
| WSL | Memory reads the VM's limit, not the host's. | Said in the row's line: "of the WSL machine's 16 GB". |
| Paused managers miss news | Tasks reach review with nobody to act. | Accepted for a low-resource window. Resume brings managers back first, and their next delta carries what they missed. |

## 6. The trial in the sandbox kit

The owner tries the mode in the sandbox kit (`~/rlx-try`, the owner's own) before it leaves
Experimental. This design changes nothing in the kit. The build only provides the seam the kit
stubs.

**The stub.** The kit's demo mode already puts a `sitecustomize` on `PYTHONPATH` that patches
modules as they load, which is how its mock accounts work, and it runs `seedclock/` for the
clock. The trial needs two more patches there, which the owner or the hub adds to the kit:

- `services.low_resource.reading` answers from a small JSON file in the kit root, which the
  owner edits during the trial. For example: CPU free 31, RAM free 44, or unknown.
- `services.fleet_top.sample` answers per-agent figures from the same file, so the projection
  can be watched.

**What the owner checks,** in order, in the kit's demo fleet:

1. The Experimental row, its sub-section and the sliders: the 50% detent, Home back to 50, and
   the line "7 of 14 CPUs, 24 of 48 GB" from the stub's figures.
2. **By hand, on:** one start line in the feed, and the mark appears. With the stub over, a new
   spawn is held, and the refusal names the mode.
3. **Stub over for 3 ticks:** each demo manager gets one `low-resource:` watch line. Its detail
   file holds the plan. One "asked" line in the feed. No bell, no red, no needs-you row.
4. **`ask_minutes = 1` for the trial:** after a minute, agents pause one per tick at safe
   points, in the order of section 2.
   - A stub agent held `working` isn't paused until it reads `waiting`.
   - An `attention` one is never paused.
   - The keeper stays.
5. **Stub calm:** nothing resumes while the window stays open.
6. **Switch off:** the paused agents resume one per tick, managers first, with one end line.
   An agent the owner paused by hand before the trial stays paused.
7. **Schedule:** with `seedclock` at 08:59, the window opens at 09:00. At 17:00 it ends and
   resumes. A 22:00 – 06:00 window opens across midnight.
8. **"Stop" instead of pause:** claims are released and nothing resumes at the end.
9. **Stub unknown,** as on Windows: the mode says it can't read the machine, and pauses
   nothing.

It stays Experimental until the owner confirms each item.

## 7. Task split for the build

Each task is one PR, behind the Experimental flag, with its own tests. The order is the
dependency order. PL9 is first because the CPU half of the guard needs it.

| # | Task | Size | Acceptance |
|---|---|---|---|
| T1 | **PL9:** CPU-aware `fleet gate`, plus a default test-worker cap. **Done in #765** (task #20, head `ef80e690`, in review). | S | As built: `fleet gate` reads every 5 s until memory has room and no CPU signal is busy at admission's thresholds (`busy_load_per_cpu`, and `busy_cpu_psi` on Linux), for up to `test_gate_wait_minutes`. At the bound, memory still short: nothing runs, exit 75. Only the CPU still busy: the command runs anyway, said once. Unknown readings pass. `test_gate_workers` (default 3) caps a gated pytest's workers. Tests with stubbed readings (`tests/test_fleet_gate_cpu.py`). |
| T2 | Settings, the window and the reading seam | S | `ExperimentalSettings.low_resource` and a `[low_resource]` table (validated ranges, steps of 5). `services/low_resource.window(config, now)` covers by hand, a schedule, overnight windows, DST and an unknown time zone. `reading()` returns CPU and RAM free % with known/unknown flags. Both are table-driven tests. No behaviour change while off. |
| T3 | The guard | S | While the window is open, admission applies `busy_load_per_cpu = 1 − keep`, a memory floor of `max(min_free_mb, keep × total)` (keeping `_memory_floor`'s 512 MB margin after a refusal) and `busy_floor = 1`. `fleet gate` follows through PL9's three seams: `busy_thresholds` (admission and the gate together), `gate_floor()` raised to the window's RAM floor, and `test_gate_workers` down to 1 (`cap_test_workers`). The refusal names the mode and its end. `fleet capacity` shows both sets of thresholds. Manager spawns, live replacements and resumes are unchanged. Tests over the window edges, including a gated `-n auto` run capped to 1 in the window and to 3 outside it. |
| T4 | Safe-point pause, plus a single-agent `fleet pause <label>` | S | `pause_agent(..., safe_point=True)` refuses unless the agent is `waiting` or `limited`, with no draft, no dialog and no background work (`hooks._background_work`), and says why. The CLI takes a label and keeps the project-wide forms. Tests: working, attention, unknown, background Bash, mid hand-over and Codex mid-turn are each refused; waiting and limited are paused. |
| T5 | The loop: lease, hysteresis, plan and the ask | M | One lease per home across asq, the service and the watcher. CALM → OVER after 3 over ticks, back after 5 calm-with-margin ticks. The plan names the keeper and the pause order (section 2) from `read_listings` and `fleet_top.sample()`. One `watch_event` per project with active agents, urgent, with its `project_id` (so under a hub it reaches that fleet's manager) and the 0600 detail file, plus `nudge_manager`, sent once per episode. The manager's cycle text (section 3) is added in `harness.py`. Feed lines are kind `notice` only. Tests drive the stubbed reading through a whole episode. |
| T6 | Reduce and end | M | After `ask_minutes`, at most one pause (or stop) per tick, at safe points, with projection and the ledger. A working agent gets the addressed note and is paused when it reads `waiting`, or skipped after `2 × ask_minutes`. Never the captain, attention, unknown, a hand-over, the keeper or an owner-kept agent; a hub's managers last among managers. A limited agent the mode paused stays paused past its reset. At the end, ledger agents resume one per tick, managers first (a hub's first of all), through normal admission, with retries. The end line and the "other programs" line are each said once. Tests for each rule. |
| T7 | UI: the row, the sub-section and the mark | M | The Experimental row with its ▸ sub-section; a small stepper slider widget with a sticky 50% detent (Home, crossing, snapping to 50 within ±3); the "N of M CPUs, X of Y GB" line; the When fields; the "If agents stay over" fields; the stop note; greyed with the reason where the machine can't be read. The sidebar status mark is muted, with a count while holding, and a click opens the row. Headless tests at 80×24 and in light and dark themes, theme-derived colours only, no shell commands in the text. |
| T8 | The kit seam and the trial | S | `reading()` and `fleet_top.sample()` are the only readings the loop uses, so the kit's `sitecustomize` can stub them. A short note for the kit's owner names the two patch points and the JSON shape. Then the owner's trial (section 6). No change in `~/rlx-try` from this repo. |

**Not in the split:** OA5's channel, which the ask moves to once OA5 lands, and a per-agent
"keep active" pin in the agent's row (keeper rule 1 covers it through a manual resume). Nor
is any change to the roles' cycle text for the worker cap: PL9 caps the workers in the gate
itself, and names the cap in one line when it lowers an explicit `-n`.

## Open questions for the owner

1. **The keeper:** "the agent working on a claimed task, most recently active", or would you
   rather always keep one project's manager? The second keeps coordination but does no work
   itself.
2. **Calm mid-window:** should paused agents stay paused until the window ends (the design's
   answer, which avoids flapping), or resume early once the machine has been calm for, say,
   15 minutes?
3. **`attention` agents:** never paused (the design), or paused after a long wait? A permission
   prompt held through a two-hour meeting does nothing, but pausing it throws the prompt away.
4. **Manager spawns under the guard:** exempt, as they are from the busy hold today (the
   design), or held like any other spawn while the mode is on?
5. **Test runs in a window: held for the CPU, or only delayed?** As PL9 is built, a gated test
   run waits up to 15 minutes while the CPU is busy, then runs anyway; in a window it would run
   on one worker. Memory already works the strict way: a run that still finds less RAM free
   than the window keeps is refused at the bound. Holding for the CPU too would be stricter
   than PL9: a test run would be refused unless the CPU is more than 50% free.
   **My recommendation: only delay them, and cap them to one worker (PL9's rule).** The pauses
   already bring the fleet down toward one active agent, so by then the CPU a test competes for
   is mostly free. A one-worker run uses about one core of 14. A refused run makes the agent
   try again, which costs turns and tokens, and it holds up the one agent the window keeps
   working.
