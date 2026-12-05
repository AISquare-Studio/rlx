# OA6: cleanup by size, a design note (step 1, no code)

The owner's ask (2026-12-03, via hub): when what rlx's fleets put on disk passes a limit the person
can set, rlx frees it. It deletes what is safe by itself, and asks the manager about the rest.

This note says how, on top of 0.10.2's tidy. Code is cited at rc `2599637e`. The plan is cited at
`a43ef14b` (`docs/plans/0.10.3-handoff.md:46-67`, "OA6, measured on the owner's Mac"), and OA9's
research at PR #753, `fac18398` (`docs/research/disk-usage.md`). Nothing was run against a real home.

## 0. What tidy already does

- `rlx tidy` and the watcher's periodic pass run the same rules. `plan` only reads; `apply` frees exactly what the plan lists, re-checking each item first (`services/tidy.py:364`, `:405`).
- The pass runs every `[tidy] every_minutes` (60 by default, `core/config.py:1006`), on a thread of the watcher's own, never on its tick (`services/watch.py:466`, `:486`). One pass runs at a time on the machine (`tidy.py:1504`).
- **Each pass already frees everything its rules allow, whatever the size.** So a limit changes only **when** a pass runs, and **what happens to the rest** (the ask).
- Every delete goes through one function, which refuses a link and any path outside rlx's roots (`tidy.py:218`, `:240`).
- The Doctor's disk row already sizes rlx's folders within 2 s; past that, each size is a lower bound (`tidy.py:1816`, `services/diagnostics.py:3373`).

## 1. What counts, and how it is measured

**Counted:** the roots tidy may delete in, added up as the Doctor's row adds them (`DiskUse.total`, `tidy.py:1763`):
- every project's `.aisquare-worktrees`: the agents' trees, with their build output;
- the accounts' temp root and the agents' temp root (`tidy.py:433-445`);
- from PR 3, if allowed: pytest's runs in the system temp folders (A7 in §2).

On the owner's Mac that is 48.9 GB of trees plus 14.4 GB of test files, about 63 GB (plan `:48-55`). OA9 read 70.2 GB at 01:48, with pytest's runs counted (`disk-usage.md:398`).

**Not counted**, and never freed (class C): the rest of the rlx home (44.1 GB, one number until the owner allows a look inside: plan `:67`, OA9's question 4); the uv cache, `~/.cargo`, `~/rlx-try`, `~/rlx-archive`, transcripts, and every project's own checkout.

**How, and how often:**
- **The full size: once a pass, on the pass's thread.**
  - The walk is `tidy._measure` (`tidy.py:1865`) over the counted roots, with no time budget, using `cachedir.allocated_bytes` (`core/cachedir.py:452`): blocks, each inode once, no link followed, no mount crossed.
  - It costs about what a `du` of the same folders costs. OA9's `du` of all of them took 2 min 15 s at load 22-39 (`disk-usage.md:24`). A Python walk is slower, so plan for minutes, once an hour, off the tick.
  - The pass writes the total, the free space and the walk's time into its stamp (`tidy.py:1579`), so the owner's first day shows what the walk costs.
  - **Skipped** (the manager's rule) when all three hold: the last total is under half the limit, the last walk is under 24 h old, and free space has not dropped by more than a tenth of the limit since.
- **Between passes: free space, every tick.** One `os.statvfs` per volume a root is on (microseconds), every `[watch] interval_seconds` (60 s, `config.py:984`). The estimate is the last total plus how far free space has dropped since. It counts anything else that wrote to the disk as rlx's: the safe side for a trigger.
- **The trigger.** When the estimate passes the limit, the tick starts a pass early, through the existing `TidyJob` (`watch.py:486`).
  - At most one early pass every 10 minutes: the file-events line's cadence (`services/file_events.py:27`).
  - After a pass that ends still over the limit, the next early pass waits until the estimate rises 1 GB above that pass's end total (§5).
- **The limit.** Automatic is the lower of 10% of free space and 25 GB (plan `:59-61`): 25 GB today, 5 GB at 50 GB free. Free space is read on the volume that holds the counted roots, or on the one with the least free space if they span several.
- **Clones.** `allocated_bytes` counts an APFS clone in full: up to about 2.3 GB too much on the owner's Mac (`disk-usage.md:403`), the safe direction.

## 2. The safety classes

**A. Freed by itself.** Tidy's rules as they are, with their own waits (`tidy.py:109`). Each item is re-checked just before it goes.

| | What | The rule that decides, from data rlx already has |
|---|---|---|
| A1 | an ended agent's worktree | The row ended (not paused), and reap finds nothing that exists only there: the tree is clean, its HEAD is on the default branch or a remote one, no ref of its own alone reaches a commit, and it holds no nested repository (`fleet._why_kept`, `services/fleet.py:3413`) |
| A2 | build output in an ended agent's tree, whether the tree goes or stays (a Rust `target`) | It carries a `CACHEDIR.TAG` and is untracked, so a rebuild recreates it (`tidy.py:448`) |
| A3 | an ended session's temp | Ended on current evidence: `ended_at` set, no live row, no running process, nothing moved for 2 h. The folder itself goes after 7 days (`tidy.py:121-128`) |
| A4 | an idle live coder's build output | The coder has waited 24 h (`[tidy] idle_build_hours`) with no task in doing. Never a venv, and re-checked just before it goes (`tidy.py:1151`, `:1221`) |
| A5 | an ended agent's own temp, its pytest runs included | Its process is gone, and its newest row has been ended for 10 min (`services/agent_tmp.py:68`, `:216`; `tidy.py:1316`) |
| A6 | a stale home-migration lock | 24 h old, and free (`tidy.py:129`) |
| A7 (PR 3, needs an OK) | an ended pytest run in `pytest-of-<this user>`, in the system temp folders (`tidy.py:1241`) | A `pytest-<N>` folder whose `.lock` names a pid no longer running, or with no `.lock` (the run finished), and never its root's newest finished run: pytest's own lock (`_pytest/pathlib.py:245`). Only while over the limit, oldest first |

**A7 is new.**
- Tidy never looks in that folder today, yet rlx's own suite puts its runs there on purpose (`tests/conftest.py:497`). OA9 measured 17.7-19.3 GB there (`disk-usage.md:218-220`).
- It is the one root outside rlx's own folders, admitted for `pytest-<N>` names alone, the way the lock rule admits one file name (`tidy.py:229`). It knows one tool, pytest, as OA9's cargo rule knows cargo.
- If OA9's #1 (pytest keeps only failed tests' folders) lands first and measures well, little is left for A7.

**B. Ask the manager.** rlx frees none of these itself, even after a yes: the manager acts through the tools it already has.
- **A live or paused agent's build output** that A4 doesn't take, any role. The rule: the row has no `ended_at`, or has a `paused_at` (`fleet.py:10847`). Tidy's "a paused agent's anything" stays untouched (`tidy.py:66`).
- **Anything an agent holds a claim on:** the tree of an agent with a task in doing (`tidy.py:1166`).
- **An ended agent's tree that reap keeps,** for "commits on no remote branch yet" (`fleet.py:3440`), uncommitted changes or a nested repository. The plan already lists these as kept, with why (`tidy.py:298`); over the limit, the pass also sizes them (today it asks without sizes, `tidy.py:1551`).
- **A repository in an ended agent's or session's temp** (`NEVER_A_REPOSITORY`, `tidy.py:156`).

**C. Never touched, and never counted.** Everything `Roots.allows` refuses (`tidy.py:218`): the person's homes (`~`, `~/.claude`, the managed accounts' homes), every project's own checkout, `~/rlx-archive`, `~/rlx-try`, the store and the rest of the rlx home, transcripts, the Keychain, the uv cache, `~/.cargo`, and any link (`tidy.py:245`). Also never:
- **any standalone repository** (`tidy.py:156`);
- **`node_modules`:** it has no `CACHEDIR.TAG` (OA9's question 2);
- **agents' own scratch folders in `/tmp`,** the plan's "set-aside scratch roots" (its step 3, plan `:65`). rlx has no record of whose they are, so it can't judge them. The fix belongs at the source: scratch in the agent's own temp, which A5 frees.

## 3. The order, and when it stops

- **The stop line:** 80% of the limit read when the pass began (20 GB at 25 GB). A pass that began over the limit works down to it. The next early pass needs the estimate over the limit again, so nothing loops around the line.
- **1. Class A, all of it, largest first.** Tidy frees all of A on every pass anyway. Largest first only means a pass cut short (the watcher stopped) has freed the most it could. This is the plan's step 1 (plan `:63`).
- **2. A7, oldest first,** down to the stop line: the plan's step 2. Oldest first, because the newest run is the one a failure points to, and the runs are about the same size (0.7 GB each, plan `:52`).
- **3. The ask (class B), largest first.** It lists just enough to reach the stop line, plus a count of the rest. Today one 17.9 GB `target` is the whole overshoot, so largest first keeps the manager's list short.
- **No second walk.** Freed bytes come off the total by each item's own size (`Item.bytes`).

## 4. The setting, and how it is said

- **Config, for the shell:** `[tidy] limit_gb`, in `TidySettings` (`config.py:991`). Unset means automatic, a number means that many GB, and `0` means never by size (tidy's hourly pass is unchanged). Set it with `rlx config set tidy.limit_gb 40`; go back to automatic with `rlx config reset tidy.limit_gb`.
- **App settings, *User preferences*** (`cli/ui/views/app_settings.py:990`): one row in words, with no key (R13).
  - The row: "Free space by itself when rlx's folders take more than [Automatic: 25 GB now ▾]". The choices are Automatic; 10, 25, 50 or 100 GB; a number; and Never.
  - Under it: "Automatic is the lower of a tenth of the free space and 25 GB. What rlx can't free by itself, it asks the project's manager about."
- **The Doctor's disk row and `rlx tidy`** add the limit (`diagnostics.py:3428`): "rlx's folders take 63 GB of their 25 GB limit". Over it with only class B left: "41 GB of it is live agents' work, or work not pushed yet; the manager was asked". That is not a warning: nothing failed.
- **The board: one quiet line.** The receipt as today (`tidy.py:1703`): a plain note on one board, no nudge, only when 1 GB or more was freed (`tidy.py:1383`). It adds the reason: "tidy freed 14.2 GB: 3 worktrees, 8 build caches. rlx's folders were over their 25 GB limit; now 49 GB."
- **The ask.** One note, addressed to the manager of the board most of the held bytes count to (`tidy.py:1691`). Addressed, it wakes that manager once (`services/team.py:246`).
  - It is never a question to the person, and never in the needs-you lane.
  - The full list (each agent, what is held, its size and why) goes in a file beside the watcher's; the note gives the totals and the 3 largest.
- **The bell: OA6 never rings it.** Being over the limit with only class B left means waiting on agents, not rlx failing. A failure that needs a person (§5) is the Doctor row's to say.

## 5. Failure modes

- **A delete fails.** `apply` keeps going and records the item with why (`tidy.py:418-422`); the stamp counts it (`not_freed`).
  - Early passes come at most every 10 min, and a pass that raised is tried once an interval (`tidy.py:1536-1554`): never once a tick.
  - The receipt says it once ("2 paths could not be freed"). The Doctor's row names them with what to do in words, as it does for a root it can't read (`diagnostics.py:3394`). That row shows at warn, since rlx failed and a person may have to act. Still no bell.
- **A limit below what is held (classes B and C).** After A and A7, the total stays over.
  - The ask goes once. It goes again only when the held bytes grow by a tenth of the limit, or a day later while still over (the file-events line's once a day, `file_events.py:30`).
  - The trigger's baseline is the total after the pass, so no early pass follows until the estimate rises another 1 GB (`tidy.py:1383`). No loop, and no second line.
- **A disk that fills from outside rlx.** The estimate rises and one early pass runs. It finds rlx's folders under the limit, frees nothing new, says nothing, and resets the baseline.
  - The automatic limit shrinks as free space does (50 GB free gives 5 GB), so rlx gives back what class A allows. That is the intent.
  - What isn't rlx's is never named or cleaned.
- **A root rlx can't read.** It counts nothing and is named, as today (`tidy.py:1878`). The total is then a lower bound, so the trigger may fire late, never early: the delete side stays safe.
- **No pass possible.** Native Windows deletes nothing (`tidy.py:181`): the reading and the words only. A home move running (`tidy.py:1598`), or another home's pass holding the lock (`tidy.py:1538`), leaves the pass due.

## 6. The PR plan

1. **The reading and the setting (S-M).** No new delete, and no ask.
   - `limit_gb` (automatic, a number, or 0) and the limit read from free space. Each periodic pass measures the full size and keeps it in its stamp, with the walk's time, or skips the walk by the manager's rule (§1). The PR says the walk's measured time.
   - The Doctor's row, `rlx tidy` and its `--json` say the size against the limit; the App gets its row.
   - Tests, in a scratch home with a stubbed `statvfs`: the automatic rule; unset, a number and 0; R13 (no key in the app's words); the config list printing it.
2. **Over the limit (M).**
   - The tick's estimate and the early pass (10-min floor); class A largest first; class B sized and asked, with the detail file and the once-a-day rule; the receipt's reason and the Doctor's words for what is held.
   - Tests: an estimate that crosses; a disk filled from outside (no ask, no line); a held tree (asked once, not again within the day); a delete that fails (said once); no event of a kind that wakes the person.
3. **A7, ended pytest runs (S),** held until the owner says yes. Dropped if OA9's #1 makes it moot.

OA9's builds (#2, cleaned cargo targets; #3, build output removed when an agent ends) become class A rules of their own. This order takes them in with no change.

## Questions, with the manager's answers (2026-12-03)

1. **A7:** count and free ended pytest runs in the system temp folders? It is one tool's rule, and one new root.
   - **The owner's call.** That folder holds the owner's own pytest runs from any project, not only the fleet's. PR 3 is held until the owner says yes, and nothing in PRs 1-2 reads or counts it.
2. **The set-aside scratch roots in `/tmp`:** never touch them, since rlx has no record of them?
   - **Agreed:** never touched or counted. The fix is at the source: agents scratch in their own temp, which A5 frees.
3. **The ask:** an addressed note that wakes the manager once a crossing, at most once a day?
   - **Agreed as written.** A re-ask comes only after a day still over, or when the held bytes grow by a tenth of the limit. Never the person, the needs-you lane or the bell.
4. **A4's 24 h wait:** shorten it while over the limit (say to 2 h, as A3)? Proposed: no, ask instead.
   - **Agreed:** unchanged; ask instead.

**Also from the manager, for PR 1:** the walk is measured and its time said, and it runs on the pass's thread only, skipped by the rule in §1. The App row's words stand as written, with no key; the shell may name `tidy.limit_gb`. On Windows: the reading and the words only.
