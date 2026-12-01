# Owner-run probes

Probes run the real Claude Code, signed in, so CI never runs them. Each says which of its
steps make a model turn, and none prints a prompt's answer, a connector's content or a
URL's query.

## `connectors_route.sh`: rlxd's connectors, phase 1

For task #36 (handoff 0.10.3, 2.4, 5.3's listing, 5.5 and 7.7). It needs Claude Code
signed in with a claude.ai connector connected (`CONNECTOR`, default `claude.ai Slack`),
a built rlxd (`cargo build -p rlxd`), `jq`, and `uvx` for P7's schema check.

```sh
rlxd/tests/probes/connectors_route.sh            # P1-P3, P5-P7
rlxd/tests/probes/connectors_route.sh --login    # and P4, a real `claude mcp login`
```

P5 writes up to three session transcripts (one short turn each) in your real Claude Code
config dir (`$CLAUDE_CONFIG_DIR`, else `~/.claude`), under `projects/<its temp folder>/`,
and removes them, and that folder, when it is done.

Every Claude Code it starts itself (P1, P5) runs in an empty folder with no user or local
settings (`--setting-sources project`), asks for no permission (`--permission-mode
dontAsk`), and has each tool call it attempts denied by rlxd's own probe hook (`rlxd
__probe-deny`). P6 and P7 go through rlxd. `--login` runs a real `claude mcp login`, which
signs the connector in again: finishing it in the browser replaces its sign-in.

It keeps what it saw in a temp folder it names, and writes `summary.tsv` there. The steps:

| Step | What it finds | What rlxd does with it |
|---|---|---|
| P1 | Whether `system/init` comes before the first message under `--input-format stream-json` (one turn) | Route 1 (`connectors.gate_before_turn`) only if yes; route 2, the default, stays otherwise |
| P2 | Whether `system/init`'s tools carry MCP annotations, and that a connector's tools are under `mcp__<name>__`, the name as rlxd writes it (non-`[A-Za-z0-9_-]` as `_`; for a `claude.ai ` connector, runs of `_` as one and none at the ends) | `read_only_hint` is `null` unless they do (5.3); the cache's tools are those under the prefix |
| P3 | That `--max-turns 1` is taken | The one-turn probe's command line |
| P4 | `claude mcp login <name>`'s output: a URL, `https://`, its masked form (`--login` only; it signs the connector in again) | `connectors.login` reads the first URL on the PTY's screen |
| P5 | Whether a second start with the same `--session-id` is refused while the first's session file is there, and taken once it is removed (three turns) | After a first attempt's missed try, rlxd removes its session file; a resumed attempt's file is only cut back to its length before the attempt |
| P6 | 5.5's `[real, connectors]`: `RUNS` runs of a one-word prompt with `needs_connectors` (`RUNS` turns at most) | Each must end `run.done` with the connector connected, or `run.failed {reason: "connectors"}` naming it; none `run.done` without it |
| P7 | 7.7's `[real, connectors]` list: `connectors.list` valid against `connectors.json`, whether any hint is not `null`, and a one-turn refresh (one turn) | `connectors.list` |

P6's "otherwise" count must be 0. P1's and P2's answers decide the route rlxd announces
and whether hints are read; P5's whether the removal is needed.

## `connector_map.sh`: each account's connectors, with no turn

For task #14 (acceptance 6): rlxd's connector map on your real accounts. It makes no
model turn and calls no connector's tool. It needs Claude Code signed in, `jq`, `uv`, and
rlxd built with its test methods (`cargo build -p rlxd --features debug-methods`), whose
`RLXD_TEST_*` switches turn the no-turn route on (a release build keeps it off until this
probe has passed).

```sh
rlxd/tests/probes/connector_map.sh
```

It prints slots, connector names, kinds and statuses only: never an email, an account
id, a login mark or a home's path. Its folder keeps only that (`summary.tsv`,
`map.txt` and `identity-tools.txt`); what it reads to get there (the brain's reply, the temp rlxd home, `claude mcp
list`'s output) is in a private temp folder it deletes when it ends. Each read starts Claude Code in an empty folder of the
probe's rlxd home with no session (`--no-session-persistence`) and project settings only,
on that account's home, which Claude Code may update as any start of it does. M3 runs
`claude mcp list` in each account's home, which starts each local MCP server to check it.

| Step | What it finds | What rlxd does with it |
|---|---|---|
| M1 | The brain's `accounts` (this checkout's), read-only: the slots, and whether each has a login mark | The accounts the map holds |
| M2 | `connectors.list {refresh: true}` through a test build of rlxd in a temp home, with `connectors.no_turn` on: `model_turns` 0, valid against `connectors.json`, and each account's connectors (name, kind, status, tool count) | The map; a release build announces `connectors.no_turn` once this matches the brief's measured table |
| M3 | Whether user-scope local MCP servers (kind `mcp`) show up under rlxd's `--setting-sources project`, against `claude mcp list` in each account's home | Whether the map's local servers are complete |
| M4 | Per account, the read-only tool names of Slack, Gmail and Calendar, from M2's listing (names and `read_only_hint` only: no content, no call) | The identity table (task #14, step 2), which holds no release entry until the owner names each connector's tool and a sample of its answer |

## `erase_evidence.py`: where Claude Code keeps a session's files, and its storage backend

For tasks #50 (the privacy-grade `space.erase`, hub #2519/#4436) and #58 (Claude Code's
storage-v5 backend, hub #4875 and its four conditions of 2026-11-30). Unlike the probes
above it runs no Claude Code at all and needs no sign-in: it reads published builds as
bytes and never runs one. It needs `npm`, `zstd` and Python 3, and makes plain GETs of
public files only: npm's registry and `https://downloads.claude.ai/claude-code-releases`.

```sh
rlxd/tests/probes/erase_evidence.py --self-test     # offline: every broken build unverified
rlxd/tests/probes/erase_evidence.py "$work" evidence.json \
    --platform darwin-arm64 --platform darwin-x64 2.1.333
rlxd/tests/probes/erase_evidence.py --merge evidence.json rlxd/tests/probes/storage_v5_evidence.json
```

For each (version, platform) it reads every build Claude Code publishes, each deleted as
soon as it is read:

- the npm platform package, `@anthropic-ai/claude-code-<platform>@<version>` (`npm pack`
  runs no install script), whose Bun single-file binary it maps by its own module table;
- the native installer's binary: when `<version>/manifest.json`'s SHA-256 for the
  platform is the npm binary's, it is that same file, since the installer and the updater
  install nothing else; otherwise its `claude.zst` is fetched, checked against both
  manifests and read like the npm one;
- on darwin, the `claude.app.tar.zst` bundle the updater may install instead, checked
  against `manifest.zst.json`: its one binary is read like the npm one, and each of its
  other files is listed (name, size, SHA-256) and scanned for the names V4 looks for;
- once per version, the npm wrapper `@anthropic-ai/claude-code` (V0): it names no URL, and
  links or runs the platform package's binary.

On each binary it checks the file layout (task #50: the function writing each per-session
path, `file-history/<sid>/`, `tasks/<listId>/`, `debug/<sid>.txt`, `session-env/<sid>/`,
`projects/<folder>/<sid>/`'s `subagents/` and `tool-results/`, the own per-session purge,
and no code joining a path into `todos/`), and the storage backend (task #58): V1, the
only factory, `tryCreateV5Backend`, is a stub; V2, the env pin builds with it alone, and
the adopter hands on only the pin's backend; V3, the remote flag `tengu_hover_rest` and
`CLAUDE_CODE_HOVER_REST` only choose among those, read nowhere else but in known inert
places; V4, no backend is defined (`statMeta` nowhere, `listEntries` only the known
non-backends), and no other module nor Bun's runtime names one; V5, its own "today's
direct file access" line (supporting); V6, the updater installs only what the manifests'
SHA-256 names. `erase_layouts.rs`'s module doc quotes each for 2.1.332.

A pair is `absent` only when every check holds on every build; anything not found, not
matching or not fetched leaves it `unverified`, with the reasons. `--summary` writes what
is checked in: each pair's verdict, every build's SHA-256 and its module graph's, the
chunk each check found, and each bundle's files. `--merge` adds a run's pairs to the
checked-in file and keeps every row already there. `--self-test` builds broken binaries
(each check missing in turn, a zstd-compressed module, a bundle file, a merge) and needs
`zstd`; it prints how many broken builds it tried, every one of them unverified.

`--memory "$work" rlxd/tests/probes/storage_v5_evidence.json [VERSION=PLATFORM …]`
(task #68, the hub's static standard of 2026-11-30) reads each pair's npm binary again,
every pair of the file by default, and writes its `memory` verdict back as it goes. It is
`proven` only when the binary is the one the file holds (its SHA-256), every check holds,
and the native build is the same file and each bundle binary the same module graph: M1,
Claude Code's memory gate reads `CLAUDE_CODE_DISABLE_AUTO_MEMORY` before any setting and
nothing else forces it on; M3, the hosted memory path is off unless
`CLAUDE_CODE_POST_TURN_MEMORY`, which rlxd never passes; and S1-S8, each gated subsystem's
check, located by a string of its own (the memory prompt, extractMemories, the recall
selector, the memory files loaded at start, the unsaved sync, agent memory, the team
memory store and auto-dream); and E1-E3, how a settings `env` reaches the gate (the
tester's B1 on #718): the legacy global config's env (`.config.json` when it isn't
empty, else `.claude.json`) is applied first, then each enabled
source's env onto `process.env`, in the fixed order user, project, local, `--settings`,
policy, and no drop set names the switch. rlxd puts the switch in its `--settings` env
too, so the space's project settings and the legacy env can't turn it back on. M4, the
telemetry naming the switch, is supporting. The self-test breaks each in turn, and none
is proven then.

**Adding a newer Claude Code version**, such as 2.1.333, which stays "some data may
remain" in `space.erase` until it is read:

1. Run it for the platforms to cover, one or more `--platform` at a time, into a work
   `evidence.json` of its own (a pair already there is kept, not read again). For a Mac,
   both `darwin-arm64` and `darwin-x64`; for Linux, the arch's glibc and musl pair; for
   Windows, `win32-x64` and `win32-arm64`: `space.erase` needs every platform of this
   machine's family.
2. Read the file layout and each `unverified` reason. A new version may move code: when a
   pattern no longer finds its function, read the new code and change the pattern only if
   the code still does the same thing, never to make a check pass.
3. `--merge evidence.json rlxd/tests/probes/storage_v5_evidence.json` adds the new pairs
   to the checked-in file, keeping the 34 read before. Then
   `--memory "$work" rlxd/tests/probes/storage_v5_evidence.json 2.1.333=darwin-arm64 …`
   gives each new pair its `memory` verdict (a pair read again loses its verdict until
   then).
4. Add the version's file layout row to `ROWS` if it is new, with its chunks in the doc's
   table, and each `absent` pair to `NO_BACKEND`, with its hashes from the file and
   `memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY")` where its `memory` is
   `proven` (else `None`); then add
   the pairs to the list that
   `the_pairs_read_are_every_platform_of_2_1_332_and_darwin_from_2_1_318` pins. `cargo
   test -p rlxd erase_layouts` checks every row against the file, and that the file names
   no other pair absent.

A version without a row is never guessed at: `space.erase` erases only its transcript,
and names the run in `skipped_unverified`. A version without its pairs in `NO_BACKEND`
keeps `storage_backend_unverified`, and the erase is not complete. So does a run whose
binary (each start's SHA-256, recorded by rlxd) is no build in the checked-in evidence for
its version, a run that
started a Claude Code whose init named no version, a run record rlxd could not read, and
a downloads mirror named in the run's server-managed settings (`remote-settings.json`,
and an organization's `state/hybrid-settings*.json`) or this machine's managed settings
(`crates/rlxd/src/runner/mirror.rs`). Claude Code's memory (`memory`) is named
whenever the space had a run, unless every start had it off on a pair `proven` for the
switch and rlxd saw the space's memory unchanged by each start
(`crates/rlxd/src/runner/observe.rs`).
