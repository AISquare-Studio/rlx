# Disk usage: what rlx's fleets put on disk, and what would reduce it (OA9)

The owner asked: "Research ways to reduce disk usage, without using up RAM, just reducing disk."
This note is the research half of OA9 (handoff row OA9, paired with OA6). It measures what the
fleets keep on the owner's Mac, tries each candidate technique on small copies, and ranks the
techniques that pay. Each one that pays becomes its own build task. Nothing here changes code.

**How it was measured.** On 2026-12-03, from 01:47 to 02:10 EST, read-only:
- sizes came from `du -sk` and `df -k`, and per-file metadata from `stat`;
- byte comparisons used `cmp`;
- shared blocks were checked with `fcntl(F_LOG2PHYS_EXT)`, which asks where a file's first extent lives. Two files at the same device offset are an APFS clone. The probe was checked first on a known clone and a known copy.

Nothing was deleted, moved, compressed or tidied outside fresh `mktemp -d /private/tmp/oa9-*`
folders, which were removed afterwards. There were no cargo builds of any Rust tree, and
`rlx tidy` wasn't run. The rlx home was read for its total size only.

**Units.** GB and MB are 10^9 and 10^6 bytes. Where a tool reports binary units (vm_stat's
pages, git's pack size), the figure is in GiB or MiB and says so.

**The machine.** 48 GiB of RAM (51.5 GB) and 14 CPUs. The data volume holds 494.4 GB. At 01:47:37,
188.5 GB was used and 278.6 GB free. Load averages ran from 22 to 39 during the work, from the
fleets' own agents.

The fleet moves df by itself: it wrote 1.2 GB in the 2 min 15 s of the first sweep. So every df
figure below is a delta taken around a short trial, and small deltas are noise.

## 1. What is on disk

| Path class | Size (du) | Real blocks (where clones matter) | Count | Measured |
|---|---|---|---|---|
| Worktrees, all workspaces | 51.44 GB | | 51 | 01:47–01:49 |
| ↳ ws1 rlx | 2.76 GB | | 8 | |
| ↳ ws1 rlxapp | 6.26 GB | | 8 | |
| ↳ ws2 rlx (the rlxd train) | 30.61 GB | | 11 | |
| ↳ ws3 rlx | 2.86 GB | | 13 | |
| ↳ ws3 rlxapp | 7.76 GB | | 8 | |
| ↳ ws3, two other projects | 1.18 GB | | 3 | |
| Rust `target` folders (inside the worktrees above) | 40.93 GB: 17.95, 8.61, 5.07, 3.68, 1.97, 1.89, 1.78 | every one is its own blocks: 0 shared among 13,494 same-name, same-size file pairs | 7 | 01:47; probe 02:06 |
| venvs (inside the worktrees) | 3.87 GB | ws1's and ws2's 13 (2.33 GB) are clones of the uv cache (108 of 115 files over 64 KB share blocks); ws3's 6 (1.54 GB) are byte copies, about 0.26 GB each | 19 | 01:47; probe 02:07 |
| `node_modules` (inside the worktrees) | 2.12 GB | | 9 | 01:47 |
| Other tagged caches (`.mypy_cache`, `.ruff_cache` …) | 1.12 GB | | 34 | 01:47 |
| uv cache | 4.68 GB | shared with the clone venvs | 1 | 01:49 |
| Cargo registry (`~/.cargo/registry`) | 0.88 GB | | 1 | 01:49 |
| pytest temp: the system per-user temp (`/var/folders/…/T/pytest-of-<user>`) | 12.53 GB; 7.69 GB at 02:04 | | 13 runs; 11 at 02:04 | 01:48 and 02:04 |
| pytest temp: `/private/tmp/pytest-of-<user>` | 5.18 GB; 11.61 GB at 02:04 | | 11 runs at 02:04 | 01:48 and 02:04 |
| Shared temp `/private/tmp`, other than pytest | 1.07 GB: 0.27 GB of agent session scratch (57 folders) and 0.80 GB of everything else, mostly set-aside scratch roots | | 43 | 01:48 |
| Sandbox kit (`~/rlx-try`), total | 0.84 GB | | 1 | 01:49 |
| **rlx home (`~/.aisquare`), total only** | **27.62 GB** (OA6 read 44.1 GB earlier the same day) | | 1 | 01:49 |

Two figures differ from OA6's readings the same day:
- **The home:** 27.62 GB here, 44.1 GB in OA6. Why wasn't looked into, since it needs a look inside the home (question 4 in §6).
- **The shared temp:** 1.07 GB here, 6.1 GB in OA6. Here all of `/private/tmp` came to 6.25 GB at 01:48, of which 5.18 GB was `pytest-of-<user>`, so OA6 most likely counted the pytest runs in it.
| Transcripts, account slot 1 (`~/.claude/projects`) | 0.69 GB | | 193 transcripts | 01:49 |

What the table says:
- **Rust build output is 80% of the worktrees.** The worktrees hold 51.44 GB, and 40.93 GB of it is in 7 Rust `target` folders.
  - At 01:47 no process had its working directory in any of the 7 trees. The agents' states (ended, paused or idle) live in the store, inside the home, and were not read.
  - One tree, ws2's `reviewer-pr674`, holds a `rlxd/` folder with only `target/` in it: 1.97 GB that no checkout can use.
- **pytest temp is the second-largest item, and it moves fast.** It went from 17.71 GB at 01:48 to 19.30 GB at 02:04. More in §3.3.
- **ws3 is mostly a byte copy of ws1.** 21 of its 24 worktrees were born at 13:16–13:17 on 2026-12-02. The copy took no clones: its 6.06 GB of rlxapp build output and its venvs are separate blocks (more in §5).
- **The rlx home is out of scope here.** Its 27.62 GB stays one number until the owner allows a look inside. Its layout (`docs/home-layout.md`) puts the managed accounts' folders there, so the other slots' transcripts and Codex sessions are inside that total.

### RAM, read before, during and after (vm_stat and memory_pressure, read-only)

vm_stat counts 16 KiB pages, so this table is in GiB.

| Reading | Free | Inactive | Speculative | Headroom (as `core.memory`) | Compressor | memory_pressure "free" |
|---|---|---|---|---|---|---|
| 01:47:37, before measuring | 4.2 GiB | 19.6 GiB | 0.2 GiB | 23.9 GiB | 0.3 GiB | 92% |
| 01:49:52, after the sizes | 4.9 GiB | 19.2 GiB | 0.2 GiB | 24.2 GiB | 0.3 GiB | 91% |
| 01:56:47, before the uv trial | | | | | | 91% |
| 02:03:44, after the uv, cargo, clone and archive trials | 0.1 GiB | 21.7 GiB | 0.0 GiB | 21.8 GiB | 0.3 GiB | 91% |

Between 01:47:37 and 02:03:44, free memory fell by 4.0 GiB (4.3 GB). About half of that went to
inactive page cache (+2.1 GiB, reclaimable), and the rest to the fleet's own processes. The
compressor never grew.

**RAM around each trial.** Only the uv trial has a RAM reading of its own. Its script read
vm_stat just before and after each run, and §3.4 gives those free-page deltas. No reading was
taken around the other trials, one by one. They each ran for 1–12 s at load 22–39, while the
fleet moved free memory by gigabytes between readings (−4.0 GiB in 16 min). A delta of tens of MB
from one short trial couldn't be told apart from that churn.

| Trial | When (EST) | RAM reading that covers it | RAM it used |
|---|---|---|---|
| uv sync, clone and copy, 4 runs (§3.4) | 01:56:47 | vm_stat before and after each run | 57–453 MB of page cache a run, reclaimable |
| cargo lock trial (§3.1) | 02:01:04 | none of its own; the 01:56:47 and 02:03:44 readings bracket it | two cargo processes and their rustc, for up to 12 s |
| `cp -c`, zstd and ditto on build output (§3.4, §3.6) | 02:02:01–02:02:30 | the same bracket | page cache for the 212 MB slice, copied once and read by zstd and ditto (the 1.49 GB clone reads no data); zstd's window of a few MB |
| zstd on a pytest folder and a scratch root (§3.6) | 02:03:18 | the same bracket | page cache for the 0.53 GB read; zstd's window |
| pytest retention, two runs at `-n 3` (§3.3) | 02:06:28 | **none:** it ran after the last reading | three workers, for about 4 s a run |

What the bracket does show: across every trial but the last, the compressor stayed at 0.3 GiB and
memory_pressure's free stayed at 91%, so none of them pushed the Mac into compressing memory. The
pytest trial's RAM is reasoned, not measured. Each of its processes exits at the end of the run,
and the retention setting changes only what is left on disk.

None of the techniques below keeps a process or a cache in RAM; the hard limit rules those out
(no RAM disk, tmpfs, in-memory cache or cache server). Each candidate gives its RAM effect.

## 2. What 0.10.2 already does, and what it misses

- **The agent temp sweep.** `services.agent_tmp` gives each agent `<home>/tmp/<key>` and removes it when the agent ends. That covers anything an agent's tools put in `TMPDIR`. It misses two things:
  - **rlx's own test suite.** `tests/conftest.py` (`temp_root_outside`) moves a run whose `TMPDIR` is inside the home out to `/tmp` (with `RLX_TESTS_TEMP` unset). That shared root is in no agent's folder. Runs from a shell, or from an agent whose `TMPDIR` is the system one, stay in the per-user temp, also outside every agent's folder.
  - **Build output in worktrees.** Nothing removes it when an agent ends. `rlx tidy` plans it, and `fleet reap` removes it with the worktree.
- **Finding build output by tag.** `rlx tidy` and `fleet reap` find build output by `CACHEDIR.TAG` (`core.cachedir`). Every Rust `target`, venv, `.mypy_cache`, `.ruff_cache` and `.pytest_cache` measured here carries the tag. `node_modules` doesn't, so a tag-only rule never finds its 2.12 GB.
- **pytest's own rotation.** pytest keeps the newest 3 numbered runs per root. A run whose session was killed keeps its `.lock` file, and pytest leaves it for 3 days (`LOCK_TIMEOUT`).

## 3. The candidates

### 3.1 One shared `CARGO_TARGET_DIR`, or a cleaned target

**Method.**
- **Saving.** All 233,566 files under the 7 targets' build folders (43.64 GB apparent) were grouped by path relative to the target and size. Cargo puts each unit's hash in that path, so a match is most likely the same artifact.
  - 11,482 groups were found in two or more targets: 15.77 GB in all, of which 9.48 GB is beyond the first copy.
  - A sample of 60 groups (the 20 largest and 40 spread through the rest) was compared byte for byte. 49 were the same (1.88 GB) and 11 differed (0.33 GB). The ones that differed were mostly build-script `out/` rlibs and `.d` files.
  - So about 85% by bytes is identical, which projects about 8.0 GB of true duplicates.
- **Lock trial.** Two tiny crates with no dependencies, whose `build.rs` only sleeps 5 s (no CPU), were built at the same moment (`cargo build --offline -j 1`). Cargo is 1.100.0.
  - The crates and their target folders were in a fresh `mktemp` folder.
  - `CARGO_HOME` was **not** moved: it was the default `~/.cargo`. With no dependencies and `--offline`, cargo fetched and unpacked nothing. It did take `~/.cargo`'s package-cache lock, which the logs show as "Blocking waiting for file lock on package cache".
- **Cleaned target.** The two big rlxd targets were sized by unit folder.

**Where the duplicates are.**

| Pair | Same-name, same-size bytes |
|---|---|
| Inside rlxapp | 6.88 GB, of which 6.06 GB is ws1's two trees against their ws3 copies |
| Inside rlxd | 2.13 GB |
| Across the two | 0.47 GB |

Two rlxapp trees on different branches (ws1 `coder-rename` and `coder-handoff-rev6`) share
**no** units at all: not one file has the same name and size in both, so every unit's hash
differs between the branches.

**What a shared target would save.** Only what live trees share: about 1.8 GB in rlxd (2.13 ×
0.85), plus part of the 0.47 GB. The rlxapp copies are better handled by clone-dedupe (§3.4) or the owner's call on ws3 (§6).

**The lock wait, measured.**

| Target folders | Build a | Build b | Lock waits |
|---|---|---|---|
| Shared | 12 s | 7 s | 6 lines, among them "Blocking waiting for file lock on build directory" |
| Separate | 6 s | 6 s | none |

With a shared target, one build waited for the other's **entire** build. Cargo locks the whole
build folder, so N agents building at once take turns.

**Feature-mix rebuilds and growth.** Cargo never removes a superseded unit; it only adds new
hashes. One target shows the cost:

| Target | Unit folders | Packages | Size |
|---|---|---|---|
| ws2 `coder-rlxd-runner` | 895 | 136 | 17.95 GB |
| `reviewer-pr674`, a one-shot build | 218 | 135 | 1.97 GB |

- **Where the growth is.** It's in the workspace's own crates, not the dependencies. In the runner tree, `rlxd` alone has 393 unit folders (9.49 GB) and `rlxd-proto` 40 (0.95 GB); `tokio` has 4 and `syn` 5.
- **A shared target would make it worse.** Every branch's units would pile up in the one folder, and the bins cargo copies up to `target/debug/` (`rlxd`, `fake-claude`) would be overwritten by whichever tree built last. A test in one tree could then run another tree's binary.

**A cleaned target pays.** Removing only the workspace members' units and the incremental cache
(what `cargo clean --workspace` removes) keeps every dependency built:

| Tree | Total | Workspace units + incremental (unique) | Left (dependencies) |
|---|---|---|---|
| ws2 `coder-rlxd-runner` | 17.95 GB | 10.80 + 3.91 = **14.72 GB** | 3.23 GB |
| ws2 `coder-rlxd-policy` | 8.61 GB | 4.45 + 2.51 = **6.96 GB** | 1.64 GB |

"Incremental (unique)" means each file is counted once. The incremental cache shares files with
the units by hard link, so the two read apart add up to more than the target. In the runner tree,
re-read during the doc review (04:04–04:09), `debug/` was 16.50 GB, but `build/` and
`incremental/` read separately came to 18.31 GB.
The column counts only the incremental bytes not already in the units, so the three columns add
up to the total.

The rebuild after it compiles only the workspace's own crates once, without their incremental
cache. That is the same crates an edit recompiles anyway. This is projected from the unit folders.
`cargo clean --workspace --dry-run` wasn't run on the two trees. Cargo may take a tree's build
lock while it runs, and a working agent's build would then wait on it, so the read-only rule kept
every cargo command off the real trees. The lock trial ran on scratch crates only, though it did
take `~/.cargo`'s shared package-cache lock (see the method above).

**GB saved.** About 21.7 GB now by cleaning the two bloated rlxd trees. A shared target saves at
most about 2 GB and pays for it in lock waits.

**RAM.** None either way. A shared target would let builds share page cache for the same files,
but that cache is reclaimable, so it isn't a saving, and the wait keeps more processes alive
longer.

**Risks.**
- **Lock waits:** shared target only, as measured.
- **Rebuild cost:** cleaning costs one compile of the workspace crates.
- **Wrong-binary runs:** shared target only.
- **Portability:** cargo behaves the same on Windows and Linux; Windows can't remove a file a running process holds, so a clean there can fail partway and leave the rest for the next pass.
- **Language independence:** the cleaned-target rule is cargo's (it reads `Cargo.toml` members), so it isn't language-independent like tidy. It is the only per-tool rule in this note, and is justified by cargo being 80% of the bytes.

**Verdict:** a shared target doesn't pay. A cleaned target pays: shortlist #2.

### 3.2 Remove build output and test homes when a task or agent ends

**Method.** The tagged build output (`CACHEDIR.TAG`) in each worktree was sized. Rebuild cost
comes from artifact birth times: `reviewer-pr674`'s first build (2026-11-28 12:25) made all 147
dependency rlibs in **48 s**. rlxapp's (221 packages) wasn't measured, because no build was allowed.

**GB saved.** Up to **40.93 GB** at this reading if all 7 Rust trees' agents had ended. 1.97 GB of
that is in ws2's `reviewer-pr674` and is pure waste already (its tree has no Rust sources).
venvs add little: the ws1 and ws2 venvs are clones of the uv cache, so removing them frees
almost no blocks. The ws3 copies would free about 0.26 GB each.

**RAM.** None: no process runs and no cache is kept. Deleting files frees no RAM (OA6's reading
says the same).

**Risks.**
- **Rebuild cost:** about 1 minute of every core for rlxd's dependencies, if the tree is used again. A resumed or replaced agent replays the same worktree, so the sweep must follow `agent_tmp`'s own "ended" rule: not paused, not mid hand-over, ended at least `GRACE` ago.
- **A burst of rebuilds:** many agents resuming at once rebuild at once; OA4's capacity gate is the brake.
- **Windows:** a file a process holds can't be removed; it is left for the next sweep, as `agent_tmp.sweep_ended` already does.
- **Language independence:** kept, since the rule is the tag, the same as tidy. `node_modules` stays out unless the owner allows a name rule.

**Verdict:** pays. Shortlist #3.

### 3.3 pytest retention, and a basetemp per agent

**What fills it.** At 02:04 both roots held 19.30 GB in 22 runs:

| Root | Session gone (`.lock` with a dead pid) | Session live | Finished (no lock) |
|---|---|---|---|
| Per-user temp | 8 runs, 7.68 GB | 0 | 3 runs, 0.01 GB |
| `/private/tmp` | 2 runs, 1.26 GB | 6 runs, 8.10 GB | 3 runs, 2.24 GB |

- **The data is many small folders.** One worker of a 2.29 GB run from a dead session holds 11,173 test folders, none over 10 MB.
- **It is the rlx suite.** The test names are rlx's own, so the shared roots hold rlx's suite only; other projects' pytest runs go to the agent's own temp folder, which is swept.

**Trial.** `tests/test_lifecycle_upgrade.py` (341 tests) ran twice under `rlx fleet gate`, with
`-n 3` and a fresh `--basetemp` in a scratch folder:

| `tmp_path_retention_policy` | Left after a passing run | Time |
|---|---|---|
| `all` (today's default) | 6.5 MB, 705 files | 4.47 s |
| `failed` | 0 KB: 6 empty files and 201 empty folders, mostly the per-test homes (see #1's acceptance in §4) | 3.69 s |

With `failed`, pytest removes each passing test's folder at its teardown. So a session that is
killed halfway leaves only its failed tests and the tests running at that moment, not every test
before them, and a dead session's run is small even while pytest's 3-day lock timeout keeps it.

**GB saved.** About 19 GB at the 02:04 reading (17.7 GB at 01:48). Afterwards, the roots hold
only failed tests' folders and the tests in flight. The 8.94 GB in dead sessions' runs is part
of that saving.

**RAM.** None: there's no process and no cache. Each removal is metadata I/O at teardown, and the
trial run was no slower.

**A basetemp per agent** (a root per agent, removed when it ends) would add per-agent rotation.
Once `failed` is in, though, it saves little more: a few failed tests' folders.

**Risks.**
- **Debugging:** a developer who wants a passing test's files passes `-o tmp_path_retention_policy=all`.
- **Portability:** pytest's own option, the same on Windows and Linux.
- **Language independence:** it is the rlx repo's own pytest setting. That is correct here, since the leak is rlx's own suite escaping `agent_tmp` on purpose (`conftest`, #54).

**Verdict:** pays the most for the least. Shortlist #1.

### 3.4 APFS copy-on-write clones (`cp -c`, `UV_LINK_MODE=clone`)

**Method.** Three trials, all in a fresh `mktemp` folder, with df around each step:
- **uv.** `uv sync --frozen --offline --extra dev --no-install-project` from rlx's own `pyproject.toml` and `uv.lock`, each mode twice.
- **cp -c.** One real `target/debug/build` copied with `cp -c -R`.
- **Real venvs.** The probe checked the existing venvs against the uv cache.

**The uv trial.** The venv is 183.5 MB by du, in 6,892 files:

| Mode | Real disk (df) | Time | Free pages consumed |
|---|---|---|---|
| clone, run 1 | 13.2 MB | 1 s | 4,864 (80 MB of page cache) |
| clone, run 2 | 6.8 MB | 0 s | 3,476 (57 MB) |
| copy, run 1 | 219.2 MB | 3 s | 27,653 (453 MB) |
| copy, run 2 | 203.2 MB | 2 s | 4,619 (76 MB) |

**uv already clones** (it's macOS's default, and no `UV_LINK_MODE` is set). Every ws1 and ws2
venv shares blocks with the uv cache, so there is no saving left there.

**cp -c of a Rust target.** 1.49 GB (3,880 files) cloned in 2 s for about 100 MB of df. Part of
that was the fleet writing at the same time. A copy would take the full 1.49 GB.

**Where clones still pay:**
- **Byte copies.** ws3's byte copy of ws1 holds 6.06 GB of rlxapp build output and 6 venvs (1.54 GB) in separate blocks. Replacing each identical file with a clone of its twin ("clone-dedupe") frees those blocks.
- **Identical builds.** Live rlxd trees hold about 1.8 GB of identical artifacts (§3.1), and a periodic clone-dedupe pass over idle, tagged build folders would get those back.
- **Seeding new trees.** A new Rust worktree could start its `target` as a clone of a sibling's. That saves the ~1-minute dependency build and costs almost no disk. Whether cargo reuses the seeded dependency units at a different worktree path needs a build to prove, so it's for the kit trial.

**GB saved.** About 9.5 GB now, in two parts:
- **Build output: about 8.0 GB.** That is §3.1's 9.48 GB found beyond the first copy, times the 85% of it that was byte-identical. About 6 GB of it is ws3's one-off copy of ws1's two rlxapp trees (6.06 GB in pairs). The recurring part, among live rlxd trees, is about 2 GB.
- **ws3's copied venvs: up to 1.54 GB,** also one-off. Their twins in ws1 already share blocks with the uv cache.

So ws3's copy gives back about 7.6 GB in all (6.06 + 1.54), the figure §5 and §6 use.

**RAM.** None: a clone is metadata. It also churns less page cache than a copy, as the free-page
column shows.

**Risks.**
- **mtimes:** a dedupe that changes a file's mtime can make cargo rebuild, so it must keep mtimes.
- **Live trees:** a file being written while it is deduped. Only idle trees qualify (no process with a cwd in the tree, no cargo lock held).
- **Portability:**
  - macOS APFS: `clonefile`.
  - Linux: btrfs and XFS (`FICLONE`); ext4 has no clones.
  - Windows: ReFS and Dev Drive only.
  - Everywhere else it must do nothing, never fall back to a copy.
- **Language independence:** kept, since it works on any tagged folder.

**Verdict:** pays, but mostly once. Shortlist #4.

### 3.5 Sparse or partial checkouts

**Method.** rlx's tracked files at rc `ab6178bb` were sized from `git ls-tree -r -l`.

| Part of a checkout | Size |
|---|---|
| All tracked files | 38.5 MB (1,154 files) |
| ↳ `tests/` | 21.1 MB |
| ↳ `src/` | 11.8 MB |
| ↳ `.test_durations` | 2.6 MB |
| ↳ `docs/` | 1.5 MB |
| A whole rlx worktree (the venv is a clone: about 0 real) | 0.39 GB |
| The repo's objects, shared by all its worktrees | one pack of 65.7 MB (62.7 MiB) at the time of measuring |

**GB saved.** A docs or review agent can't drop `src/` or `tests/`, so a sparse checkout saves a
few MB per worktree: under 0.1 GB across all 32 rlx worktrees.

**RAM.** None.

**Verdict:** doesn't pay.

### 3.6 Compressed archives of what is kept but rarely read

**Method.** Copies were archived into a scratch folder: `tar | zstd -T1 -3` (one thread), and
APFS transparent compression with `ditto --noclone --hfsCompression`. The sources were only read.

| Sample | Size | Archived | Ratio | Time | CPU, one core |
|---|---|---|---|---|---|
| A dead pytest worker folder (21,221 files, 295.6 MB apparent) | 360.9 MB du | 0.47 MB `.tar.zst` | ~770× | 9 s | about 25 s a GB |
| A set-aside scratch root (751 files) | 168.2 MB | 17.8 MB `.tar.zst` | 9.4× | 3 s | about 18 s a GB |
| A 212 MB slice of Rust build output | 212.3 MB | 54.5 MB `.tar.zst` | 3.9× | 1 s | about 5 s a GB |
| The same slice, APFS transparent compression | 212.3 MB | 68.1 MB du (373 of 745 files compressed) | 3.1× | 2 s | about 9 s a GB |

The timer counted whole seconds, so each time is ±0.5 s; for the build slice that puts the rate
anywhere from about 2.4 to 7 s a GB. The trials ran at load 22–39 on 14 CPUs. The rate depends on
the kind of data: many small files cost per file, not per byte, so the pytest folder is five
times slower a GB than build output.

A trap for the build task: `ditto --hfsCompression` without `--noclone` cloned the files and
compressed nothing.

**GB saved.**
- **pytest runs:** once §3.3 is in, little is left to archive.
- **Set-aside scratch roots:** about 0.7 GB of the 0.80 GB.
- **An idle Rust target parked as an archive:** keeps a quarter of its size (40.93 GB → about 10.5 GB at the measured ratio), and a restore takes seconds against a rebuild of about a minute or more. That is a middle step between cleaning and deleting for trees that are idle but not ended.

**RAM.** At rest, none. While packing, zstd -3 holds a window of a few MB, for about 5 s a GB of
build output and up to about 25 s a GB of many small files.

**Risks.**
- **CPU, by kind of data** (from the table above, one core each):
  - Rust build output: about 5 s a GB. Parking all 7 targets (40.93 GB) once would take about 3.2 min of one core, or 1.6–4.8 min within the timer's error.
  - Scratch roots: about 18 s a GB.
  - pytest folders: about 25 s a GB.
  - APFS transparent compression of build output: about 9 s a GB.

  It is real work, not synthetic load, but on a shared Mac it belongs behind the capacity gate.
- **Portability:** Python's standard library has zstd only from 3.14. On 3.11–3.13 it would be `tarfile` with gzip or xz, whose ratios on this data the build task must measure.
- **Transparent compression:** macOS-only, and undone the moment cargo rewrites a file.

**Verdict:** pays modestly, for parked trees only. Shortlist #5, optional.

### 3.7 Transcript retention (measured only; the policy is the owner's)

| Age | Transcripts | Size |
|---|---|---|
| Under 1 day | 31 | 151.0 MB |
| 1 to 7 days | 153 | 483.0 MB |
| 7 to 30 days | 9 | 40.7 MB |
| Over 30 days | 0 | 0 |

That is account slot 1 only (`~/.claude/projects`, 0.69 GB with its other files). The managed
slots' and Codex's transcripts sit inside the rlx home's 27.62 GB and were not read. Nothing
older than 30 days exists, consistent with Claude Code's default 30-day cleanup period.

## 4. Ranked shortlist

| # | Technique | Saves now | Size | Fits OA6's order |
|---|---|---|---|---|
| 1 | pytest `tmp_path_retention_policy = "failed"` | ~19 GB (17.7–19.3 GB across two readings) | S | empties step 2, "older pytest runs" |
| 2 | Clean idle Rust trees' workspace units | ~21.7 GB (the two big rlxd trees) | M | the first move of step 1 for trees idle but not ended |
| 3 | Remove tagged build output when an agent ends | up to 40.93 GB (all 7 trees; overlaps #2) | M | does step 1 at the end of an agent, before any limit is crossed |
| 4 | Clone-dedupe identical build artifacts in idle trees | ~9.5 GB: 8.0 GB of build output and 1.54 GB of ws3's venvs (≈7.6 GB of it one-off, ws3's copy) | M | runs before step 1 deletes anything |
| 5 | Park idle Rust targets as archives (optional) | ~30 GB if all 7 were parked instead of kept | M | between #2 and delete, for trees idle but not ended |

Not recommended:
- a shared `CARGO_TARGET_DIR` (about 2 GB, at the price of whole-build lock waits and colliding binaries);
- sparse checkouts (under 0.1 GB).

**How the shortlist sits under OA6's limit.**
- **The limit today:** min(10% of 278.6 GB free, 25 GB) = **25 GB**.
- **What counts:** the fleet's worktrees plus agent and test temp. At 01:48 that came to 51.44 + 17.71 + 1.07 = **70.2 GB**.
- **#1** takes it to about 52.5 GB.
- **#2 and #3** take it under the limit (11.6 GB), but only as the Rust trees' agents go idle or end.
- **OA6's prompt to managers** (step 4) is left for the trees in active use.

du counts the clone venvs in full: up to about 2.3 GB of overstatement here. That is the du of
the 13 venvs that clone the uv cache (3.87 GB of venvs less ws3's six byte copies, 1.54 GB). It
is an upper bound, since files a venv wrote itself, such as bytecode, are its own blocks. An
overstatement is the safe direction for a limit, so OA6 can keep du.

### Build-task sketches

**#1. pytest keeps only failed tests' folders (S).**
- **Files:**
  - `pyproject.toml`: `tmp_path_retention_policy = "failed"` under `[tool.pytest.ini_options]`.
  - A guard test that reads the ini value, so an edit can't drop it.
  - One line in the testing notes on `-o tmp_path_retention_policy=all` for debugging.
- **Optional, same task:** `tests/conftest.py` removes each test's home at teardown. `isolated_user_home` makes it beside `tmp_path`, as `<tmp_path>-home`, and never removes it. They hold almost nothing: at the doc review's reading (04:04), the two roots had 80,950 of them, about 1 MB in all, so the ~19 GB stands either way.
- **Acceptance:**
  - a passing `rlx fleet gate -- pytest -n 3` run leaves no bytes under its basetemp (empty per-test homes may stay unless the optional item is done);
  - a run with a deliberately failing test leaves no bytes beyond that test's folder;
  - the full suite's time is within noise;
  - CI's 3.11, 3.12 and Windows legs are green.
- **Forward merge:** it reaches ws2's train when rc/0.10.3 merges forward. That is the manager's call.

**#2. Clean idle Rust trees' own crates (M).**
- **What it does:** for a tagged cargo `target` in a tree that is idle, it removes the workspace members' units and the incremental cache, or runs `cargo clean --workspace` there, and keeps the dependency units.
  - Idle means no process has its cwd there, cargo's build lock is free, and the agent is not working.
  - Trigger: the target is over a size (for example 4 GB) or over a multiple of its dependency units.
- **Files:**
  - `src/aisquare/core/cargo_targets.py` (new): finds a tagged cargo `target`, reads the workspace members from `Cargo.toml` with `tomllib`, and lists their unit folders and `incremental/`;
  - `src/aisquare/services/tidy.py`: plan items, so tidy shows and confirms the same list;
  - `tests/test_cargo_targets.py` (new): stand-in trees.
- **Acceptance:**
  - in the sandbox kit, a seeded bloated stand-in target shrinks to its dependency units;
  - a tree with a process in it, or a held `.cargo-lock`, is skipped;
  - `--dry-run` matches what is removed;
  - a real `cargo clean --workspace --dry-run` agrees with the plan on one tree, run by the owner.
- **Language note:** it is cargo-specific by design, the only one on this list.

**#3. Build output goes when its agent ends (M).**
- **What it does:** `agent_tmp`'s end sweep, or the same "ended" rule beside it, removes the `CACHEDIR.TAG` folders inside the ended agent's worktree.
  - "Ended" means not paused, not mid hand-over, and past `GRACE`.
  - It never touches a repository, and never anything outside the worktree.
  - It writes one feed line of kind `notice`: no bell, no red.
- **Files:** `services/agent_tmp.py` (or the fleet's end path), `core/cachedir.py` (reused), tests.
- **Acceptance:**
  - in the kit, an ended stand-in agent's tagged folders go after `GRACE`;
  - a paused agent's and a hand-over's stay;
  - `rlx tidy`'s plan agrees;
  - on Windows a held file leaves the folder for the next sweep.

**#4. Clone-dedupe in idle tagged folders (M).**
- **What it does:** groups files in idle trees by relative path and size, compares them byte for byte, and replaces each duplicate with a clone of its twin.
  - The clone goes to a temporary name in the same folder and is renamed over the duplicate, keeping its mode and mtimes.
  - `clonefile` on macOS, `FICLONE` on Linux; on Windows, and on a volume without clones, it does nothing.
- **Files:** a new `core/clones.py`, a `services/tidy` plan item, tests on a scratch APFS folder.
- **Acceptance:**
  - df frees the duplicate bytes, checked with the `F_LOG2PHYS_EXT` probe used here;
  - mtimes are unchanged, so a stand-in cargo fingerprint stays fresh;
  - no file in a live tree is touched.

**#5. Park an idle target as an archive (M, optional, after #2 and #3).**
- **What it does:** packs an idle tree's tagged build folder into one archive beside it and restores it before the agent resumes.
- **Files:**
  - `src/aisquare/core/build_archive.py` (new): pack and restore with the standard library's codecs, keeping modes and mtimes so cargo's fingerprints stay fresh;
  - `src/aisquare/services/tidy.py`: a "park" plan item for idle trees;
  - `src/aisquare/services/fleet.py`: `resume`, and every path that starts an agent in an existing worktree, restores the archive first;
  - `src/aisquare/core/load.py`: the capacity gate it waits behind (reused);
  - `tests/test_build_archive.py` (new).
- **Acceptance:**
  - it measures this Mac's ratio with the stdlib codecs available on 3.11;
  - restore is byte-identical;
  - it runs behind the capacity gate.

## 5. Findings outside the candidates (for the owner)

- **ws3 is a byte copy of ws1, made on 2026-12-02 at 13:16.** 21 of its 24 worktrees are in it, and none of it is cloned.
  - 13 of the copies (about 3.9 GB) point their `.git` file at repositories that no longer exist.
  - 8 rlxapp copies point at ws1's own worktree records, so git in a copy uses ws1's index for that worktree.
  - No repository lists these trees, so neither `fleet reap` nor `git worktree prune` will ever see them.
  - If they stay, §3.4's clone-dedupe gets back about 7.6 GB of their blocks.
- **ws2's `reviewer-pr674`** holds a `rlxd/target` (1.97 GB) beside no Rust sources. It is tagged and inside that agent's worktree, so #3 removes it once that agent ends.
- **`node_modules`** (2.12 GB in 9 trees) has no `CACHEDIR.TAG`, so tag-based cleanup skips it. A name rule would break `core.cachedir`'s "never by a folder's name".

## 6. Questions for the owner

1. **ws3's 21 copied worktrees: keep them or remove them?** 13 point at repositories that no longer exist (about 3.9 GB). The other 8, rlxapp copies, point at ws1's live worktree records, so a git command run in one of them reads and writes ws1's index for that worktree. No repository lists any of them, so `fleet reap` and `git worktree prune` never will. If they stay, #4 gets back about 7.6 GB of their blocks.
2. **May cleanup find `node_modules` by its name?** It is 2.12 GB in 9 trees, with no `CACHEDIR.TAG`. Today rlx never goes by a folder's name.
3. **How long should transcripts be kept?** Nothing is older than 30 days today, Claude Code's default cleanup period. Account slot 1 holds 0.69 GB, 0.63 GB of it under a week old. The other slots' and Codex's transcripts are inside the home and weren't read.
4. **May rlx look inside its home?** It is 27.62 GB here and was 44.1 GB in OA6's reading the same day. Until then it stays one number, and the gap stays unexplained.
5. **Go ahead with #1–#4 as build tasks?** #5 is optional, after #2 and #3.
