# Automatic usage management (OA10): design note

Status: **for the manager's go** (task #35). Nothing here is built yet except the
simulation (`docs/plans/auto-usage-sim.py`). Branch `feat/0.10.3-auto-usage`, from rc/0.10.3 at
653cf171.

The owner's ask: one tick on the Accounts page, off by default. While it is on, every account
choice rlx makes spends first the allowance that would otherwise lapse at its reset, without
walking anyone into a limit. A line under the tick says what it is doing now.

## In short

- **The rule.** While the tick is on, the existing balanced pick (same candidates, room, reserve
  and fair share) ranks the accounts in this order:
  1. An account whose five-hour window is nearly used goes last.
  2. Then the week that resets soonest goes first.
  3. Then today's score.
  4. Then the priority order.

  It is the same order for every tier, the manager included. "Soonest week first" leaves out two
  kinds of account:
  - a plan under a quarter of the biggest candidate's (a Pro beside a Max);
  - an account whose reset is not known.

  Section 1 gives the details.
- **What the simulation says.** I simulated the owner's setup: a Max 20x and three Max 5x, with
  staggered week resets. The rule beats rc's default (`prefer = priority`) at every load and
  every five-hour window size I tried:
  - it lapses less, or within 0.1 point;
  - it hits the five-hour limit less often;
  - it hits the week limit as often or less, except once: 7.0 → 7.2 a week at 120% load in the
    lost model.

  At 95% of the allowance:

  | | priority (rc) | auto |
  |---|---|---|
  | 5h limit hits a week | 56 | 44 |
  | hand-overs a week | 24 | 17 |
  | agent-hours parked at a limit a week | 154 | 115 |
  | hours a week the person is blocked on their own account | 7.5 | 5.5 |
  | allowance lapsed, if a stalled agent's work waits | 6.8% | 6.7% |
  | allowance lapsed, if a stall loses the work (24 of 24 seeds lower) | 10.3% | 9.4% |

  At 70%, auto has half the limit hits and holds 45% of the allowance in reserve at the week's
  low point, against 33%.
- **What no order can do.** The order decides *which* account's allowance goes unused, not
  *how much*: over a week, lapsed allowance is the allowance minus the work done. The tick saves
  allowance only where it saves stalls: agents parked at a limit while another account's week
  runs out unused. Where the fleet has less work than allowance (the 70% run), about 30% lapses
  under every rule.
- **The one shape where it does worse:** two equal Max 5x accounts. There it hits the five-hour
  limit +0.4 to +0.8 times a week (about 5% more), with fewer hand-overs, and lapses the same
  (+0.0 to +0.1 points). Strictly, it misses the bar there. Section 2 gives an alternative that
  comes closer to the bar everywhere but halves the owner's gain; the choice is the owner's.
- **Moving running agents (c): not worth building now.** It saves at most 0.3 points of lapsed
  allowance, at 3 to 21 moves a week. Each move is a cold start on another account.
- **The setting.** One new `[accounts]` field, `auto_usage`, off by default. While it is on, it
  takes the place of `prefer`, and App settings shows it in that select. A 0.10.2 file loads
  unchanged, and 0.10.2 ignores the new key.

## 1. The quantity, and the rule

**What lapses.** Each week, an account lapses whatever of its week is left at the reset:
plan units × the percent left.

A five-hour window's unused room is *not* lost by itself. The same week's later windows can
spend it, so it is lost only when the week lapses too. That is why the rule weighs the week,
and uses the five-hour window only as a guard.

**Why soonest-first.** Allowance perishes at its reset. Serving work from the account whose
week resets soonest is the classic earliest-deadline-first schedule. Every unit spent there is
one that would have lapsed soonest, so after each reset the fleet holds as much room as any
order can leave it. The room is then there for the next burst, which is where stalls (and
lost work) come from.

The contract's starting point added a horizon H (weeks resetting within H first, then the open
five-hour window). The simulation beat it:

- **A horizon holds less room.** Past H, accounts count as "comparable" and spread by score, so
  the fleet keeps less in reserve. Owner, 70% load, room at the week's low: 35% with a 24 h
  horizon, 38% with 48 h, 40% with 72 h, against 45% with none. Each horizon also had more
  limit hits.
- **Preferring the open five-hour window that resets soonest piles agents onto it.** Where every
  week resets at the same hour, 5h hits went from 4.5 to 6.9 a week. It saves no week
  allowance, since unused five-hour room is spent in later windows of the same week.
- **"Lapsing" as under its own pace did worse.** The test was: at the rate the week has been
  spent so far, some will be left at the reset. Owner at 95%: 6.9% lapsed, against 6.7%.

**The rule (pure, in `balanced_pick`).** The tick changes only the order the existing balanced
pick ranks its seats in (`services/claude_accounts.py` ~5127). These stay exactly as they are:
- the candidates: one agent's accounts, read under `switch_at`;
- each one's room: `seats_units`, with the person's 20% reserve and the 5h easing past 60%;
- fair share: at most one agent over a share of the room.

While the tick is on, the seats left after fair share are ranked as follows:

1. **Stalling last.** A seat whose open five-hour window would stall the agent goes after every
   seat whose window has room. Its window is either:
   - past 60% used (`SESSION_EASE_FROM`); or
   - filling faster than it resets: at least half an hour in, with more of it used than the
     share of its five hours gone.

   This needs the window's reset time, so `Seat` gains `session_resets_at`, which `seat_of` reads
   off the reading (`ClaudeUsage.session_resets_at`).
2. **Soonest week first.** This applies only among seats whose plan is at least a quarter of
   the biggest plan among the candidates; a Max 5x beside a Max 20x qualifies.
   - A seat with a smaller plan, or with no known reset, comes after them, ordered by step 3.
   - Why the plan size: a Pro beside a Max 20x fills its five hours with one agent. Without this
     guard, the Max 20x + Pro shape hit the 5h limit 7.8 times a week against priority's 6.3.
     rc's reset-soonest has the same flaw, at 8.0. With the guard it is 6.4.
3. **Today's score**: room ÷ (live agents weighed by tier + 1), as rc ranks the normal tier.
4. **The priority order** breaks ties.

The order is the same for every tier. On rc:
- the low tier already takes the soonest week;
- the normal tier does only with `prefer = reset-soonest`;
- the high tier (manager, captain) takes the longest runway, the opposite.

Section 3 says why the manager follows the same order.

## 2. The simulation

`docs/plans/auto-usage-sim.py`: pure and in process, with no network, no store and no home. It
places each launch and each hand-over with rc's own `balanced_pick` for `priority` and
`reset-soonest`, and with a prototype of the rule above for `auto`.

**The model:**
- **Time.** 10-minute steps over 13 weeks. The first week warms up and 12 are measured.
- **Seeds.** 24 seeds, paired: every rule sees the same launches. "(n lower m higher)" counts the
  seeds where a rule lapsed less or more than priority.
- **Plans.** From a fixture: Max 20x = 4 units, Max 5x = 1, Pro = 0.2. One five-hour window is
  10% of a week, with 7% and 15% as variants.
- **The fleet.** At most 12 live agents; a launch past that waits its turn. A manager runs
  09:00–01:00 every day. Coders run 1–4 h and checkers 15–75 min. Launches come through the day,
  at 15% of the rate at night and half at weekends. Each agent's pace is spread ±40%.
- **The person.** Works on account 1 (rank 1, their own) on weekdays 10:00–19:00.
- **Demand.** The work is scaled to a share of the weekly allowance: 70%, 95% or 120%.
- **The [accounts] settings.**
  - The line is 85% (`switch_at`).
  - A limit hit hands the agent over by the same rule: under the line only, else it waits for
    the reset. A reset within 15 min is waited for.
  - `before_limit` is off. A launch with nothing under the line takes the least used account,
    as rc does.
- **Two models for a stall.**
  - *Deferred* (Claude Code's own wait): the parked agent finishes its work after the reset.
  - *Lost*: a stall of over an hour loses that agent's work for the week (the manager moves on).

  Where a rule differs on lapse, the lost model shows it. In the deferred model, deferred work
  fills the quiet hours later, so lapse barely moves.

**Columns:**
- week lapsed: the allowance left at each week reset, as a share of the whole allowance;
- 5h and week limit hits: one per agent that hit;
- hand-overs: agents moved off a limit;
- moves: (c) only;
- parked: agent-hours waiting at a limit;
- room at the week's low: the lowest point each week of the room still launchable under the
  line, the person's 20% kept, averaged;
- person blocked: hours the person's own work could not run on account 1;
- agents per account: the time-average and its 95th percentile.

### The owner's setup: one Max 20x and three Max 5x, staggered resets

The weeks reset on Monday 10:00 (account 1, the person's own), Wednesday 18:00 (account 2),
Friday 02:00 (account 3) and Saturday 14:00 (account 4, the Max 20x).

#### 70% of the allowance (no agent stalls at this load, so the lost model reads the same)

| rule | week lapsed, % of allowance (seeds lower/higher than priority) | 5h limit hits/wk | week limit hits/wk | hand-overs/wk | moves/wk | parked agent-h/wk | room at the week's low, % | person blocked h/wk | agents per account, mean (p95) |
|---|---|---|---|---|---|---|---|---|---|
| priority (rc) | 30.2 | 1.1 | 0.0 | 1.0 | 0.0 | 0.0 | 32.7 | 0.12 | 1: 0.2 (1), 2: 0.4 (1), 3: 0.5 (1), 4: 1.8 (4) |
| reset-soonest (rc) | 30.1 (20 lower 4 higher) | 0.7 | 0.0 | 0.6 | 0.0 | 0.0 | 44.3 | 0.16 | 1: 0.2 (1), 2: 0.5 (1), 3: 0.5 (1), 4: 1.6 (5) |
| auto | 30.0 (23 lower 1 higher) | 0.5 | 0.0 | 0.4 | 0.0 | 0.0 | 44.7 | 0.10 | 1: 0.3 (1), 2: 0.5 (1), 3: 0.5 (1), 4: 1.5 (5) |
| auto + (c) moves | 29.7 (24 lower 0 higher) | 0.4 | 0.0 | 0.3 | 21.1 | 0.0 | 45.8 | 0.09 | 1: 0.3 (1), 2: 0.5 (1), 3: 0.5 (1), 4: 1.5 (5) |

#### 95% of the allowance: deferred model

| rule | week lapsed, % of allowance (seeds lower/higher than priority) | 5h limit hits/wk | week limit hits/wk | hand-overs/wk | moves/wk | parked agent-h/wk | room at the week's low, % | person blocked h/wk | agents per account, mean (p95) |
|---|---|---|---|---|---|---|---|---|---|
| priority (rc) | 6.8 | 56.1 | 1.7 | 24.0 | 0.0 | 153.8 | 0.4 | 7.51 | 1: 0.5 (3), 2: 0.9 (5), 3: 0.7 (4), 4: 1.8 (5) |
| reset-soonest (rc) | 6.9 (6 lower 18 higher) | 47.9 | 1.6 | 18.7 | 0.0 | 129.8 | 0.7 | 6.63 | 1: 0.4 (2), 2: 0.8 (5), 3: 0.6 (3), 4: 1.8 (5) |
| auto | 6.7 (16 lower 8 higher) | 44.3 | 1.4 | 17.2 | 0.0 | 114.8 | 0.9 | 5.47 | 1: 0.4 (2), 2: 0.7 (4), 3: 0.6 (3), 4: 1.7 (5) |
| auto + (c) moves | 6.7 (17 lower 7 higher) | 43.7 | 1.4 | 17.2 | 3.0 | 116.7 | 0.9 | 5.60 | 1: 0.4 (3), 2: 0.7 (4), 3: 0.6 (3), 4: 1.7 (5) |

#### 95% of the allowance: lost model

| rule | week lapsed, % of allowance (seeds lower/higher than priority) | 5h limit hits/wk | week limit hits/wk | hand-overs/wk | moves/wk | parked agent-h/wk | room at the week's low, % | person blocked h/wk | agents per account, mean (p95) |
|---|---|---|---|---|---|---|---|---|---|
| priority (rc) | 10.3 | 33.7 | 0.1 | 18.8 | 0.0 | 3.3 | 0.5 | 3.43 | 1: 0.2 (1), 2: 0.4 (2), 3: 0.4 (2), 4: 1.6 (5) |
| reset-soonest (rc) | 10.3 (13 lower 11 higher) | 28.8 | 0.1 | 13.7 | 0.0 | 3.6 | 0.9 | 2.81 | 1: 0.2 (1), 2: 0.4 (2), 3: 0.4 (2), 4: 1.7 (5) |
| auto | 9.4 (24 lower 0 higher) | 25.0 | 0.1 | 12.0 | 0.0 | 3.4 | 1.2 | 2.88 | 1: 0.2 (1), 2: 0.5 (2), 3: 0.5 (2), 4: 1.6 (5) |
| auto + (c) moves | 9.2 (24 lower 0 higher) | 24.1 | 0.1 | 11.2 | 4.4 | 3.3 | 1.3 | 2.75 | 1: 0.2 (1), 2: 0.5 (2), 3: 0.5 (1), 4: 1.6 (5) |

### What the tables show

**Against priority (rc's default), in the owner's setup**, at every load, five-hour window size
and stall model:
- **Lapse.** It lapses less, or within 0.1 point: the one cell that lapses more is the 15%
  window in the deferred model, 7.1% against 7.0%. In the lost model it lapses 0.2–0.9 points of
  the allowance less (22–24 of 24 seeds).
- **Limit hits.** It hits the five-hour limit 6–55% less often (21–26% at 95%), and the week
  limit as often or less, except once. That cell is 120% load in the lost model: 7.0 → 7.2 week
  hits a week, at a load where every account is spent and lapse is near zero under every rule.
- **Hand-overs.** It hands over 15–60% less.
- **The person.** They are blocked less often on their own account.

**Against rc's reset-soonest**, the rule adds:
- the stall guard on the five-hour window;
- the plan-size guard;
- the same order for the manager.

That cuts 5h hits again (owner at 95%: 47.9 → 44.3) and lapses less (6.9 → 6.7, and 10.3 → 9.4
in the lost model).

**Elsewhere (appendix A):**
- **Same reset hour for every week.** Soonest-first has nothing to choose between. The rule
  hits a little less than priority and lapses the same on average, though 16–17 of 24 seeds
  lapse a little more.
- **Max 20x + Pro.** Equal on hits and lapse. It parks 2 agent-hours a week more (4.7 against
  2.5) and holds a little less room (1.7% against 2.5%).
- **Two equal Max 5x** is the shape that misses the bar. With two accounts, soonest-first sends
  launches to one of them for half of each week, and one of the two is the person's own:
  - five-hour hits are 15.9 against 15.1 a week in the deferred model, and 13.6 against 13.2 in
    the lost model;
  - week hits and hand-overs are lower;
  - lapse is equal (7.1/7.1 deferred, 8.7/8.6 lost), but 17–18 of 24 seeds lapse a little more.

  Variant C4 in appendix B (soonest-first only where the agent fits its share, with half an
  agent of slack) comes closest to the bar in every shape. It is worst by +0.1 on one lapse or
  hit figure, in the two-5x and same-reset shapes. But it gives back half the owner's gain:
  9.9% lapsed in the lost model at 95%, against the rule's 9.3% (both at 16 seeds).

  **I recommend the rule as written, and saying so in the Accounts page's tip.** It is most
  worth having with several accounts on staggered weeks, and at its weakest with two equal
  ones. The manager and owner may prefer C4.

## 3. Safety

- **Never past `switch_at`.** The rule ranks only the accounts the pick already read under the
  line. An account over it is no candidate, under the tick as before.
- **A near-full five-hour window is never chosen over one with room.** That is step 1: a window
  past 60% used, or filling faster than it resets, goes last. The pick's room figures also shrink
  a window past 60% toward none at 100%, as today. In the owner's setup, 5h hits are 6–55% fewer
  than priority's.
- **The person's own account keeps its reserve.** Room is `seats_units` unchanged: while another
  account has room, the person's account takes no new agent once only 20% of its week is left.
  The person was blocked 5.5 h a week against 7.5 (owner, 95%).
- **Fair share still stops a pile-up.** The soonest account takes at most one agent over its share
  of the room, as today; the rule only orders the accounts fair share lets through. The 95th
  percentile of agents on any one account is within one of priority's in every shape (owner at
  70%: 5 on the Max 20x against 4, 1 on each Max 5x).
- **The high tier (manager, captain) follows the same order.**
  - A week that resets soonest refills soonest, so a manager there gets a fresh week at the
    reset. That is the safest seat, as long as its five hours have room.
  - The stall guard keeps the manager off a window past 60% or filling faster than it resets,
    and the line keeps it off a nearly spent week.
  - rc's runway rule (the week that lasts longest) did worse in the simulation (variant A6):
    135 parked agent-hours a week against 119 (owner, 95%).
- **Nothing rings the bell, and nothing raises a need.** The tick changes which account a choice
  takes, and the words for why.

## 4. Where it acts

- **(a) A launch's pick.** The account rung (`choose` → `headroom_decision` → `balanced_pick`)
  uses the rule.
  - The agent rung across agents (`agent_pick`) uses `prefer`: under the tick it compares the
    weeks as `reset-soonest` does today. It uses measured accounts only, and an unmeasured
    account keeps its place.
  - So a launch's agent is the one with the soonest week, and its account is the rule's pick
    among that agent's accounts.
- **(b) A hand-over's pick.**
  - `on_limit = switch`'s target (`choose_for_handover` → the same balanced pick) and the
    `before_limit` switch's target, which goes the same way, use the rule.
  - A cross-agent hand-off chooses an agent by the order (`choose_any`). Under the tick it
    compares weeks as `reset-soonest` does.
  - What a hand-over is allowed to do does not change: only under the line, with every
    `check_before_limit` guard.
- **(c) Moving a running agent at a turn end: not recommended for 0.10.3.** Simulated with:
  - hysteresis: only toward a week resetting at least a day sooner, within 48 h;
  - at most one move per agent per five hours;
  - a cold start charged per move.

  The gains are small:
  - owner at 70%: 21 moves a week for 0.3 points less lapsed;
  - owner at 95%: 3 moves a week for 0.0 points (deferred) or 0.2 (lost), and 5h hits
    44.3 → 43.7;
  - two equal Max 5x: no gain.

  Each move is an `/exit` and a resume on another account. The conversation's prompt cache does
  not move with it, so the whole context is read again at full price. The simulation charged
  6 minutes of the agent's burn per move, which is likely low for a long session. Each move is
  also one more chance to interrupt work.

  It would be safe, with every `check_before_limit` guard, but it is not worth it. I'd revisit it
  with real readings, if the Accounts page's history shows a week lapsing while agents run
  elsewhere. Nothing of (c) is built, so `services/hooks.py` is untouched.

## 5. The tick and the existing settings: one source of truth

- **One new field:** `[accounts] auto_usage = false`.
  - **On:** it takes the place of `prefer` for every choice in section 4
    (`AccountsSettings.order`), and launches pick by room whatever `pick` holds
    (`AccountsSettings.by_room`), because a launch by the default account spends nothing by
    reset.
  - **Off:** everything is as on rc, by `prefer` and `pick` as stored. Neither is ever
    rewritten by the tick, so turning it off returns to both as they were. (This note first
    had ticking on set `pick = "headroom"`; as built, the tick reads `pick` as room while on
    instead, so nothing changed is left behind when it goes off.)
- **App settings shows what really happens** (ruling #7190: never a greyed default):
  - *Under the line, prefer* gains a third option, "automatic usage management", shown while
    the tick is on. Choosing it turns the tick on, the stored `prefer` kept for when it goes
    off. Choosing either of the other two turns the tick off.
  - *Launches pick* shows "the account with the most room left" while the tick is on.
    Choosing "the default account" turns the tick off.
  - Each is saved at once, with Undo, and Undo puts `pick`, `prefer` and the tick back as
    they were.
  - The Accounts page's tick and App settings read and write the one field, so they cannot
    disagree.
- **Old and older files.**
  - A config file saved by 0.10.2 has no `auto_usage`, so it is off, and every pick, hand-over,
    receipt and figure is as on rc. Acceptance 2's differential checks that byte for byte over
    the owner's setup.
  - A 0.10.3 file read by 0.10.2 (a rollback) keeps working: 0.10.2 ignores unknown keys
    (`core/config.py` ~281) and goes by its stored `prefer`.
- **No new mode for `before_limit` or `on_limit`.** The tick changes where they send an agent,
  not whether they do.

## 6. Unmeasured and stale readings

The rule orders only the accounts the pick already decides by. A reading the pick trusts is:
- live; or
- kept, inside the pick's own window, with no reset since.

An older reading over the line still counts as full, as today.

So:
- **An account that cannot be read (a 401, signed out, rate-limited with nothing recent).**
  - It is not ranked by its reset.
  - The account rung skips it with its note, as today.
  - The launch's agent rung keeps it in its place, as today, because unmeasured is not full.
  - The soonest week is compared among the measured accounts only, the rule `reset-soonest`
    already follows.
- **Codex, read offline from its rollouts.**
  - Its week's reset is in the rollout record, so a fresh-enough record is ranked like any
    reading.
  - An older one over the line counts as full.
  - An older one under it is unread, as above.
- **A plan with no five-hour window** (weekly only): the stall guard has nothing to look at, and
  the week decides.
- **Keying.** Everything stays keyed by (agent, number): the seats are one agent's accounts, and
  the agent rung compares accounts by `AccountKey`. Nothing in AC1/AC2's keying or the limit
  marks changes.

## 7. Words

All the words are plain, with no config keys and no commands (R13). Accounts are named as the
rest of the page names them: its alias, else its email, else "account 3". A built-in name
opening a sentence is capitalised.

**The line under the tick, while on.** The same function as a normal agent's launch, on the
readings the page shows (`auto_usage_line`). Resets are said in the one reset formatter's
words, as the spawn line says them:
- "Using account 3 first: its week resets in 5h with 40% left."
- "Using account 2 first: its week resets Fri with 55% left." (a reset more than a day away)
- "Account 3's week resets first, but its five hours are nearly used until 14:30: using
  account 2 meanwhile." (no "until" when the five hours' reset was not read)
- "Every week resets at the same time, so agents spread by the room each account has." (the
  same moment: only then does room decide)
- "Using account 3 first: it has the most room for another agent." (no week's reset known, or
  every plan too small to rank by it)
- "Using account 3 first, though its five hours are nearly used." (every account with room is
  stalling)
- "Every account is nearly full: launches take the one with the most room left."
- "No account's usage could be read just now, so launches take the first account in your order."

**The tick's label and tip.**
- Label: "Automatic usage management".
- Tip: "Spends first the allowance that resets soonest, so it is used rather than lost: the
  account whose week resets next, unless its five hours are nearly used. Best with several
  accounts whose weeks reset on different days."

**While off, the line says what happens instead:**
- "Off: launches spread agents by the room each account has, your order breaking ties."
- With `prefer = reset-soonest`: "Off: launches take the week that resets soonest."
- With `pick = default`: "Off: launches take the default account."

**The spawn receipt and hand-over notes give the same reason.**
- The balanced pick's reason (`Placement.reason`, shown after the account on the spawn line
  and in the hand-over note) becomes "its week resets in 5h with 40% left · fair share 2/3",
  where rc says "fair share 2/3 · resets Sat · normal tier".
- A stall-guarded pick says "account 3's five hours are nearly used · its week resets Fri with
  55% left · fair share 1/2".
- The agent rung and the cross-agent hand-off (no balance to weigh) order as `reset-soonest`
  does, and their note names the tick: "(automatic usage management)" in the app.

## What gets built after the go

- **The pure ordering** (it may go ahead now, per the manager's #7686):
  - `Seat.session_resets_at`;
  - `balanced_pick(..., auto=True)`;
  - the reason words.

  Pure tests pin each decision, each failing on rc:
  - week soon against later;
  - a near-full five-hour window;
  - a window filling faster than it resets;
  - the person's reserve;
  - fair share;
  - the high tier;
  - a small plan beside a big one;
  - an unknown reset;
  - ties.

  The simulation's `auto` row then calls that function in place of its prototype, and the
  tables are re-run, to show the shipped order is the one measured here.
- **The rest, after the go:**
  - the `auto_usage` field;
  - the agent and hand-over rungs reading it;
  - the Accounts page's tick and line;
  - App settings' third option;
  - launch and hand-over tests through the real paths, with scripted readings;
  - the tick-off differential over the owner's setup;
  - the headless FleetApp UI test (saves, survives a restart, App settings agrees, the line,
    dark and light, 120 columns).

## Reproduce

The commands are in the script's docstring (`docs/plans/auto-usage-sim.py`). In short:
1. Make a fresh `mktemp -d /private/tmp/oa10.XXXXXX`, with a home inside it.
2. Point `HOME`, `AISQUARE_HOME` and `RLX_HOME` there. The script refuses to run otherwise,
   before it imports anything of rlx.
3. Run `.venv/bin/python docs/plans/auto-usage-sim.py main` with `OA10_SEEDS=24`. Add
   `OA10_DROP=1` for the lost model.

Each table takes about two minutes. `appendix` runs every variant of appendix B on its five
shapes, which is slow.

## Appendix A: the other shapes (24 seeds)

The owner's setup, at other loads and five-hour window sizes:

### 120% of the allowance: more work than allowance: deferred model

| rule | week lapsed, % of allowance (seeds lower/higher than priority) | 5h limit hits/wk | week limit hits/wk | hand-overs/wk | moves/wk | parked agent-h/wk | room at the week's low, % | person blocked h/wk | agents per account, mean (p95) |
|---|---|---|---|---|---|---|---|---|---|
| priority (rc) | 0.3 | 147.6 | 12.6 | 29.6 | 0.0 | 1459.4 | 0.0 | 37.21 | 1: 6.1 (11), 2: 1.0 (5), 3: 1.1 (4), 4: 3.0 (8) |
| reset-soonest (rc) | 0.4 (9 lower 15 higher) | 141.7 | 12.6 | 27.6 | 0.0 | 1438.6 | 0.0 | 36.56 | 1: 6.0 (11), 2: 1.0 (5), 3: 1.0 (4), 4: 3.1 (9) |
| auto | 0.3 (11 lower 13 higher) | 135.1 | 12.5 | 25.1 | 0.0 | 1429.6 | 0.0 | 36.35 | 1: 6.0 (11), 2: 0.9 (4), 3: 0.9 (4), 4: 3.2 (9) |
| auto + (c) moves | 0.4 (10 lower 14 higher) | 139.2 | 12.5 | 25.9 | 0.7 | 1429.2 | 0.0 | 36.57 | 1: 6.0 (11), 2: 0.9 (4), 3: 1.0 (4), 4: 3.1 (9) |

### 120% of the allowance: more work than allowance: lost model

| rule | week lapsed, % of allowance (seeds lower/higher than priority) | 5h limit hits/wk | week limit hits/wk | hand-overs/wk | moves/wk | parked agent-h/wk | room at the week's low, % | person blocked h/wk | agents per account, mean (p95) |
|---|---|---|---|---|---|---|---|---|---|
| priority (rc) | 2.2 | 61.9 | 7.0 | 23.7 | 0.0 | 9.3 | 0.0 | 16.83 | 1: 0.2 (1), 2: 0.4 (2), 3: 0.4 (2), 4: 1.4 (5) |
| reset-soonest (rc) | 2.1 (12 lower 12 higher) | 59.7 | 6.8 | 19.9 | 0.0 | 10.1 | 0.0 | 14.61 | 1: 0.2 (1), 2: 0.3 (2), 3: 0.4 (2), 4: 1.5 (5) |
| auto | 1.8 (22 lower 2 higher) | 58.1 | 7.2 | 19.2 | 0.0 | 10.1 | 0.0 | 14.83 | 1: 0.2 (1), 2: 0.4 (2), 3: 0.4 (2), 4: 1.4 (5) |
| auto + (c) moves | 1.8 (22 lower 2 higher) | 57.9 | 7.2 | 19.0 | 0.1 | 10.2 | 0.0 | 14.76 | 1: 0.2 (1), 2: 0.4 (2), 3: 0.4 (2), 4: 1.4 (5) |

### 95%, a five-hour window of 15% of a week: deferred model

| rule | week lapsed, % of allowance (seeds lower/higher than priority) | 5h limit hits/wk | week limit hits/wk | hand-overs/wk | moves/wk | parked agent-h/wk | room at the week's low, % | person blocked h/wk | agents per account, mean (p95) |
|---|---|---|---|---|---|---|---|---|---|
| priority (rc) | 7.0 | 30.8 | 2.7 | 11.7 | 0.0 | 136.0 | 0.6 | 5.88 | 1: 0.4 (1), 2: 0.8 (4), 3: 0.8 (4), 4: 1.7 (5) |
| reset-soonest (rc) | 7.3 (3 lower 21 higher) | 27.1 | 2.4 | 8.4 | 0.0 | 111.6 | 1.7 | 5.54 | 1: 0.3 (1), 2: 0.8 (4), 3: 0.6 (4), 4: 1.7 (5) |
| auto | 7.1 (10 lower 14 higher) | 25.0 | 2.2 | 7.9 | 0.0 | 129.1 | 1.9 | 5.17 | 1: 0.3 (1), 2: 0.8 (4), 3: 0.8 (4), 4: 1.7 (5) |
| auto + (c) moves | 7.1 (9 lower 15 higher) | 24.0 | 2.1 | 7.5 | 2.1 | 115.5 | 2.1 | 4.91 | 1: 0.3 (1), 2: 0.8 (4), 3: 0.7 (4), 4: 1.7 (5) |

### 95%, a five-hour window of 15% of a week: lost model

| rule | week lapsed, % of allowance (seeds lower/higher than priority) | 5h limit hits/wk | week limit hits/wk | hand-overs/wk | moves/wk | parked agent-h/wk | room at the week's low, % | person blocked h/wk | agents per account, mean (p95) |
|---|---|---|---|---|---|---|---|---|---|
| priority (rc) | 9.6 | 21.9 | 0.5 | 10.2 | 0.0 | 3.3 | 0.7 | 3.52 | 1: 0.2 (1), 2: 0.4 (3), 3: 0.5 (2), 4: 1.7 (5) |
| reset-soonest (rc) | 9.7 (11 lower 13 higher) | 18.2 | 0.2 | 6.7 | 0.0 | 3.3 | 1.8 | 3.01 | 1: 0.2 (1), 2: 0.4 (2), 3: 0.5 (2), 4: 1.7 (5) |
| auto | 9.0 (23 lower 1 higher) | 15.9 | 0.3 | 5.9 | 0.0 | 2.9 | 2.1 | 2.97 | 1: 0.2 (1), 2: 0.4 (2), 3: 0.5 (2), 4: 1.6 (5) |
| auto + (c) moves | 8.9 (23 lower 1 higher) | 16.1 | 0.3 | 6.0 | 2.5 | 3.1 | 2.4 | 2.71 | 1: 0.2 (1), 2: 0.5 (2), 3: 0.5 (2), 4: 1.6 (5) |

### 95%, a five-hour window of 7% of a week: deferred model

| rule | week lapsed, % of allowance (seeds lower/higher than priority) | 5h limit hits/wk | week limit hits/wk | hand-overs/wk | moves/wk | parked agent-h/wk | room at the week's low, % | person blocked h/wk | agents per account, mean (p95) |
|---|---|---|---|---|---|---|---|---|---|
| priority (rc) | 6.8 | 101.9 | 1.6 | 52.5 | 0.0 | 201.6 | 0.1 | 12.58 | 1: 0.7 (4), 2: 0.8 (5), 3: 0.8 (4), 4: 1.8 (5) |
| reset-soonest (rc) | 6.7 (12 lower 12 higher) | 96.1 | 1.3 | 44.4 | 0.0 | 187.6 | 0.1 | 10.33 | 1: 0.6 (4), 2: 0.8 (4), 3: 0.7 (4), 4: 1.8 (6) |
| auto | 6.7 (17 lower 7 higher) | 88.4 | 1.3 | 41.2 | 0.0 | 172.8 | 0.1 | 10.53 | 1: 0.6 (4), 2: 0.8 (4), 3: 0.8 (4), 4: 1.8 (6) |
| auto + (c) moves | 6.6 (20 lower 4 higher) | 86.6 | 1.4 | 39.3 | 5.4 | 174.7 | 0.1 | 10.29 | 1: 0.6 (3), 2: 0.8 (4), 3: 0.7 (4), 4: 1.8 (6) |

### 95%, a five-hour window of 7% of a week: lost model

| rule | week lapsed, % of allowance (seeds lower/higher than priority) | 5h limit hits/wk | week limit hits/wk | hand-overs/wk | moves/wk | parked agent-h/wk | room at the week's low, % | person blocked h/wk | agents per account, mean (p95) |
|---|---|---|---|---|---|---|---|---|---|
| priority (rc) | 11.8 | 55.6 | 0.0 | 36.5 | 0.0 | 4.2 | 0.2 | 9.22 | 1: 0.2 (1), 2: 0.4 (2), 3: 0.4 (2), 4: 1.6 (5) |
| reset-soonest (rc) | 11.7 (14 lower 10 higher) | 52.6 | 0.1 | 31.2 | 0.0 | 5.1 | 0.2 | 7.30 | 1: 0.2 (1), 2: 0.4 (2), 3: 0.4 (1), 4: 1.6 (5) |
| auto | 11.0 (23 lower 1 higher) | 47.4 | 0.1 | 28.6 | 0.0 | 4.6 | 0.2 | 7.57 | 1: 0.2 (1), 2: 0.5 (2), 3: 0.4 (1), 4: 1.6 (5) |
| auto + (c) moves | 10.8 (22 lower 2 higher) | 43.1 | 0.1 | 24.1 | 10.2 | 4.7 | 0.1 | 7.05 | 1: 0.2 (1), 2: 0.5 (2), 3: 0.4 (1), 4: 1.6 (5) |

Other shapes:

### Two Max 5x, weeks resetting 3.5 days apart, 95%: deferred model

| rule | week lapsed, % of allowance (seeds lower/higher than priority) | 5h limit hits/wk | week limit hits/wk | hand-overs/wk | moves/wk | parked agent-h/wk | room at the week's low, % | person blocked h/wk | agents per account, mean (p95) |
|---|---|---|---|---|---|---|---|---|---|
| priority (rc) | 7.1 | 15.1 | 1.8 | 2.1 | 0.0 | 99.9 | 0.1 | 3.62 | 1: 1.8 (7), 2: 1.6 (5) |
| reset-soonest (rc) | 7.2 (2 lower 22 higher) | 16.4 | 1.7 | 1.6 | 0.0 | 99.9 | 0.1 | 3.66 | 1: 1.9 (7), 2: 1.6 (5) |
| auto | 7.1 (7 lower 17 higher) | 15.9 | 1.6 | 1.5 | 0.0 | 99.2 | 0.1 | 3.40 | 1: 1.8 (7), 2: 1.6 (5) |
| auto + (c) moves | 7.1 (6 lower 18 higher) | 15.8 | 1.6 | 1.4 | 1.7 | 95.8 | 0.1 | 3.39 | 1: 1.8 (7), 2: 1.6 (5) |

### Two Max 5x, weeks resetting 3.5 days apart, 95%: lost model

| rule | week lapsed, % of allowance (seeds lower/higher than priority) | 5h limit hits/wk | week limit hits/wk | hand-overs/wk | moves/wk | parked agent-h/wk | room at the week's low, % | person blocked h/wk | agents per account, mean (p95) |
|---|---|---|---|---|---|---|---|---|---|
| priority (rc) | 8.6 | 13.2 | 0.8 | 1.8 | 0.0 | 4.6 | 0.1 | 2.02 | 1: 1.3 (5), 2: 1.5 (5) |
| reset-soonest (rc) | 8.7 (4 lower 20 higher) | 14.2 | 0.6 | 1.6 | 0.0 | 5.2 | 0.1 | 1.97 | 1: 1.3 (5), 2: 1.5 (5) |
| auto | 8.7 (6 lower 18 higher) | 13.6 | 0.7 | 1.4 | 0.0 | 4.9 | 0.1 | 1.88 | 1: 1.2 (5), 2: 1.5 (5) |
| auto + (c) moves | 8.7 (7 lower 17 higher) | 13.2 | 0.7 | 1.3 | 2.1 | 4.7 | 0.1 | 1.79 | 1: 1.2 (5), 2: 1.6 (5) |

### A Max 20x and two Max 5x, every week resetting at the same hour, 95%: deferred model

| rule | week lapsed, % of allowance (seeds lower/higher than priority) | 5h limit hits/wk | week limit hits/wk | hand-overs/wk | moves/wk | parked agent-h/wk | room at the week's low, % | person blocked h/wk | agents per account, mean (p95) |
|---|---|---|---|---|---|---|---|---|---|
| priority (rc) | 5.1 | 4.8 | 2.9 | 2.7 | 0.0 | 35.1 | 0.0 | 0.26 | 1: 2.0 (5), 2: 0.5 (2), 3: 0.5 (2) |
| reset-soonest (rc) | 5.1 (0 lower 0 higher) | 4.8 | 2.9 | 2.7 | 0.0 | 35.1 | 0.0 | 0.26 | 1: 2.0 (5), 2: 0.5 (2), 3: 0.5 (2) |
| auto | 5.1 (8 lower 16 higher) | 4.4 | 3.0 | 2.3 | 0.0 | 36.4 | 0.0 | 0.25 | 1: 2.0 (5), 2: 0.5 (2), 3: 0.5 (2) |
| auto + (c) moves | 5.1 (8 lower 16 higher) | 4.4 | 3.0 | 2.3 | 0.0 | 36.4 | 0.0 | 0.25 | 1: 2.0 (5), 2: 0.5 (2), 3: 0.5 (2) |

### A Max 20x and two Max 5x, every week resetting at the same hour, 95%: lost model

| rule | week lapsed, % of allowance (seeds lower/higher than priority) | 5h limit hits/wk | week limit hits/wk | hand-overs/wk | moves/wk | parked agent-h/wk | room at the week's low, % | person blocked h/wk | agents per account, mean (p95) |
|---|---|---|---|---|---|---|---|---|---|
| priority (rc) | 5.8 | 3.5 | 2.4 | 2.3 | 0.0 | 0.9 | 0.0 | 0.05 | 1: 1.9 (5), 2: 0.5 (2), 3: 0.5 (2) |
| reset-soonest (rc) | 5.8 (0 lower 0 higher) | 3.5 | 2.4 | 2.3 | 0.0 | 0.9 | 0.0 | 0.05 | 1: 1.9 (5), 2: 0.5 (2), 3: 0.5 (2) |
| auto | 5.8 (7 lower 17 higher) | 3.3 | 2.4 | 2.1 | 0.0 | 0.9 | 0.0 | 0.05 | 1: 1.8 (5), 2: 0.5 (2), 3: 0.5 (2) |
| auto + (c) moves | 5.8 (7 lower 17 higher) | 3.3 | 2.4 | 2.1 | 0.0 | 0.9 | 0.0 | 0.05 | 1: 1.8 (5), 2: 0.5 (2), 3: 0.5 (2) |

### A Max 20x and a Pro, staggered, 80%: deferred model

| rule | week lapsed, % of allowance (seeds lower/higher than priority) | 5h limit hits/wk | week limit hits/wk | hand-overs/wk | moves/wk | parked agent-h/wk | room at the week's low, % | person blocked h/wk | agents per account, mean (p95) |
|---|---|---|---|---|---|---|---|---|---|
| priority (rc) | 20.1 | 6.4 | 0.0 | 6.1 | 0.0 | 2.5 | 2.5 | 0.00 | 1: 2.7 (7), 2: 0.2 (1) |
| reset-soonest (rc) | 20.1 (16 lower 8 higher) | 8.0 | 0.0 | 7.6 | 0.0 | 1.7 | 2.7 | 0.00 | 1: 2.7 (7), 2: 0.2 (1) |
| auto | 20.0 (22 lower 2 higher) | 6.4 | 0.0 | 5.7 | 0.0 | 4.7 | 1.7 | 0.00 | 1: 2.7 (7), 2: 0.1 (1) |
| auto + (c) moves | 19.9 (23 lower 1 higher) | 3.2 | 0.0 | 2.6 | 6.3 | 4.6 | 1.8 | 0.00 | 1: 2.7 (7), 2: 0.1 (1) |

### A Max 20x and a Pro, staggered, 80%: lost model

| rule | week lapsed, % of allowance (seeds lower/higher than priority) | 5h limit hits/wk | week limit hits/wk | hand-overs/wk | moves/wk | parked agent-h/wk | room at the week's low, % | person blocked h/wk | agents per account, mean (p95) |
|---|---|---|---|---|---|---|---|---|---|
| priority (rc) | 20.1 | 6.3 | 0.0 | 6.0 | 0.0 | 0.1 | 2.5 | 0.00 | 1: 2.7 (7), 2: 0.2 (1) |
| reset-soonest (rc) | 20.1 (14 lower 10 higher) | 7.9 | 0.0 | 7.6 | 0.0 | 0.1 | 2.7 | 0.00 | 1: 2.7 (7), 2: 0.2 (1) |
| auto | 20.1 (21 lower 3 higher) | 6.1 | 0.0 | 5.7 | 0.0 | 0.1 | 1.7 | 0.00 | 1: 2.7 (7), 2: 0.1 (1) |
| auto + (c) moves | 20.0 (23 lower 1 higher) | 3.1 | 0.0 | 2.6 | 6.2 | 0.1 | 1.7 | 0.00 | 1: 2.7 (7), 2: 0.1 (1) |

## Appendix B: the variants tried

Each variant ran at 16 seeds (12 weeks), deferred model unless the lost model is named.
"Owner" is the owner's setup.

| variant | what it changes | where it lost |
|---|---|---|
| A1 | the contract's start: weeks within 48 h soonest first, then the open five-hour window resetting soonest, then the score | room at the week's low 37.9% against 44.5% for no horizon (owner at 70%) |
| A2, A3 | horizon 24 h, 72 h | room 34.7%, 40.0%; more hits than no horizon |
| A4 | A1 without the five-hour rung | 5h hits 51.5 against 48.7 (owner at 95%) |
| A5 | A1, session or week, whichever resets first | lapsed least at 95% (6.5%), but hits more than priority at 70% (1.4 against 1.2) and holds less room (33.9%) |
| A6 | A1, the manager by runway (rc's high tier) | parked 135 agent-h a week against 119 (owner at 95%) |
| A7 | A1, the five-hour window stalls from 40% | no better than 60% |
| A8 | A1, a lapsing week's fair share grows up to ×2 | lapsed 6.8% against 6.7% (owner at 95%) |
| B1 | soonest week, no horizon, then the open five-hour window | same reset hour for every week: 5h hits 6.9 against priority's 4.5 (the five-hour rung piles agents on); Max 20x + Pro: 7.9 against 6.3 |
| B2–B4 | "lapsing" = under its own pace | lapsed 6.9% against 6.7% (owner at 95%) |
| C1 | B1, plus a window filling faster than it resets stalls | same reset hour: 6.1 against 4.5 |
| C2 | C1 without the five-hour rung | Max 20x + Pro: 7.8 against 6.3 |
| C3 | C2, soonest only where the agent fits its share | lost model, owner at 95%: lapsed 10.3%, more than priority's 10.2% |
| C4 | C3 with half an agent of slack | closest to the bar everywhere (worst: +0.1 on one figure in the two-5x and same-reset shapes); lost model, owner at 95%: 9.9% against the rule's 9.3% |
| C5 | C3 with three quarters of an agent of slack | two equal Max 5x: 5h hits 15.6 against 14.7 |
| **auto** | C2, soonest only for a plan at least a quarter of the biggest | two equal Max 5x: 5h hits +0.4 to +0.8 a week (section 2) |
