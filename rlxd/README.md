# rlxd

rlx's engine: one long-running local daemon per home. It hosts processes (PTYs and
headless Claude Code runs), receives hooks, runs the user's scheduler, and pushes
events to its clients: the TUI, rlxapp and Remote. Python stays the orchestration
brain and the TUI. The plan is `docs/plans/0.11.0-handoff.md`, section 1.

This is the daemon's core (1.3, 7.2, 7.4), its event bus (1.7, 7.3) and the app gate's
authentication (5.1): one rlxd per home, on a local socket or a named pipe, a token
`hello`, the envelope on every reply, `status`, `events.subscribe`, and per-device gate
credentials with the peer identity check, and the headless runner with its spaces (2.1,
2.5, 7.5). The PTY host and the rest arrive with later items, each a method on this
socket that publishes on the bus. `rlxd-hook` answers `--version` only for now.

```
rlxd/
  crates/rlxd-proto/   wire types, schema_version, JSON Schemas (schemars); no I/O
  crates/rlxd-client/  the library rlxapp depends on: the home's paths, connect, hello,
                       call, subscribe
  crates/rlxd/         the daemon: serve, status, stop, call, events, and the bus
  crates/rlxd-hook/    the tiny hook client (`--version` only for now)
  crates/fake-claude/  the tests' stand-in for Claude Code (a test-only binary)
  schemas/v1/          generated from rlxd-proto and checked in; CI fails on drift
  tests/fixtures/      fake-claude scenarios
```

## The daemon

```sh
rlxd serve [--detach] [--gate-dev-mode] [--service | --at-login]
                        # run rlxd for this home; --detach returns once it takes connections (--gate-dev-mode: dev builds only); --service runs the rlx service too
rlxd status [--json]    # what it is, who is connected, the gate's mode, and Claude Code's sign-in
rlxd stop               # stop it, and wait until it has
rlxd autostart on|off   # start rlx at login, or not: rlx adds or takes away the login item
rlxd call [--as-app] [--role R] [--client NAME]
          [--gate-credential C | --gate-credential-file F] [--token T | --token-file F]
          [--protocol-version N] [--env JSON] [--socket PATH] [--raw] <method> [<params-json> | -]
          # --as-app, --gate-credential-file: gate dev mode builds only
rlxd pipe [--role cli|tui|remote] [--client NAME]
                        # keep one connection open for the program that started it
rlxd events [--as-app] [--topics a,b] [--since SEQ] [--follow] [--until TYPE[,TYPE…]]
            [--limit N] [--timeout S] [--socket PATH] [--token T | --token-file F]
            [--gate-credential-file F]  # --as-app, --gate-credential-file: dev builds only
rlxd here [--json] [--start] [--show-token] [--protocols VERSIONS]
                        # what is installed and running here: rlx.app's probe over SSH
rlxd gate devices       # the devices paired as the app gate: route, created, last seen
rlxd gate pair [--request-id ID [--deny | --force]]  # list or answer pairings: any while none is paired, then pin requests (with the code)
rlxd gate requests      # the pairing requests this host may answer
rlxd gate approve <id> [--force]  # confirm one; an unsigned app's at a terminal, with its code
rlxd gate deny <id>     # deny one
rlxd gate unpair [<device> | --all]      # unpair one device, or every device (the reset)
```

- **The home** is where rlx 0.10.2 finds it: `RLX_HOME`, else `AISQUARE_HOME` (either one
  naming `~/.aisquare` is read as neither), else `~/.rlx` if it exists, else `~/.aisquare`
  if it exists, else `~/.rlx`. `rlxd-client`'s `Home` resolves it as rlx does, held to the
  cases in `tests/fixtures/home-rule.json`, and derives every path below from it, in one
  place. rlx names it to every rlxd it runs, in `RLX_HOME`.
- **One per home.** `<home>/run/rlxd.lock` is held while rlxd runs, with the lock
  primitive Python's `core.locking` takes: `flock` on POSIX, `LockFileEx` on byte 0 on
  Windows. A second `rlxd serve` exits 1 with `already_running`.
- **A stop only when it holds nothing.** `rlxd call stop_if_idle` (the `cli` role alone) stops
  rlxd as `rlxd stop` does, or refuses with `not_idle`, its message naming what rlxd holds: a
  live PTY, a connector sign-in going (from its reply, before its PTY is there), a run going
  or queued, an enabled job, a connected app, TUI or Remote client, or the rlx service. The
  look and the stop are one step. A request that would start work (`pty.spawn`, a run, a job,
  the service, a connector's login or call) is served before the look, which then sees it, or
  is refused with `stopping` and nothing started, so asking again once rlxd is back is safe.
  `rlx` ends the host its fleet doesn't use this way (#88), never by looking and then stopping.
  `{"ptys_only": true}` lets nothing but a live PTY keep it: a person's quit, once each agent in
  rlxd was named to them and ended (#101).
- **The service alone.** `rlxd call service.stop` ends the rlx service's tray and child, and
  `service.restart` ends them and starts the child again at once (the `cli` role alone). rlxd
  and every agent in it run on.
- **One connection, kept.** `rlxd pipe` says `hello` and prints its reply, whose id is 0. Then
  stdin's bytes go to rlxd and rlxd's to stdout, both at once, so a program asks and listens
  for as long as it likes with no process a request. It says it is `cli`, unless `--role` says
  `tui` or `remote`, which `stop_if_idle` counts as a client that keeps rlxd up. It ends at
  once when stdin ends (a reply still on its way is dropped) and when rlxd does. It exits 0
  for stdin's end, 1 when `hello` was refused or rlxd ended it, and 3 when no rlxd runs. rlx's
  TUI holds one while it shows agents on rlxd, and one for each pane of them on screen (#89).
  `--client` names it, as `pty.list` then says of a size it owns: a TUI's is
  `rlx-tui:<pid>:<where>`, `where` being `ssh`, `mac` or `local`.
- **Params on stdin.** `rlxd call <method> -` reads its params from stdin. Prefer it for typed
  text and environments: a command line shows in `ps` to every user, and Linux takes at most
  128 KiB in one argument.
- **Where clients connect.** On macOS and Linux, `<home>/run/rlxd.sock` (0600, in a 0700
  folder). For a home nested too deep for that path to fit the OS's socket path limit,
  the short socket `/tmp/rlxd-<uid>/<hash of home>.sock` instead: see
  [Long homes](#long-homes-the-short-socket). On Windows, the named pipe
  `\\.\pipe\rlxd-<hash of home>`, whose DACL holds one entry, for the user rlxd runs as.
  A client checks that the pipe's server runs as its own user before it sends the token.
- **The token,** `<home>/rlxd/token` (0600), is made once. `hello` must carry it.
- **The registry.** While it runs, rlxd has a `kind: "rlxd"` record in `<home>/daemons/`
  (4.1), in the format of Python's `core.registry` and `core.daemons`: held by its
  `<id>.lock`, rewritten every 5 s, removed on stop. After a kill its lock is free, so it
  reads as dead.
- **The rlx service** (#19, SP1; handoff addendum 7.1) runs under rlxd only when asked:
  `rlxd serve --service`, `--at-login` (what the login item's `rlx service run --at-login`
  becomes, where an rlxd that already runs is no failure: exit 0), or the method
  `service.start` on a running rlxd (any of them on a home whose rlxd runs asks it, and
  exits 0). rlxd then runs `rlx service run --under-rlxd` (the `rlx` the brain runs), with
  `RLXD_SERVICE_PARENT` naming its own pid, which the child checks against its parent's,
  in a tree of its own (a process group, a kill-on-close Job) with its stdin as its
  lifeline: rlxd's stop, or its death, ends it. A child that ends is started again with the
  brain's backoff (250 ms, doubling to 30 s, from the start after one that ran 30 s); one
  that says `{"ended": why}` first (asked to quit, refused to start) is not, until asked.
  rlxd registers it as kind `service` (not restartable), and starts the tray process it
  asks for (`{"tray": {argv, env}}` on its stdout, `{"tray": null}` to stop it), in a tree
  of its own with a lifeline too, saying `tray_started`, `tray_ended` or `tray_failed` on the
  child's stdin: the child never starts a tray itself, so there is one. Its stderr is
  `<home>/rlxd/logs/service.log`, the tray's output `tray.log`. `status.service` says
  `wanted`, the child's `pid`, `restarts`, why none runs (`error`: `service_not_found`,
  `service_start_failed`, `service_exited`, `service_ended`, `service_unsupported`),
  `backoff_ms`, and `tray_pid`. The stop, before the brain's: the tray (its stdin closed,
  SIGTERM, 3 s, SIGKILL), then the child (its stdin closed, 10 s to wind Remote down,
  SIGTERM, 2 s, SIGKILL); `rlxd stop` waits 30 s for it all, past the about 23 s rlxd's
  whole stop takes at most. One the OS started at login says so: `status.service.at_login`.
- **The fleet watcher** (#105; handoff 3.3, 7.3) is the `fleet` and `board` topics' one
  publisher. rlxd runs `rlx fleet watch --under-rlxd` (the `rlx` the brain runs, with
  `RLXD_WATCH_PARENT` naming rlxd's pid, in a tree of its own with its stdin as its
  lifeline) while a followed `events.subscribe` of an `app`, `cli` or `tui` connection
  NAMES `fleet` or `board`, and ends it 30 s after the last such stream ends, so a window
  hidden and shown inside that time restarts nothing. A stream of every topic, a replay and
  a `remote` stream start none. rlxd tells it the topics wanted (`watch-input.json`), and
  publishes, for `app`, `cli` and `tui` alone, only its lines that decode
  (`watch-output.json`): five types, every field known, after its hello. A line over 64 KiB
  or one that doesn't decode is dropped, told once a streak; past 600 lines at once, or 200
  a second on end, the rest are dropped, and one `daemon.gap` per topic says so once it has
  been quiet a second. A watcher that ends while streams follow is started again with the
  brain's backoff; one whose hello names another protocol is `watcher_incompatible`. It is
  registered as kind `fleet_watch`, logs to `<home>/rlxd/logs/watch.log`, never keeps rlxd
  running, and is ended first when rlxd stops. `status.watcher` says `running`, `pid`, the
  `topics` followed, `since` (the seq of the gaps its start published), `restarts`, why none
  runs (`error`: `watcher_not_found`, `watcher_start_failed`, `watcher_exited`,
  `watcher_incompatible`) and `backoff_ms`. A test build alone can shorten the 30 s
  (`RLXD_TEST_WATCH_LINGER_MS`).
- **Start at login** (#19, SP2; handoff addendum 7.2) is rlx's: one login item per home, the
  one 0.10.2's `rlx service` made, which runs `<rlxd> serve --at-login` where rlxd is
  installed (`services/service_login.py`). `rlxd autostart on` runs `rlx --json service
  install --no-linger`, `off` runs `rlx --json service uninstall` (the `rlx` the brain runs,
  told this home); a failure is `autostart_failed`, in rlx's words. The one store of the
  choice is `config.toml`'s `[service] start_at_login`: rlxd's settings refuse, with
  `unknown_setting`, any key with a part `start_at_login` or `autostart`. `status.autostart`
  is `{choice: true | false | null, registered}`, as `rlx --json service reconcile` last
  read it: the service's child reads it as it starts and every ten minutes, and
  `autostart.refresh` (as `rlxd autostart` asks) runs it. Absent until one of those has.
  Reconcile writes the choice off when the OS took the item away (its file removed, off in
  Login Items, its unit disabled or masked), and never adds it back. Native Windows runs no rlx
  service in this release: `service.start` starts nothing, and says `service_unsupported`.
- **The gate** (5.1). Only rlx's app may hold the gate role, proven two ways:
  - **A per-device gate credential**, separate from the token. `gate.pair {device?,
    gate_credential?}` mints a named device's credential and returns it once; rlxd keeps
    only its SHA-256 in `<home>/rlxd/gate.json` (0600), with the device's route
    (`local`), when it was made and when it was last seen. The first pairing is trust
    on first use. Re-pairing a device needs its current credential, and drops every
    connection that used the old one: a last `not_gate` envelope with no `id`, which
    also ends an event stream the connection carries. A new device, once one is paired, waits up to
    120 s for an approval from a paired app, which lists the requests with
    `gate.pair_requests` and answers with `gate.pair_answer`. The user on the host lists
    and answers them only while no device is paired (`rlxd gate pair`, a cli or tui
    connection): the first device, and once after `rlxd gate unpair --all`; any other
    time that gets `not_gate`, in dev mode too (the hub's ruling on review #1991, so
    same-user code can't ask on one connection and approve on another). `rlxd gate pair`
    lists each waiting request with its id, device name, route and the process that
    asked (pid and binary), and approves only the one `--request-id` names. A host
    approval counts once: it is checked again when the credential is minted. A request whose client
    leaves is withdrawn, and a credential whose reply can't be delivered is revoked, so
    no device is left paired with a credential nobody received; an undelivered
    re-pairing keeps the device's old credential. That holds when rlxd stops with the
    reply still unsent too. Device names are NFKC-normalized and trimmed, then may hold
    only spaces, and letters, digits, `.`, `_` and `-` that UTS #39 allows in
    identifiers, in one script, and must not look blank. So combining letters and
    fillers are refused, and so is every letter of the scripts UTS #39 marks Limited
    Use or Excluded, such as Cherokee, Inuktitut, Tifinagh or Javanese: a security
    trade-off, accepted for the gate, and the refusal says so. Names that only look
    alike (by their UTS #39 skeleton, with diacritics, case and spacing aside, so
    `laptọp` and `café` compare as `laptop` and `cafe`) count as one, so they are
    unique, and a new device may take the name of one the user unpaired, or a
    look-alike, only with `--force`.
    `rlxd gate unpair [<device> | --all]` is the only reset (with no device, every
    device, as `--all` says outright); unpairing one device never touches another.
  - **The audit, and the `gate` topic.** Every pairing, answer and unpairing is appended
    to `<home>/rlxd/gate-audit.jsonl` (0600, fsynced, before its reply) with who approved
    it, `approved_by`: a paired device's name, `cli-tofu` (the very first pairing),
    `cli-reset` (`unpair --all`, and a pairing while none is paired after that) or `cli`
    (one device unpaired). No device may take one of those names, nor one that looks
    like it or differs only in case, spaces, `.`, `_` or `-` (`cli_reset`). A pairing's
    and an answer's record keeps the process that asked, its pid and binary, and a
    pairing's its `trust` (below). It never
    holds a credential, a hash or the token, and it outlives `gate.json`. A paired app reads it
    with `gate.audit {limit?}`. The same changes, and the requests as they come and go
    (`gate.pair_requested`, `gate.pair_answered`, `gate.pair_withdrawn`,
    `gate.pair_expired`, `gate.paired`, `gate.unpaired`, `gate.pair_undone`), go out on
    the `gate` topic, which only app connections read: a cli, tui or remote stream
    never carries them, and one that names the topic gets `not_gate`. An app
    connection an unpairing drops gets its `gate.unpaired` before its `not_gate`. When
    the audit can't be written, a pairing or an answer fails and changes nothing; an
    unpairing goes on, logged loudly. A `hello {role: "app"}` without a paired device's credential (an empty one
    included) gets `not_gate`, and so does anything else the gate refuses. A client
    that half-closes its connection still gets every reply; one that goes away entirely
    withdraws its waiting request.
  - **The peer's identity**, checked for a device paired locally, on every gate hello
    and every `gate.pair`. What rlx's app is lives in one table, `APP` in
    `crates/rlxd/src/peer.rs`, filled from what its installers ship: `rlxapp` on every OS,
    at `/Applications/rlx.app/Contents/MacOS/rlxapp`, `%LOCALAPPDATA%\rlx\rlxapp.exe`
    (NSIS, per user), `%ProgramFiles%\rlx\rlxapp.exe` (MSI, per machine) and
    `/usr/bin/rlxapp` (.deb, .rpm), or an AppImage's `usr/bin/rlxapp`.
    - **Signed or unsigned is decided when rlxd is built.** rlx's app has no Apple Team
      ID and no Windows code-signing certificate yet, so it ships **unsigned**, and so do
      the rlxd builds that pair it. rlx's app's signer is a build-time value:
      `RLXD_MACOS_TEAM_ID`, and `RLXD_WINDOWS_SIGNER_SUBJECT` with
      `RLXD_WINDOWS_SIGNER_ISSUER` (both or neither), in `cargo build`'s environment.
      Nothing at run time names it: not the home, the config or rlxd's environment. With
      it set, the signature is **required**, and nothing falls back to unsigned. `rlxd
      status` says which build it is: `gate_trust` is `signed` or `unsigned`.
    - **Signed.** macOS: the `LOCAL_PEERTOKEN` audit token, checked by Security.framework
      against the requirement (Apple's anchor, the identifier `studio.aisquare.rlx` and
      the team), plus the hardened runtime and no injection entitlements. Windows: the
      pipe client's process, opened at once and held, its creation time, its image path,
      and the Authenticode signature (revocation checked, offline from the cache) of the
      file that image is mapped from, whose signer's full subject and issuer must be the
      publisher's. Linux has no signer.
    - **Unsigned, the weaker guarantee.** It rests on the install's location and
      permissions and on the credential, not a signature. Each check must pass, and any
      it can't make (a path it can't resolve, an owner it can't read) refuses. macOS: the
      audit-token process runs the file at `/Applications/rlx.app/Contents/MacOS/rlxapp`
      as it is now (the kernel's code-directory hash of its running code equals the
      file's), and `rlxapp`, `MacOS`, `Contents` and `rlx.app` are each owned by root or
      the user, with no group or other write and no ACL entry that allows anything. The
      signing identifier and the Info.plist prove nothing here and aren't read. The
      linker's signature has no hardened runtime, so nothing keeps `DYLD_INSERT_LIBRARIES`
      or a debugger out of the real `rlxapp`: the three refused entitlements are checked,
      but they only refuse a build that asks for them, and are no injection protection.
      `unsigned_user`'s guarantee (below) already counts such code as a pass. Windows:
      the held image is a table executable, and it and each folder up to the install's
      top let only the user, SYSTEM and Administrators write (per user), or only SYSTEM,
      Administrators and TrustedInstaller (per machine). Linux: where the package is
      installed, the process runs `/usr/bin/rlxapp`, which, with every folder up to `/`,
      is root's, with no group or other write and no ACL write; with no package, an
      AppImage passes on its uid and its binary's name. Run rlx's app from where it
      installs: a copy in Downloads, a DMG or App Translocation is refused.
    - **Each pairing and each app connection says what it rests on**, `trust`:
      `unsigned_protected` for an install only root or the administrators can write
      (the MSI, the .deb and .rpm), so a process of the user can't replace the binary;
      `unsigned_user` for one the user can write (the NSIS install, `/Applications/rlx.app`,
      the AppImage), whose guarantee is **the user id, the credential and the
      executable's pin, at the app's path** (below), labelled "unsigned (weaker)";
      `signed`; and `dev`, in gate dev mode only. A protected install that fails its
      check is refused, never taken as a user install. `gate.paired`, the audit,
      `gate.pair`'s reply and `gate devices` carry the pairing's; `status`'s
      `gate_holder_trust` the weakest of the app connections holding the gate now,
      checked afresh at each hello. Signing is the real fix.
    - **The `unsigned_user` pin** (#57 part 3). A pairing at a user-writable install pins
      the hash of the code the app runs, read through the peer's pin: macOS's kernel
      cdhash, the SHA-256 of the image file on Windows, of `/proc/<pid>/exe` on Linux. It
      is kept whole in gate.json alone; replies, events, the audit and the log carry
      `pin {kind, short}`, 12 hex digits. Every later hello must run that code, else
      `not_gate` with `detail.reason: "app_changed"`, and the app pairs again: a first
      pairing and every re-pairing wait for a confirm from outside the app, on another
      paired device or with `rlxd gate approve <id>` at a terminal, typing the code the
      app shows (8 characters, single use, three tries, never logged). `gate.pair` then
      replies `status: "pending"`, and `gate.pair_wait` on the same connection collects
      the credential; `rlxd call gate.pair` does both, saying the code on stderr. No
      device confirms the pinned code itself: its own device, the asking process, or a
      device pinned to the same code (every local unsigned app on one host is) gets
      `self_confirm`, so on one host the host's code confirms a pin request, or a device
      not pinned to that code. A same-user process that makes the request itself can
      send rlxd its own code over the socket, with no terminal (the terminal check is
      the `rlxd gate approve` verb's): the paired-device confirm is the stronger path,
      and signing the real fix. The pin stops a replaced binary, not code injected into
      the genuine one, which keeps its hash: `DYLD_INSERT_LIBRARIES` (the macOS app has
      no hardened runtime), `LD_PRELOAD`, a DLL planted in `%LOCALAPPDATA%\rlx`, or a
      same-user FUSE serving the AppImage. Nor does it follow a held connection: the pin is
      checked at hello, so a hold outlives its process's exec into other code (which
      still never confirms its own request). The code prompt's echo comes back on a
      Ctrl-C too. A device paired before pins pairs again once;
      a build with a signer set refuses unsigned peers outright
      (`signature_required`), with no pin.
    - **Linux kernels.** 6.5 and later pin the peer with `SO_PEERPIDFD`; 5.3 to 6.4 with
      `pidfd_open` at accept, a weaker pin, logged at start. **Below 5.3 local pairing is
      refused**: "local pairing needs Linux 5.3 or later; connect over SSH instead". The
      app can't pair there yet: pairing it over SSH is a later item. The
      command line and the TUI, also over SSH, need no pin and work there; a run's hooks
      are bound by their pid and its start time, a weaker pin.

    **On every OS this is best-effort against code running as the same user, and the
    credential is the real boundary.** On macOS,
    `LOCAL_PEERTOKEN` names the last process to act on the client's socket, so same-user
    code can borrow a signed binary's write and pass as it; rlxd refuses a peer holding
    the connection on its fd 0 to 2, but not every borrowing. On Linux and Windows such
    code can hand the connection on and exec or inject into the app. **The exposure
    window is the first pairing,** trust on first use, before any credential exists.
    `crates/rlxd/src/peer.rs` says why, and holds the expected identity's constants.
  - **SSH.** Over SSH, a connection's peer is sshd, not the app, so a device paired
    inside an authenticated SSH session will be admitted by its credential alone: the
    SSH pairing plus the per-device credential is the boundary. SSH pairing is a later
    item (hub q1). Until it lands, rlxd mints no ssh-route credential, and refuses and
    logs any ssh-route device it finds in gate.json. A connection that only reaches the
    socket never pairs that route.
  - **Gate dev mode** (`--gate-dev-mode`, or `gate.dev_mode = true` in
    `<home>/rlxd/config.toml`) is for unsigned dev and CI builds of the app, and never
    the default. It exists only in an rlxd built with the cargo feature
    `gate-dev-mode`, which only rlxd's dev-dependency on itself turns on, as
    `debug-methods`: a release build has no `--gate-dev-mode` flag (a usage error),
    ignores `gate.dev_mode` in its config, with a warning, and says its version alone,
    while a feature build's `rlxd --version` ends in `(dev: gate-dev-mode)` and its
    `status` lists `dev_features: ["gate-dev-mode"]`. Otherwise any process of the
    user's could restart rlxd in dev mode and pair. In dev mode it skips only the peer
    identity check; the credential and every pairing rule still hold. rlxd logs it at
    start and on each gate hello, and `status` says `gate: "dev mode (unsigned app
    accepted)"` instead of `"signed app only"` or `"unsigned app at its install path"`.
    No config key, variable or flag changes the identity a release build expects.
- **Logs** are `<home>/rlxd/logs/rlxd.log`, rotated at 5 MiB, three kept.
- **Detached** (`--detach`, and the rlxd `rlxd here --start` starts), rlxd holds nothing
  of the process that started it: its stdin, stdout and stderr are null (it logs to its
  file), and on macOS and Linux it first closes every other descriptor it inherited. So
  a caller that reads its starter's output to the end, such as `rlxd here --start | jq`,
  is never left waiting for rlxd to stop.
- **Its own responsible process** (macOS, task #87). macOS holds one process responsible
  for each process: TCC asks for, and keeps, access in its name, and RunningBoard counts
  the process against it. A child inherits its parent's across `fork`, `exec` and
  `setsid`, so the app that ran `rlxd serve --detach` (rlx.app, a terminal, an IDE) stayed
  responsible for rlxd, and for every Claude Code and PTY rlxd runs. So a detached rlxd,
  first thing, starts itself again in place with its responsibility disclaimed, as a
  terminal app starts each shell: `posix_spawn` with `POSIX_SPAWN_SETEXEC` and
  libquarantine's private `responsibility_spawnattrs_setdisclaim`, found with `dlsym`. Its
  pid, session, environment, descriptors and standard streams stay, and
  `RLXD_RESPONSIBLE_WAS` marks the second start, so it happens once. One line of its log
  says what it is, such as `responsibility: rlxd is its own responsible process, no longer
  pid 88101 (iTerm2)`. A macOS without either function gets a warning instead,
  `responsibility: this macOS has no responsibility_spawnattrs_setdisclaim, so rlxd runs as
  before, …`, and rlxd runs as before: nothing here makes a start fail. An rlxd that
  launchd starts is its own already, and does nothing. What it changes:
  - **TCC** asks and grants in rlxd's name, not the app's. An agent in an rlxd PTY that
    opens a protected folder (Documents, Desktop, Downloads, a removable volume) is asked
    about as rlxd, and a grant the app holds, such as a terminal's Full Disk Access, no
    longer covers it. TCC keeps a grant against the program's signature, which changes
    with each ad-hoc-signed build and not with a Developer ID one's (board task 66).
  - **The Keychain** is not expected to change: an item's access list names the program
    that reads it, and Claude Code's sign-in and rlx's secrets are read by
    `/usr/bin/security`, whoever is responsible. The suite's stand-in store
    (`RLXD_TEST_SECRET_STORE`, `tests/secrets.rs`) passes under the disclaimed rlxd. The
    real Keychain is checked by hand, on the owner's Mac (task #87's `[real]` probe).
- **Exit codes:** 0 when the envelope printed is `ok`, 1 when it is not, 2 on a usage
  error, 3 when rlxd is not running for the home. `rlxd here` also exits 3, and 4, with
  an `ok` envelope: see below. `rlxd events` exits 4 when its `--timeout` runs out.

The `status` reply's shape is `schemas/v1/status-reply.json`. `RLXD_CLAUDE_BIN` names the
program rlxd runs as Claude Code; tests point it at `tests/fixtures/fake-claude/`. It is
read from rlxd's own environment only, and wins over the app's `PATH` (see [The app's
environment](#the-apps-environment-for-claude-code)).

`status.claude` (7.4) comes from a probe in the background, so `status` never waits on
Claude Code for long:

- **The probe** runs the `claude` rlxd resolved, with the app's environment: `claude
  --version` and `claude auth status --json`, at once, each given 5 s. `signed_in` is its
  `loggedIn`. `account` is its `email`, and `plan` its `subscriptionType`. `auth_method` is
  its `authMethod` (`claude.ai`, `api_key`, `oauth_token`), or for `third_party` the
  provider it names (`bedrock`, `vertex`, `foundry`, …).
- **When.** At rlxd's start, when the app's values or the `claude` they resolve to
  change (`env.set`, an app `hello`'s `env`), and when `status` finds the last answer
  older than 30 s. A probe for an older environment never overwrites a newer one's answer.
  An `env.set` or app `hello` with the values rlxd has, as on each reconnect, changes
  nothing: `status` keeps the answer and its `as_of`.
- **What `status` gets.** The last answer, with `as_of`, when its probe ended. A probe
  in flight is waited for at most 500 ms. Before the first one ends, and after a change
  until the new one ends, there is no `as_of`, and `signed_in` is false: no `as_of` means
  still checking, not signed out. A probe that ends however it ends, a panic included, no
  longer runs, so a later `status` probes again.
- **A probe that fails** (Claude Code won't start, doesn't answer within its time, is
  ended by a signal, prints no JSON) reads as signed out, with `error` saying why.
  `claude --version` exiting other than 0, or printing no version, is an `error` too;
  `auth status` exits 1 when signed out, so only its JSON is read. `error` never holds
  what Claude Code printed.
- **Not installed** gives `installed: false`, with only `path_source` beside it.
- Only §7.4's fields of Claude Code's answer reach `status`: never its org, folders or
  sign-in expiry. The probe's output is never logged.

The rest of `status`: `runs` counts the runner's live and queued runs, `jobs` is the
scheduler's ([The scheduler](#the-scheduler)), and `capabilities` lists what this rlxd can do by 5.3's names
(`connectors.call`, `connectors.no_turn`, `connectors.gate_before_turn`), none of which
exist yet. `crates/rlxd/tests/status.rs` runs 7.4's Accept lines and these, on three
OSes, and `rlxd-proto`'s schema tests check `status` declares every field of 7.4's JSON.

## The event bus

One numbered stream of events per home (1.7, 7.3), the `crate::bus` module:

- **`seq`** numbers every event from 1, across topics and across restarts. rlxd keeps a
  mark at or above every seq it has given out in `<home>/rlxd/seq`. It is written 1,000
  seqs ahead, off the bus lock, before half of them are used, made durable (fsync, then
  rename, then the folder fsynced, or write-through on Windows), and written exactly on
  a clean stop. rlxd gives out no seq the mark on disk doesn't cover: when the mark can't
  be written, it retries every second, and once the mark is used up, a publish is
  refused rather than risk a repeat.
- **Gaps.** A client resuming from a seq the buffer no longer holds, a previous rlxd's
  included, first gets `daemon.gap {from, to}`, whose own seq is `to`. A client that reads
  so slowly that the buffer drops events it hasn't read gets one mid-stream. Gaps come
  whatever the topics.
- **Runs.** Run events also carry `run_seq`, per run. The bus indexes them by run, and
  a run's replay from the buffer says the home seq to follow on from. The runner writes
  each run event to the run's log on disk before the bus publishes it: the seq is held
  meanwhile, and later publishers wait for it, never subscribers.
- **The buffer** holds the last 10,000 events, at most 64 MiB of them, none older than
  24 hours. One event may be at most 16 MiB, the longest line a client reads.
- **`events.subscribe {topics?, since?, follow?}`** replays what the buffer holds after
  `since`, then, while `follow` (the default), live events. Without `follow` it ends at
  the last event published when it was asked. Its reply `{seq}` comes last and ends the
  stream. A connection carries one stream, so event frames carry no `id`. An unknown topic
  gets `unknown_topic`, and a `since` past the last event gets `since_ahead` with
  `detail.head`.
- **Sign-in events reach `app`, `cli` and `tui` alone** (hub #4416): a connector
  sign-in's `connector.login.*` events. The sign-in URL, with its OAuth state, is a live
  credential, and only those roles may call `connectors.login`. `connector.added`,
  `removed` and `changed` reach everyone.
- **So does every PTY's output** (hub #4574): every PTY's `pty.output` and `pty.exited`,
  the sign-in's and any other, reach `app`, `cli` and `tui` alone, as `remote` reads no
  PTY in 0.11.0 (see the PTY host's roles below). A `remote` stream passes over these
  events, and the sign-in's, as over another topic's: on the `pty` topic or every topic,
  live and replayed alike.
- **Each held event has an audience**, the roles that may read it (everyone, unless
  published otherwise), and a stream reads as its connection's role: only the events
  whose audience holds it. A role rlxd does not know reads only what is for everyone.
- **A slow client holds up no one.** A subscriber is a place in the buffer, not a
  queue. It is written at its own pace, at most 256 events or 1 MiB at a time, straight
  from the buffer, and when the buffer drops events it hasn't read, it gets a
  `daemon.gap` for them and goes on.
- **`rlxd events`** prints the stream as JSON lines, events only (`jq -s .` makes an
  `event-list.json`). It exits 0 at `--until` or `--limit`, or when the stream ends, and
  4 at `--timeout`. `--until` implies `--follow`. A refusal goes to stderr as its
  envelope. `--as-app` presents the test gate credential that `rlxd call --as-app` kept
  when it paired, and never pairs itself.
- **The test client** (`--as-app` and `--gate-credential-file`, of `rlxd call` and `rlxd
  events`, and the credential it keeps in `<home>/test-gate-credential`) exists only in
  a `gate-dev-mode` build, the tests' and dev builds' (handoff 0.11.0 rev 7, #2284). A
  release build has neither flag (a usage error, exit 2, and neither is in `--help`) nor
  the file's name: `tests/release_build.rs` checks both, with `strings`.
- **The `daemon` topic:** `daemon.started {version, pid}`, `daemon.stopping {reason}`
  and `daemon.gap {from, to}`, or `{from, to, topics}` when only those topics' events are
  missing from the span (the `pty.output` partition's, and the fleet watcher's).
- **`fleet` and `board`** come from the fleet watcher alone (above), for `app`, `cli` and
  `tui`: `fleet.agent_spawned {agent_id, project, role, pty_id}` (`pty_id` null for an agent
  on tmux), `fleet.agent_state {agent_id, state}`, `fleet.agent_ended {agent_id, status}`,
  `board.task_changed {project, task_id, status}` and `board.note_added {project, seq}`
  (`fleet-event.json`, `board-event.json`). An event is a hint to read again, never the
  state: a `fleet` follower reads `rlx --json fleet ls --all --project=<id>` (or follows
  `--every-project --follow`), a `board` follower `rlx --json board --project=<id>`. Each time
  the watcher starts to speak for a topic, the first time included, rlxd publishes
  `daemon.gap {from, to, topics: [<topic>]}` from where it last spoke for it, filed under
  that topic alone (never `daemon`, never another, never for `remote`): what changed
  meanwhile was never told, and a follower reads again.
- **`debug.emit {count}`** publishes `count` events, for tests. It exists only with the
  cargo feature `debug-methods`, which only rlxd's dev-dependency on itself turns on:
  `cargo test` has it, `cargo build --release` never does, and
  `crates/rlxd/tests/release_build.rs` builds a release rlxd to check.
- **Test seams.** Every `RLXD_TEST_*` variable is a test build's: rlxd reads each one
  behind `debug-methods` or `gate-test-requirement`, or in its unit tests only.
  `tests/release_build.rs` collects every such name under `crates/` as it runs, and
  checks that a release rlxd and rlxd-hook hold none of them, nor the `RLXD_TEST_` or
  `FAKE_CLAUDE_` prefix.
- **Packaging a release** builds `cargo build --release` (`-p rlxd` or `--workspace`),
  and nothing else. `--all-targets`, `--tests`, or a binary left behind by
  `cargo test --release` would carry `debug-methods` and `gate-dev-mode`, because cargo
  then builds the dev-dependency. `rlxd --version` says which: a release build's is
  `rlxd <version>` alone.

## Settings

App settings kept in the rlx home and served to every device (the owner's multi-device
brief, §4), the `crate::settings` module. They are not for secrets: every client with the
token reads every one.

- **The methods:** `settings.get {key}`, `settings.set {key, value, expected_version?}`,
  `settings.list {prefix?}` and `settings.delete {key, expected_version?}`, each through
  `rlxd call`. A stale `expected_version` gets `conflict`, with `detail.version`.
  Versions come from one count for the whole home, so a key's only rises, even across
  a delete and a re-create.
- **The keys:** `theme`, `layout`, `agent_sign_off`, `send_safety_mode`, the routing
  preferences `routing.connectors` and `routing.spaces` (task #62, under **Its account**
  below), `policy.claude_memory` (`{spaces: {<space>: "on"}}`, the spaces whose runs keep
  Claude Code's own memory, #68), and any other dotted key, `<namespace>.<name>`, for
  later needs. `routing.` is
  rlxd's: any other key under it is `unknown_setting`. Their shapes are in
  `schemas/v1/README.md`.
- **Protected keys:** `send_safety_mode` and every key under `policy.`. Only an app-role
  connection may set or delete them; any other gets `not_gate`. Every other key, agents
  and preferences included, any client may change, so a CLI or TUI user with no app can
  too. A `remote` client may read the routing preferences, but its `settings.set` or
  `settings.delete` of one gets `role_not_allowed`: a preference moves every later run,
  where a remote run's own pin moves only that run.
- **The log.** Every change is logged with who made it. A `send_safety_mode` change that
  lowers send safety for any connector is logged as a warning. It needs no confirm in
  rlxd yet; that is with the hub.
- **Events:** each change, once on disk, is `settings.changed` or `settings.deleted
  {key, version, by_role, by_client, by_device?}` on the `settings` topic, naming who
  made it; a `routing.*` key's event always has `by_role` and `by_client`.
  - `by_role` is what rlxd vouches for: the role it served the connection as and judged
    the change by. For `app` the gate proves it, and `by_device` names the paired device.
    `cli`, `tui` and `remote` are a token holder's choice at `hello`: rlxd vouches for
    the role held, not for the program.
  - `by_client` is the name the client gave in its `hello`: self-declared and not
    authenticated. Show it as a label, never as proof.
  - Who made a change comes from its connection alone; a `by_*` field in the params is
    ignored.
- **Limits:**
  - a value is at most 64 KiB of JSON and 32 arrays or objects deep;
  - a home holds at most 512 settings and 8 MiB of keys and values, so
    `settings.list` always fits the 16 MiB line a client reads.
- **The file** is `<home>/rlxd/settings.json`: 0600, even over a stale temporary file
  left by a crash, compact JSON, written whole and durably. A change rewrites it as
  blocking work, so no other connection waits on the disk.
  - It is read key by key. A key rlxd can't hold, such as a value nested too deep or
    over 64 KiB, is set aside alone, to a new `settings.json.unreadable-<time>`, and the
    rest are kept. If that file can't be written, the key stays as it was, unserved. A
    routing key set aside refuses the runs it could decide until it is set or deleted
    again (under **Its account**).
  - A key a newer rlxd wrote is kept as it is, and not served. One under `routing.` is
    logged as a warning at start, by its name alone, and blocks no run.
  - A file rlxd can't read, or one that isn't a settings document at all, is moved to
    such a file whole and logged as an error, and rlxd starts with no settings. If it
    can't be moved either, rlxd refuses every change until a restart, so it never
    writes over a file it could not read.
- **An app-role connection** is one that holds the gate (5.1): a device `gate.pair`
  paired, whose credential its `hello` carries. One whose device is unpaired, or whose
  credential is replaced, can no longer change a protected key.
  `crates/rlxd/tests/settings.rs` pairs a device for real, in gate dev mode.

## The app's environment for Claude Code

A GUI app's `PATH` lacks the user's shell `PATH`, so rlx.app reads `PATH`,
`CLAUDE_CONFIG_DIR` and `CLAUDE_SECURESTORAGE_CONFIG_DIR` once from a login shell and
hands them to rlxd (handoff 0.11.0, 4.3). They decide which `claude` every gated run
starts and where it reads its settings, so only the gate holder sets them.

```sh
# In a gate-dev-mode build, as the test client (rlx.app makes the same calls itself):
rlxd call --as-app env.set '{"CLAUDE_CONFIG_DIR":"/Users/u/.claude-work"}'
rlxd call --as-app --env '{"PATH":"/opt/homebrew/bin:/usr/bin:/bin"}' status
rlxd call env.get
```

- **`env.set {<key>: <value>, …}`**, and `env` in a `hello`, are taken only from an
  app-role connection that holds the gate (5.1). Anything else gets `not_gate`, and
  nothing changes: an `env.set` from a `cli` or `tui` client, a `hello` with `env` that
  doesn't take the app role, or an app `hello` the gate refuses, whatever keys its `env`
  holds. A `remote` client's `env.set` gets `role_not_allowed`. **`env.get`** is open to
  every client but `remote` (`role_not_allowed`, #52). Each replies with every value now,
  and the names of the secrets the app set: `schemas/v1/env.json`.
- **Keys.** The three, and Claude Code's selectors (hub #4527), none a secret:
  `CLAUDE_CODE_USE_BEDROCK`, `CLAUDE_CODE_USE_VERTEX`, `ANTHROPIC_BASE_URL`,
  `ANTHROPIC_MODEL`, `ANTHROPIC_DEFAULT_MODEL`, `ANTHROPIC_DEFAULT_OPUS_MODEL`,
  `ANTHROPIC_DEFAULT_SONNET_MODEL`, `ANTHROPIC_DEFAULT_HAIKU_MODEL`,
  `ANTHROPIC_DEFAULT_FABLE_MODEL`, `ANTHROPIC_SMALL_FAST_MODEL`,
  `ANTHROPIC_SMALL_FAST_MODEL_AWS_REGION`, `ANTHROPIC_CUSTOM_MODEL_OPTION`,
  `CLAUDE_CODE_SUBAGENT_MODEL`, `CLAUDE_CODE_AUTO_MODE_MODEL`, `AWS_REGION`, `AWS_PROFILE`,
  `CLOUD_ML_REGION`, `ANTHROPIC_VERTEX_PROJECT_ID` and `GOOGLE_APPLICATION_CREDENTIALS`
  (a path), each Claude Code's own name from its documentation. These come only from
  here: no child inherits them from rlxd. Any other key gets `bad_env_key`, and so does
  the whole request, valid keys included: nothing changes, and an app `hello` refused so
  takes no hold of the gate. A key the request doesn't name keeps its value, and an empty
  value removes its key.
- **Claude Code's secrets**, every one in one table (`rlxd-proto`'s `env::keys::SECRETS`,
  hub #4647), which `env.set` and the redaction of a printed `hello` both read; a name
  matches whatever its case. Its provider keys (`ANTHROPIC_API_KEY`,
  `ANTHROPIC_AUTH_TOKEN`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`,
  `AWS_SESSION_TOKEN`, `AWS_BEARER_TOKEN_BEDROCK`, `ANTHROPIC_FOUNDRY_API_KEY`,
  `ANTHROPIC_FOUNDRY_AUTH_TOKEN`, `ANTHROPIC_AWS_API_KEY`) are kept in the system's
  credential store, through the brain ([Claude Code's secrets](#claude-codes-secrets)):
  never in `env.json`, a log or an event. A value is printable ASCII (`invalid_params`
  otherwise); `null` or an empty string removes it. A claude.ai subscription login's
  tokens (`CLAUDE_CODE_OAUTH_TOKEN`, `CLAUDE_CODE_OAUTH_REFRESH_TOKEN`) get
  `subscription_login`, always, and so does the whole request: set for every run, one
  would override each run's own account, so `rlx accounts add` signs an account in
  instead. A refusal names the key, never the value.
- **Values** are strings of at most 64 KiB with no NUL (`invalid_params` otherwise),
  kept as sent: a relative `CLAUDE_CONFIG_DIR` stays relative.
- **`<home>/rlxd/env.json`** (0600) keeps them, written whole and durably (a 0600
  sibling, fsynced, renamed over it), so an rlxd started at login has them too. One that
  can't be read (not JSON, a key this rlxd doesn't know, a value too long) is moved
  aside whole to `env.json.unreadable-<time>`, logged as an error, and rlxd starts with
  no app environment, as the settings do. If it can't be moved either, every change is
  refused until it is fixed and rlxd restarted. A change that can't be written (that, or
  a full disk) refuses its request with why (`internal`), an app `hello` carrying `env`
  included: the app then holds no gate until the file is fixed, or it says hello
  without `env`.
- **`claude`** is resolved when the values are taken in (`env.set`, an app `hello`'s
  `env`) and when rlxd starts, never when a run starts: the first `claude` on the app's
  `PATH`, in order, else on rlxd's own `PATH` when the app set none. Empty and relative
  entries are skipped. The path is kept as found, an absolute path with links
  unresolved. `RLXD_CLAUDE_BIN`, from rlxd's own environment only, wins over both.
  `status.claude` reports it: `installed`; `path`, the program a run starts; and
  `path_source`, where rlxd looked: `app` (the app's `PATH`), `rlxd` (its own, as the
  app set none) or `rlxd_claude_bin`.
  - **Windows** tries `claude` with each of `PATHEXT`'s extensions, so `claude.exe`. A
    batch file found first on a `PATH`, such as npm's `claude.cmd` shim, isn't run: Rust
    starts one through `cmd`, whose rules no escaping makes safe for a prompt. `status`
    then says Claude Code isn't installed. `RLXD_CLAUDE_BIN`, the tests' override, is
    taken as it names, as the `auth-status.cmd` fixture needs.
- **Runs** start that `claude`, by its absolute path, with the values raw on top of
  the allowlist of rlxd's own environment ([What a child gets](#what-a-child-gets)). A run takes the values and the `claude` current when its
  attempt's process starts: one still queued picks up a change made before it starts,
  and one running keeps what it started with. `run.start` and `run.resume` refuse
  `claude_not_found` when no `claude` was found where rlxd looked, and
  `claude_not_runnable` when the one found is a batch file. The message says where it
  looked. Every other Claude Code rlxd starts does the same: a connector's login, a
  `connectors.call`, and the connectors' reads and one-turn probe, each on its account's
  environment ([Connectors](#connectors)).
- **The brain** (`rlx brain --stdio`) runs with the values raw on top of the allowlist
  of rlxd's own environment too, as they are when it starts. A change that alters them starts it again
  with the new values once it is idle: the request it runs ends first, and the next one,
  queued or not, runs on the new brain. It is stopped as rlxd's stop stops it and started
  at once, with no backoff and no `error`; `status.brain.restarts` counts it. A change to
  the values it already has doesn't restart it.
- **A slow first answer doesn't cost the brain its life** (#99). A brain that overruns its
  caller's wait is taken for hung, killed and started again, but for its first request of each
  method: what a process does once can take longer than the caller waits on a loaded machine,
  and the brain started in its place would be as cold. The caller is told at its own deadline
  all the same (a run's start goes on with no usage after 2 s), and the brain has 10 s from
  when the request was written. Requests behind it may wait that long, and one whose accept
  window ends meanwhile is not delivered, as behind any request: a hook then runs `rlx hook`.
  Past 10 s it is hung, and is killed. Before its hello, for which rlxd waits 30 s, the brain
  imports what its hooks need and, where the home has a current store, reads `usage` once, so
  its first is as fast as its next. It makes no store and upgrades none by starting.
- **Keychain.** rlx keeps `/usr/bin/security` as the only Keychain reader, and rlxd
  links no Keychain crate. `deny.toml` bans `security-framework` and `keyring` for
  `rlxd.yml`'s `cargo deny`. `tests/env.rs` runs 4.3's line as written (`cargo tree
  --manifest-path rlxd/Cargo.toml --target all -e normal > tree.txt && …`) through `sh`
  on macOS and Linux, and its `cargo tree` and `grep` on every OS.

`crates/rlxd/tests/env.rs` runs 4.3's Accept lines that start no run, and
`crates/rlxd/tests/env_runs.rs` those that do, with fake-claude's `print-env`, on three
OSes.

### Claude Code's secrets

The app sets a provider's key through `env.set`, as any of its values (#52, hub #4532).
rlxd keeps none: it hands each value straight to the brain (`secret.set`, brain protocol
2), which keeps it in the system's credential store with rlx's `core.secret_store`: the
macOS login Keychain through `/usr/bin/security`, its command on stdin, never a command
line (handoff 4.3's one Keychain reader; rlxd itself links no Keychain crate); the Secret
Service through `secret-tool` on Linux; Credential Manager on Windows. There is no
plaintext fallback, ever (hub #4593): with no store, or a locked one, the `env.set` gets
`secret_unavailable`, and nothing changes.

- **What rlxd keeps** is the names set, in `<home>/rlxd/secrets-set.json` (0600). `env.get`
  answers from it, with no trip to the brain: `"secrets": {"ANTHROPIC_API_KEY": "set"}`.
  It fails closed (#4969): a secret kept is recorded first, so a record that cannot be
  written fails the `env.set` (`internal`) and nothing is kept; a secret removed leaves the
  record only once the store has let it go. A record that cannot be read (not JSON, a
  folder) never reads as "none set": rlxd asks the brain which of the table's names it
  holds, and writes the record again; with no brain to say, `env.get` and every Claude Code
  start fail `secret_unavailable`.
- **A long value**, such as a 4 KB `AWS_SESSION_TOKEN`, is kept as several items
  (`NAME`, `NAME.1`, …), each as long as the store allows without a command line: on
  macOS one `security -i` line of at most 4,032 characters as hex (securitytool reads at
  most 4095; `-w` with no value prompts through `getpass`, which reads the terminal and keeps
  128 characters, so it cannot take one), on Windows a 2,560-byte credential blob. The
  Secret Service takes it whole. The first piece, written last, says how many pieces
  there are, the value's length and a digest of it: a piece gone, or not the pieces it
  was kept as, fails the read (`secret_unavailable`), never a truncated secret. A delete,
  and a put's cleanup, clear every piece a value can have, gaps or not, and a put that
  fails leaves none.
- **At each Claude Code's start**, a run's attempt, a `connectors.call`, an identity read,
  discovery, the one-turn probe, a connector's login and `status`'s probe, rlxd asks the
  brain for those names (`secret.get`, one request) and puts the values in that child's
  environment alone. A brain that is down, a store that is locked, or a secret no longer
  there: the start never happens, and Claude Code never runs without its secret. A run
  ends `failed {reason: "secret_unavailable"}`, a `connectors.call`, a connectors' read
  or a login `secret_unavailable`, and `status.claude.error` says why. With no secret set,
  no brain is asked. An ordinary PTY, and the brain itself, never get one.
- **In memory**, rlxd holds a value as a `Secret`, which prints nowhere and is zeroed when
  dropped. What it cannot zero: the client's frame as rlxd read it, its parsed params (and
  `hello`'s `env` map), `EnvRequest`'s copy, the JSON line that carries a value to or from
  the brain and serde's buffers, the copies the OS and `std::process` make of a child's
  environment, and the child's own memory. The brain is Python, which cannot zero a `str`.
- **Never printed.** A parse error is logged and replied with every quoted or backticked
  value blanked (`invalid type: string "…"`, `` unknown variant `…` ``), and a brain frame
  is named by its kind and request alone. After the brain's hello, a line that is no frame
  is said by its length alone (a reply cut short could hold a value).
- **`env.set` replies what took effect**: when which secrets are set cannot be known (the
  record unreadable, the brain down), it is refused whole, `secret_unavailable`, before
  anything changes.
- **Roles.** Only the app, holding the gate, sets one; `remote` may neither set
  (`role_not_allowed`) nor read which are set (`env.get` refused).
- **The macOS layer** is thin on purpose: at the 0.10.2 sync it moves onto
  `core.claude_accounts`' Keychain helpers (rc/0.10.2's `_run_security`,
  `add_keychain_item`, `keychain_item_data`, `delete_keychain_item`), sharing one
  `security` stdin runner with them rather than keeping a second.

`crates/rlxd/tests/secrets.rs` and `connectors_call.rs` check it through the real socket,
with fake-claude's `brain --stdio` as the brain; `tests/test_secret_store.py` checks the
store's four calls on each platform's store, faked.

### What a child gets

Nothing of rlxd's own environment as it was inherited (hub #2651, ruled #4436): rlxd
started from inside a Claude Code session holds that session's secrets, such as
`CLAUDE_CODE_MESSAGING_TOKEN`, and they must reach no run. Every child starts from an
empty environment (`env_clear`), then gets (`src/child_env.rs`, the one builder):

1. **The allowlist** of rlxd's own variables, each an exact name: `PATH`, `HOME`, `USER`,
   `LOGNAME`, `SHELL`, `TZ`, `LANG`, `TMPDIR`, `TERM`, `COLORTERM`; `HTTP_PROXY`,
   `HTTPS_PROXY`, `NO_PROXY` and `ALL_PROXY`, in upper and lower case; `SSL_CERT_FILE`,
   `SSL_CERT_DIR`, `NODE_EXTRA_CA_CERTS` and `REQUESTS_CA_BUNDLE`; a user's telemetry
   opt-outs, `DO_NOT_TRACK` and `AISQUARE_NO_TELEMETRY` (#84); on Windows also
   `SystemRoot`, `windir`, `ComSpec`, `PATHEXT`, `TEMP`, `TMP`, `USERPROFILE`, `APPDATA`,
   `LOCALAPPDATA` and `ProgramData`, and (hub #4688) `PSModulePath`, `SystemDrive`,
   `USERNAME`, `USERDOMAIN`, `COMPUTERNAME`, `HOMEDRIVE`, `HOMEPATH`,
   `NUMBER_OF_PROCESSORS`, `PROCESSOR_ARCHITECTURE` and `OS` (not `ALLUSERSPROFILE`,
   `PUBLIC` or `CommonProgramFiles*`: no tool a child starts is known to read them). And three prefix families, the only ones: `LC_*`,
   `XDG_*` on Linux, `ProgramFiles*` on Windows. On Windows a name matches whatever its
   case and passes on in its own.
   `CI` is not on it, as rlx reads it for more than telemetry, but a non-empty `CI` in
   rlxd's environment gives every child `AISQUARE_NO_TELEMETRY=1`, unless rlxd has its
   own (#84); its log says so once, as it starts:
   `telemetry: CI is set, so every child gets AISQUARE_NO_TELEMETRY=1`.
2. **The home** rlxd serves, as `RLX_HOME` and `AISQUARE_HOME`, set by rlxd: the brain
   and `rlxd-hook` find this rlxd by them.
3. **What rlxd adds**: the app's values above; to each Claude Code it starts, Claude
   Code's secrets the app set, had from the brain ([Claude Code's secrets](#claude-codes-secrets));
   the account's homes (`CLAUDE_CONFIG_DIR`,
   `CLAUDE_CODE_TMPDIR`, and the secure-storage seam) for a connectors' read or a routed
   run; a run's `RLXD_RUN_ID` and `RLXD_HOOK_KEY`; a PTY's `TERM`, `COLORTERM` and the
   `env` its `pty.spawn` asked for.
4. **An agent's marks** (#97, `src/marks.rs`), last, to every Claude Code session rlxd
   starts: a run's, a `connectors.call`'s (an identity read's too), the connectors'
   one-turn probe's and a no-turn read's. Each gets a launch id of its own
   (`AISQUARE_LAUNCH_ID`: a run's is the same for each of its attempts, a probe's and a
   read's fresh for each start) and its working folder, resolved, as its tree
   (`AISQUARE_AGENT_TREE`: a run's space, a call's own empty folder,
   `rlxd/connectors-probe/`, `rlxd/connectors-read/<slot>/`; on Windows its spelling as
   given follows when that differs, an 8.3 short name), and no `AISQUARE_MANAGER_DIR`. rlx 0.10.3's board rule reads them, so a board command run
   below it, through an MCP server the run mounted for one, reads a file it is named only
   in that folder (`task add --detail-file`) and acts only as its own launch's session, of
   which it has none (no rlx hook runs under rlxd): every `--as` is refused. rlx's MCP
   server binds its tools by the same marks. A PTY gets neither: what a person opens
   through rlxd is a person's, and the allowlist keeps rlxd's own marks, when it was
   started from an agent's shell, from reaching any child.

So rlxd's own `CLAUDE_CONFIG_DIR` reaches no child either: a run the app gave no
`CLAUDE_CONFIG_DIR` takes Claude Code's default `~/.claude`, and rlxd's view of where a
run keeps its files (its session, the transcript `space.erase` removes) follows. The
children: a run's Claude Code and the guard it runs under, each connectors' read
(`connectors.call`, identity reads, discovery and the one-turn probe), `status`'s probe
(`claude --version`, `claude auth status`), the brain, and every PTY, a connector
sign-in's included. Not `rlxd serve --detach`'s start of rlxd itself, nor `rlxd here`, a
client's command; `rlxd-hook` is Claude Code's child, and gets what the run had.

rlxd's log names the variables it leaves out, once as it starts, sorted, never a value:
`child environment: N of rlxd's M variables are left out of every child's: A, B, …`. A
test build (the cargo feature `debug-methods`) also passes the fixtures' settings,
`FAKE_CLAUDE_*` and `RLXD_TEST_*`; a release build has no such seam
(`tests/release_build.rs` plants both in a release rlxd and checks a PTY gets neither).
`crates/rlxd/tests/child_env.rs` and the canary in the connectors', brain's and PTY
suites check it on three OSes.

## PTYs

rlxd holds processes on pseudo-terminals (handoff 1.4), as tmux held the fleet's panes:
ConPTY on Windows. The `crate::pty` module is the host, and `crate::vt` is the screen.

- **The methods:** `pty.spawn {argv, cols, rows, cwd?, env?, label?}`, `pty.write
  {pty_id, text | keys | paste}`, `pty.resize {pty_id, cols, rows, unless_owned?}`,
  `pty.claim_size {pty_id, cols, rows}`, `pty.screen {pty_id, scrollback?, limit?,
  keep_trailing_spaces?, include_modes?}`, `pty.subscribe {pty_id, read_only,
  keep_trailing_spaces?, include_modes?}`, `pty.kill` and `pty.list`, each through
  `rlxd call` but the stream. Their shapes are in `schemas/v1/README.md`.
- **The stream:** `pty.subscribe` sends the screen (`pty.snapshot`), then the PTY's
  `pty.output` and `pty.exited`. A client too slow to keep up gets a fresh snapshot
  instead of what it missed; the PTY never waits for it. `pty.output` has a partition of
  the bus to itself (20,000 events, 32 MiB), so it never pushes another topic's events
  out. A stream that ends with its PTY always says that the process ended before its reply,
  by the `pty.exited` or a screen with `exited: true`, however far behind the client is.
  What the client asks on the connection is read between the stream's batches, so a key into a
  program that prints faster than its client reads is not behind the rest of that.
- **A new size is told** (#89). A resize that changes the size sends every `pty.subscribe`
  stream of the PTY a fresh `pty.snapshot`, after the output printed before it. The first
  comes at once. While a person drags, at most one comes every 100 ms, and the last is the
  final size. Such a snapshot can be the first to say the process ended, as one after missed
  output can. A resize to the size the PTY has changes nothing and sends nothing. On the
  `pty` topic it is `pty.resized {pty_id, cols, rows}`.
- **The size has an owner** (#89), as a tmux window's has among rlx's TUIs.
  `pty.claim_size` resizes the PTY and owns its size until that connection ends, however it
  ends, or another claims it. `pty.resize` with `unless_owned: true`, for a view that only
  shows the PTY, gets `size_owned` while another connection owns it, `detail.client` naming
  it. A plain `pty.resize` always works and leaves the claim standing. `pty.list` and a screen
  name the owner in `size_owner`. Claim only for something a person did, never in answer to a size
  seen to change: that takes it straight back from whoever changed it. `rlxd attach` claims
  when it starts and when its terminal is resized.
- **The screen is tmux's.** `pty.screen`'s `text` is what `tmux capture-pane -e -p`
  prints for the same screen, byte for byte. `crate::vt` is tmux 3.8's own grid, screen
  writes and input parser, ported. Each ported file keeps tmux's ISC notice.
  `tests/vt_tmux.rs` checks it against tmux itself on 87 screens, and `tests/pty.rs`
  runs the handoff's own `cmp`.
- **Trailing spaces, on request** (task #92). `-e -p` drops each row's trailing spaces,
  coloured ones too, so a bar of coloured cells that reaches a row's end loses its last
  cell. With `keep_trailing_spaces: true`, `pty.screen`'s `text` is what `capture-pane
  -e -p -N` prints instead (`-S -n` still adds the `scrollback`): every cell tmux
  allocated a row, its spaces kept. As in tmux, a row is not padded out to the width:
  one never written to is still empty. `pty.subscribe` with the flag gets every
  `pty.snapshot` of that stream so, its first and any resync's; other streams of the
  PTY print as they asked. Without it, or `false`, the text is `-e -p`'s as before.
  `tests/vt_tmux.rs` checks both against tmux on every screen. An rlxd from before the
  field ignores it, whatever its value, and answers with the trimmed text: no error.
- **One screen of a long history** (#89). `limit: N` prints only the first N rows of what
  `pty.screen` would print, so a view scrolled 20,000 lines back asks for `scrollback: 20000,
  limit: 40` and not for 20,040 rows. An rlxd from before the field prints them all.
- **The modes and the main screen, on request** (task #95). A terminal that shows a
  screen a program has been drawing must also take on the modes it set, or mouse
  tracking, a scroll region or the keypad behave wrong until the program redraws. With
  `include_modes: true`, `pty.screen`'s reply, and every `pty.snapshot` of a stream that
  asked, also has:
  - `modes`: `scroll_region [top, bottom]` (from 0, both in it), `wrap`, `insert`,
    `origin`, `cursor_keys_app`, `keypad_app`, `mouse {standard, button, any, sgr,
    utf8}`, `bracketed_paste`, `focus_events` and `extended_keys` (0, 1 or 2). Each is
    what a tmux format says of the pane: `scroll_region_upper`/`_lower`, `wrap_flag`,
    `insert_flag`, `origin_flag`, `keypad_cursor_flag`, `keypad_flag`,
    `mouse_standard_flag` (1000), `mouse_button_flag` (1002), `mouse_all_flag` (1003:
    tmux's `mouse_any_flag` is whether any of the three is on), `mouse_sgr_flag`,
    `mouse_utf8_flag`, `bracket_paste_flag`, 1004 in `pane_private_modes` and
    `pane_key_mode`.
  - `main_screen`: while `alternate` is true, `{text, cursor}`, the main screen under
    the alternate one as `capture-pane -e -p -a` prints it (`-N` too with
    `keep_trailing_spaces`), and the cursor saved with it (`alternate_saved_x`/`_y`;
    null when `?47h` or `?1047h` saved none). Otherwise null.

  Without the flag, or `false`, the reply has neither key: a client built before them
  never sees them. Other streams of the PTY get them only if they asked. The frame's
  limit counts the main screen too: a screen and main screen too long together are
  `screen_too_long`. `crate::vt` reports what it already tracks, as tmux does;
  `tests/vt_tmux.rs` compares every field with tmux's format on every screen. An rlxd
  from before the field ignores it and sends neither key.
- **A program's output can't take rlxd down.** The model parses what a program writes,
  so it takes hostile bytes too; a seeded random test feeds it such bytes, with resizes
  in the middle of sequences, and checks it never panics and its memory stays bounded.
  Should it panic anyway, that PTY alone ends: rlxd catches the panic, ends the
  process's group, and the PTY's screen (blank from then on), list entry and
  `pty.exited` say `error: "screen_failed"`. rlxd, its other PTYs and every connection
  go on. Unlike tmux, a hyperlink whose id is over 1 KiB is dropped, as one whose URI is:
  tmux keeps up to 5,000 ids of any length.
- **A PTY outlives every client,** and one any connection spawned is in every
  connection's `pty.list`. A process that ends keeps its screen and exit status until
  `pty.kill`, as tmux's `remain-on-exit on` keeps a pane. `rlxd stop` ends them all.
- **`rlxd attach <pty_id> [--read-only]`** puts a PTY in this terminal, as `tmux -L asq
  attach` did: its screen, then its output; this terminal's keys sent by name and its
  pastes as pastes, so rlxd sends them as the program's modes need; the PTY sized to
  this terminal. Ctrl-] detaches. `--read-only` sends nothing and leaves the size alone.
- **`pty.kill`** ends the process's whole group: SIGHUP and SIGTERM, then SIGKILL after
  two seconds. It replies once the group is gone. A process that outlives all of it has its
  `pty.exited` all the same, before the PTY goes: signal 9, or status 1 on Windows.
- **On Windows** each PTY's processes are in a Job Object that rlxd makes, named with
  128 random bits, with `KILL_ON_JOB_CLOSE`; `pty.kill` ends the job, and the ConPTY's own
  process by itself, which is in no job yet while the PTY starts. The ConPTY's
  process is rlxd itself in a hidden mode, `rlxd __pty-shim`, which joins the job before
  it starts the program, so nothing the program starts escapes it, and exits with the
  program's exit code, all 32 bits. The shim lives through Ctrl-C and Ctrl-Break, which
  the console sends the program too, and turns Ctrl-C back on for the program first: a
  detached rlxd's process group ignores it, and every process would inherit that.
  `pty.list`'s `pid` there is the shim's.
- **Who may do what:** `cli` and `tui` every method; `app` the reads only:
  `pty.list`, `pty.screen` and `pty.subscribe` with `read_only: true`; `remote`
  `pty.list` alone. Any other call gets `role_not_allowed`.
- **`remote` reads and writes no PTY in 0.11.0**, an agent's or any other. Its
  `pty.screen` and `pty.subscribe` get `role_not_allowed` on every PTY (hub #4574), as
  does `pty.write` (hub #4436). No PTY's `pty.output` or `pty.exited` reaches its event
  streams, and it still gets `pty.list`. A screen holds whatever its program prints,
  secrets included. The fleet agents' panes come to `remote` with 1.8, through a
  dedicated, gated verb, and so will messaging an agent from the phone, never raw PTY
  reads or writes.
- **A connector sign-in's PTY** (`connectors.login`'s, whose screen holds the sign-in
  URL) is `app`, `cli` and `tui`'s alone (hub #4416): `pty.list` leaves it out for
  `remote` too.
- **Limits:** 64 PTYs a home, the exited ones included; 50,000 lines of history each;
  128 KiB a write, so the longest one fits a frame however it is escaped. A longer write
  gets `write_too_large`, and a frame over 1 MiB `frame_too_large`; the connection stays
  open for both. A paste over 128 KiB would need a paste in parts: §1.8's to decide.
- **The terminal** is `TERM=xterm-256color`, `COLORTERM=truecolor`, unless `env` says
  otherwise.
- **The environment** is a child's ([What a child gets](#what-a-child-gets)): the
  allowlist of rlxd's own and the home, then the terminal, then the `env` asked for. The
  allowlist leaves out everything the fleet's tmux server would take out of a window's
  (#2574 major 3: a session's, board's, agent's or tmux server's identity), and far more.
- **A process that ends** stays a zombie until `pty.kill` or `rlxd stop` reaps it, after
  signalling its group, so the group's id is never another's by then.

## The runner and spaces

rlxd runs Claude Code headless, with no tmux and no PTY (handoff 0.11.0, 2.1, 2.5 and
7.5), the `crate::runner` and `crate::spaces` modules.

- **`run.start`** (`schemas/v1/run-start.json`) takes the app's `run_id`, a lower-case
  UUID that is also Claude Code's `--session-id`, and refuses `run_exists`,
  `kind_mount_mismatch` (also `needs_connectors` with mount `no_tools`, which loads no
  connector) and `pinned_call_required`. Each kind has its own pool (tasks 2, refreshes and
  watches 1, the rest 2); over it, a run waits as `run.queued {position}`.
- **Its account** (task #15, `crate::route`): `run.start {connectors?, account?}` (and a
  job's run template) picks the account the run goes on. It is decided once, at
  `run.start`, so its refusals are the start's reply, and it is kept in `run.json`: a
  queued run, every try (5.5) and `run.resume` keep it, and none is picked again.
  `run.started`, `run.get` and `run.list` carry it as `account: {slot, by}`, `by` being
  `pinned`, `preference`, `connectors` or `default`.
  - **Pinned** (`account`, a slot as `connectors.list` names it): the slot must be one
    rlx knows (`no_such_account`) with both its homes (`account_unknown`), and each of
    `connectors` connected there now (`connector_unavailable`). A pin is never refused
    as usage-limited: the run may end `rate_limited`. It reads no routing preference.
  - **By preference** (task #62, the hub's ruling 2): with no `account`, the routing
    preferences in the settings choose it, when one applies. They are structured, never
    free text: `routing.connectors` (`{"<connector id>": {account?, identity?}}`, at least
    one) and `routing.spaces` (`{"<space>": {account?, connectors?}}`), both under
    **Settings** above. One applies whenever it exists, not only on ambiguity, by the
    rule rlx.app ships (rlxapp PR #18). For each of `connectors`, the choice is the run's space's own for it, else
    the space's `account`, else `routing.connectors`'; with no connectors, the space's
    `account`, which then runs the run on that account's homes exactly as a routed run.
    A choice with an `identity` names, first, the accounts where the connector is
    connected now and rlxd knows that identity on every field the choice names, whatever
    its `account` says (logged as the identity matching another slot), judged on that
    connector alone, as rlx.app's `route()` does. Two or more narrow the run to them,
    and the one with the most headroom takes it (each one's identity known and the same).
    When none is, it falls back to its `account` while rlxd knows nobody there on that
    connector (a release build reads no identity), whatever other accounts it has read.
    Every choice that applies must name the same accounts; the ones of those that hold
    every one of the run's connectors take it, as a pin is taken. A choice that doesn't
    hold now **refuses** the run, naming it in `detail.preference`
    (`{key, space?, connector?}`), and is never skipped, since the rules below could
    hand the run to another company's Slack. It waits, and never moves:
    - `connector_unavailable` when its account lacks a connector, including the account
      its identity names (so a Slack and Gmail run whose Slack is Acme's, on an account
      without Gmail, waits for that Gmail and never falls back to the choice's slot);
    - `no_such_account` and `account_unknown` (`detail: {account, preference}`) for an
      account rlx doesn't know, or one without both homes;
    - `connector_account_limited` when every account it names is limited: the run is
      never moved to another, unlike a pin it is refused;
    - `connector_unavailable` also when no account has the choice's identity connected
      now: one rlxd last read as that identity holds the connector not connected (on it);
      the choice's `account` is known as another workspace there (on it); or it names
      no `account`. With two or more accounts connected and known as workspaces, none
      of them the choice's, it is `ambiguous_account` instead, for the person to choose
      again;
    - `ambiguous_account` when two choices name no account in common.

    The hint of a preference's `connector_unavailable` names the fix first: "Connect
    <connector> on slot N; or pin the run's account, or settings.set <key> to change the
    choice"; with the connector connected there as another workspace, "<connector> on
    slot N is another workspace; pin the run's account, or settings.set <key> to change
    the choice"; or, with no account to name (an identity-only choice), "Connect
    <connector> where the chosen workspace is, or connectors.list {"refresh": true} reads
    who each account is; or pin the run's account, or settings.set <key> to change the
    choice".

    A routing key rlxd can't read at start is set aside whole, as any setting is, and it
    then **fails closed**: until a `settings.set` or `settings.delete` of that key, an
    unpinned run the key could decide is refused (`internal`, as a read error is, with
    the hint "settings.set <key> again, or settings.delete it; until then, pin the run's
    account"). For `routing.connectors` that is any run naming a connector. For
    `routing.spaces` it is a run of a space the key named, or any run when what it held
    isn't an object. A pinned run still starts. A whole settings file set aside at start
    whose bytes name `routing.`, or that couldn't be read at all, may have held a choice,
    so both routing keys are taken as set aside, their values unknown; one that names no
    routing key blocks nothing.

    rlxd's log names the run, its slot and the preference's key and settings version,
    never its value. A value set aside is logged by its key and the kind of problem
    alone; its connector ids and space names stay in the file it is set aside to.
  - **By connectors** (`connectors`, no `account`, no preference that applies): the
    accounts whose connector map
    holds every one of them `connected` now, with both homes known, may take it. None:
    `connector_unavailable {connector, accounts: [{account, status}]}`, for the first of
    `connectors` that leaves none, `status` being the map's (`needs-auth`, `pending`,
    `failed`), `absent` (read, and not listed) or `unread` (never read, or its homes not
    known). `accounts` are those that hold every connector named before it (every
    account, for the first), so connecting it on any of them is what the run needs, and
    it is never `connected` there; an account dropped for an earlier one isn't listed.
    For a pin, `accounts` are every account rlx knows. Two or more: `ambiguous_account {connector, candidates: [{account,
    identity}]}`, unless every one's identity on every connector is known and they are
    all the same (manager #4188, the strict rule: a release build reads no identity yet,
    so a send never picks an account by its headroom alone); `identity` is `null` where
    rlxd hasn't read it, and only a row connected now has one. The client asks once and
    pins `account`. Then the brain's `usage` ranks them: those not limited, least used
    first; one with no reading on record last, but still eligible; the lowest slot on a
    tie. All limited: `connector_account_limited {connector, account, resets_at?}`, the
    one whose limit resets soonest; no run starts on an account without the connector.
    Ambiguity is decided before limits, so a limited account's workspace is never traded
    for another's.
  - **None of these:** the app's environment, as every run before routing (`by: default`, its
    slot the account the attempt's home is, when rlx knows one).
  - The route reads the connector map as it is: nothing is read at `run.start`, which
    stays fast; a refusal names what is `unread`, and the client refreshes
    (`connectors.list {refresh: true}`) and starts again. Usage is Python's: rlxd asks the
    brain's read-only `usage` (each account's fullest window, percent used, from the
    reading on record, and whether it refuses requests now, by Python's rule, with when
    that ends), within 1 s to accept and 2 s to answer; with no brain, or no answer,
    every account ranks as one with no reading and none is refused as limited.
  - A pinned or routed run's every attempt runs on its account's homes, as the map's
    reads do: the app's `claude` and values from one snapshot, then a managed slot's
    `CLAUDE_CONFIG_DIR` and `CLAUDE_CODE_TMPDIR`, or both taken away for the plain
    account, and no `CLAUDE_SECURESTORAGE_CONFIG_DIR` but the account's own. Its init is
    filed under that account, and a sign-in there clears its `needs_you {reason:
    "auth"}`. Its sessions are in that account's `CLAUDE_CONFIG_DIR`, the home its `run.json`
    records, which a gated try's take-back reaches too, and `space.erase` takes its
    transcript from (below). Its `connectors` are checked at init as
    `needs_connectors` are (5.5). It is gated like any other run (5.1). An attempt whose
    account rlx no longer knows fails, and `run.resume` of its run is refused
    `no_such_account` (or `account_unknown`). rlxd's log names the slot and why (`run …:
    on account 2 (connectors)`), never a home or an identity.
- **The command line** is 2.1's exactly: `-p --output-format stream-json --verbose
  --input-format stream-json --session-id <run_id> [--no-session-persistence] --tools ""
  [--strict-mcp-config] [--json-schema …] [--append-system-prompt …]
  [--include-partial-messages] --settings <home>/rlxd/runs/<run_id>/<attempt>/settings.json
  --setting-sources project --permission-mode dontAsk`, never `--allowedTools` or `--bare`.
  Each attempt starts the absolute `claude` resolved when the app last set its
  environment, or when rlxd started (4.3, never a lookup at the run's start), with the
  app's `PATH`, `CLAUDE_CONFIG_DIR` and `CLAUDE_SECURESTORAGE_CONFIG_DIR` on top of rlxd's
  own environment ([The app's environment](#the-apps-environment-for-claude-code)).
  `run.start`, `run.resume` and `connectors.call` refuse `claude_not_found` when that
  resolved to none, and `claude_not_runnable` when to a batch file.
- **Each attempt's settings** hold one PreToolUse hook (matcher `*`) running `rlxd-hook
  pre-tool-use --run <run_id> --attempt <n> --deadline-ms <deadline_ms>` by the absolute
  path of the `rlxd-hook` beside rlxd (quoted when it must be; on Windows in forward
  slashes, always quoted), with a timeout of `deadline_ms / 1000 + 10` s. When rlxd can't
  name that path, `run.start` refuses `hook_not_found`; it never falls back to a name on
  `PATH`. Its requests are decided by the tool-call gate below. rlxd-hook reads the
  attempt's key from its `RLXD_HOOK_KEY` and sends it as `hook`'s `hook_key` only (never
  with the hook's variables, never on its stdout or stderr), and rlxd binds the request to
  the run's live attempt by that key and by the process that connected. Its own timer is
  `deadline_ms` and 5 s, past the gate's deadline and below Claude Code's timeout for the
  hook. It prints rlxd's reply only when it is the gate's allow or deny; anything else (no
  run or key on its side, no rlxd, a refusal, a dropped connection, a reply it can't
  read, its timer) is a deny.
- **Stdin stays open**: the prompt is a stream-json user message, and stdin closes only
  after the `result`. Each stream-json line becomes `run.started`, `run.text` (and
  partial chunks under `partial`), `run.tool_result` (content up to 1 MiB, then
  `truncated`), `run.rate_limited`, `run.done` or `run.failed {reason}`. Types and fields
  rlxd doesn't know are ignored. A line over 16 MiB fails the run (`line_too_long`)
  without rlxd holding it, and a result or structured output over 1 MiB fails it
  (`output_too_large`), so a run always gets its end.
- **The process tree.** On macOS and Linux Claude Code runs under a guard, the hidden
  `rlxd __run-guard`, which leads a new session and process group (ids: its pid, which
  stays held while it is unreaped); Claude Code and what it starts run in that group,
  with no terminal. The guard kills the group when Claude Code exits (what it left
  running goes with it), and when rlxd dies (it checks its parent every 100 ms; on Linux
  its parent-death signal too, and Claude Code's from the guard). rlxd kills the group
  on a cancel or a timeout, and as soon as it sees the guard exit, before it reaps it,
  so a guard killed alone leaves nothing. The guard tells rlxd how Claude Code ended
  (`exit 1`, `signal 6`) over an inherited pipe, for `run.failed`'s message, and never
  re-raises the signal. On Windows Claude Code is started suspended inside a Job Object
  with `KILL_ON_JOB_CLOSE`. A clean stop ends every run in flight `failed {reason:
  "engine_restarted"}`.
- **The log** of each run is `<home>/rlxd/runs/<run_id>/`: `run.json`, rewritten whole and
  durably, and `events.jsonl`, each event as published. The runner numbers each run's
  events itself, under that run's own lock: an event that changes the run's state
  (`run.started`, `run.needs_you`, each end) is written into `run.json`, after the log so
  far is fsynced, before it is published; any other event is published, then appended,
  and fsynced with the run's next state event or every 64. No fsync happens under the
  bus's lock or the runner's, so a slow disk under one run holds up no other run and no
  other topic.
- **The lifecycle** (5.4). `run.get {run_id}` and `run.list {states?, job_id?, limit?}`
  read the runs rlxd knows, those from before a restart too: rlxd reads every run's record
  when it starts. `run.events {run_id, from_run_seq}` replays a run's log from disk,
  never from the bus's buffer, then follows a live run until it ends; `rlxd call` prints
  each event as a line and exits 0 when the stream closes.
- **Needs-you and resume.** A finished run whose output matches `needs_you_when` ends
  `run.needs_you {reason: "question", question}`, after `needs_you.raised` on the
  `needs_you` topic. `run.resume {run_id, reply?}` goes on with a run that has no live
  process as a new attempt (`--resume <run_id>`, its own settings file, the reply as its
  first message), and `needs_you.cleared` follows, after a restart too. It refuses
  `run_alive`, `not_resumable` (a `send_executor`) and `no_session`, also for a run that
  never reached `run.started` (cancelled while queued, failed before it started), which
  has no session to resume.
- **After a crash or a `kill -9`,** the guard has already ended the run's process group.
  Should the guard have died with rlxd (`killall -9 rlxd`), the next rlxd, in the same
  boot only, kills the guard's group if the guard still runs with the recorded pid and
  start time. Otherwise the group is the run's only when one of its processes, in the
  guard's session and started at or after the run, carries `RLXD_RUN_ID=<run_id>`, which
  every process of a run inherits (a group's id can't be taken while one of its
  processes lives); then each such process is killed. On macOS an Apple binary's
  environment is hidden, even from its own user, so a run whose leftovers are all
  Apple's (a Bash tool's `zsh`, `sleep` or `tail -f`, with Claude Code gone) can't be
  told from another group, and is left: the sweep never kills what it can't tell is the
  run's. On Linux Claude Code dies with the guard (its parent-death signal), and
  `/proc` shows the environment of each of the user's own processes. It cuts a torn last line from the run's log,
  puts back a state event its record holds that the log lost, and ends the run `failed
  {reason: "engine_restarted"}`, numbered on from its log.
- **`job_id`** is set by rlxd alone, for the scheduler (7.6). Test builds have
  `debug.run_start`, `run.start`'s params plus a `job_id`.
- **Spaces.** `space.ensure {name}` makes `<home>/spaces/<name>/` with an empty project
  `.claude/settings.json`, and returns its resolved path. It is not a project: no `.git`,
  not onboarded. Names are 1 to 64 lower-case letters, digits, `-`, `_` and `.`, with no
  separator, no `..` and no leading dot. `space.erase {name}` deletes the folder, the
  Claude Code session files of its runs, and rlxd's records of them. A run's session
  file is `projects/<encoded space dir>/<run_id>.jsonl`, the space dir encoded as Claude Code
  does, under the one home that run recorded in `run.json` (contract #4276): the
  `CLAUDE_CONFIG_DIR` its latest attempt ran on, a pinned or routed run's account's (the
  plain account's `~/.claude`), or, with none recorded, Claude Code's default
  `~/.claude`: rlxd's own `CLAUDE_CONFIG_DIR` reaches no run (#48), so a run the app gave no
  `CLAUDE_CONFIG_DIR` (`env.set`) took the default. A relative one is taken in the space, as Claude
  Code took it. No other home and no other project folder is touched, and a home that
  is gone has nothing of the run's to remove. What is joined below the home is one plain
  name each, never `..`.
  **Privacy grade** (hub #2519, ruled in #4436; task #50). Under that same home it also
  removes what Claude Code keeps for that one session, keyed on its session id, the
  run's `run_id`: `projects/<encoded space dir>/<run_id>/` (subagent transcripts, tool
  results), `file-history/<run_id>/`, `tasks/<run_id>/`, `session-env/<run_id>/` and
  `debug/<run_id>.txt`. Never a whole folder, never another session's entries; a link at
  or inside one goes as a link, its target left, and is named in `links`. It does so
  only for a run whose every attempt ran on a Claude Code version rlxd has read the code
  of (`crates/rlxd/src/runner/erase_layouts.rs`: every release from 2.1.318 to 2.1.332,
  each with its package's SHA-256, found by `tests/probes/erase_evidence.py`). Each
  attempt's version is kept in `run.json` (`claude_versions`), from its `system/init`; a
  record without one is taken as on the version installed now. Any other run keeps those
  files: only its transcript goes, and the reply names it in `extra.skipped_unverified
  [{run_id, claude_versions}]`. `todos/` is not erased: no version read writes it. A team's
  task list, or one `CLAUDE_CODE_TASK_LIST_ID` named, is not the session's and stays.
  **Some data may remain in Claude Code's own storage.** Claude Code's storage-v5
  backend, when a session has one, keeps the same data through keys whose place on disk
  is not known. Task #58 read every published build of some (version, platform) pairs as
  bytes, never run (the npm platform package, the native installer's binary, and on macOS
  the `claude.app` bundle), and found no backend in them to be built, whatever the flag,
  env var or setting (`erase_layouts.rs`'s `NO_BACKEND`; `tests/probes/erase_evidence.py`
  and its `storage_v5_evidence.json`): every platform of 2.1.332, and darwin-arm64 and
  darwin-x64 of 2.1.318 to 2.1.331. Unless every run of the space ran only such versions,
  by each attempt's own `system/init` record (never the installed version), on every
  platform a Claude Code on this machine may be (both darwin builds on a Mac, glibc and
  musl on Linux, x64 and arm64 on Windows), the reply's `extra.storage_backend_unverified`
  names those keys (`transcript`, `fileHistory`, `task`, `log`, `userConfigDir`). It names
  them too when a run's Claude Code was not a build the evidence read: rlxd records the
  SHA-256 of the binary each start executed (`run.json`'s `claude_binaries`, hashed once
  per file, links followed), and only one that is a read build of the version its init
  named counts, however it was installed. And it names them when a run started a Claude
  Code whose init named no version (`run.json`'s
  `unversioned_starts`; that run keeps its files beyond the transcript), when a run record
  could not be read, and when a downloads mirror may have served Claude Code: the run's
  server-managed settings (`remote-settings.json` in its config directory, and under an
  organization's sign-in its hybrid cache, `state/hybrid-settings*.json` there) or this
  machine's managed settings (`managed-settings.json`, `managed-settings.d`, the MDM plist
  or policy registry keys) name `downloadsMirrorUrl` or a policy helper, or can't be read.
  **Claude Code's memory** (its auto-memory, `projects/<folder>/memory/` unless moved, and
  its memory sync) is not erased, since a user's own project memory may share it. rlxd
  turns it off for each run it starts (`CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`, #68), in its
  environment and in its `--settings` env, which Claude Code applies after the space's
  project settings and the legacy `.claude.json` env, unless the protected key
  `policy.claude_memory` (`{spaces: {<space>: "on"}}`, gate-only) names the run's space;
  `connectors.call`, a connectors read and the one-turn probe always get it. Each start
  records `memory` (`off: …` or `on`) in `run.json`'s `claude_binaries`, with the space's
  memory as rlxd read it before the spawn and once the process ended (`memory_before`,
  `memory_after`: `absent` or `listed` with a digest of every entry; else `over_cap` past
  256 entries or 32 MiB hashed, `unreadable`, `settings` when a source may turn memory on
  or move it, or `git` when the space is in a git work tree, none of which vouches for
  anything) and whether another Claude Code wrote below the space's project folder
  meanwhile (`other_session`). A settings source counts when the `env` of the legacy
  global config (`.claude.json`, or `.config.json`, which Claude Code takes first when
  it isn't empty) names a memory variable, or the space's `.claude/settings.json` or
  `settings.local.json`, the server-managed settings or this machine's managed ones
  (the Windows policy registry included, in any case) mention memory or a policy helper,
  or the user settings name `autoMemoryDirectory`. In a git work tree,
  Claude Code keys its memory on the repository's root, which rlxd does not compute yet,
  so such a space never erases complete. `memory` is named whenever the space had a run,
  unless every start of every run had it off on a build the evidence proves the switch
  for (`NoBackend.memory_switch`, every pair read), read the same before and after,
  vouching, with no other session, and at erase time no memory folder, git work tree or
  settings source says otherwise; a `connectors.call` start, whose version rlxd never
  reads, proves nothing. Account-level recall stays as the account sets it: an app run may
  read account-level memory when the account's recall is on (a read, out of #68's scope).
  Otherwise `extra.complete` is `false`: `space.erase` never claims a full erase while
  anything may remain
  (the hub's ruling (b), #4875; the manager's on #5816). A client says what was removed,
  and that some data may remain in Claude Code's storage or memory, never a bare
  "Erased"; only `complete: true` is a full erase.
  It refuses `runs_live` while a run in the space is queued, running, being started or
  being resumed, and `link_refused` (`detail.paths`) when a link, a junction or a mount
  point is below a root on the way: `spaces/`, the space itself, a run's home's
  `projects/`, the space's folder there, or the home's `file-history/`, `tasks/`,
  `session-env/` or `debug/` where a run's files are to go; nothing is removed then. `<home>` and each
  run's home are roots, taken as they resolve once (a `~/.claude` kept in dotfiles is
  fine), and a home is only gone into for a run of the space. A run's session file that
  is a link goes as a link, its target left. Every folder on the way is
  opened once without following a link, and checked and removed through what was opened
  (`openat` and `unlinkat` on macOS and Linux; on Windows, handles that keep the folders
  from being renamed meanwhile), so a link put there after the check is never followed.
  A link inside the space goes as a link and is named in `links`, every one, under the
  space's resolved path. A mount point inside the space (another filesystem, or on Linux
  a bind mount of the same one) is never gone into, and a tree more than 256 folders
  deep is not removed past that: either fails the erase `erase_incomplete`, naming it.
  A second erase of a space being erased gets `erase_in_progress`. Paths it can't remove
  fail it `erase_incomplete` (`detail {removed, failed}`, each failure named under the
  space's resolved path), the runs concerned keep their records, and erasing again
  finishes.

## Connectors

The user's Claude Code connectors, the claude.ai MCP servers (handoff 0.11.0, 2.4, 5.3's
listing, 5.5 and 7.7): `crate::connectors`, and the gate in `crate::runner::connector_gate`.

- **The gate.** A run with `needs_connectors` makes up to 3 tries, each its own Claude
  Code, with backoffs of 2 s and 5 s, and starts no turn until each named connector is
  `connected`. On route 2, the default, a try holds stdin open for `connector_settle_s`
  (5 s, from the spawn plus half a second for Claude Code to come up), sends the prompt,
  and reads the `system/init` that follows; on a miss it is ended at once, and nothing
  it wrote reaches a client. Route 1 (capability `connectors.gate_before_turn`, which a
  release build doesn't announce until the probe finds it, and a test build with
  `RLXD_TEST_CONNECTOR_ROUTE=1` does) waits up to `connector_wait_s` (10 s) for the
  states before it sends the prompt. A `needs-auth` or `failed` connector stops the gate
  at once. When it gives up, the run ends `run.failed {reason: "connectors", connectors:
  [{id, status}]}`, after `needs_you.raised {reason: "auth"}` when a connector's sign-in
  lapsed. That needs-you is kept in the run's record, with the home the run's attempt
  ran on, and cleared once rlxd sees each connector it names `connected` again on that
  home's account (a login's end, or any later `system/init`), never another's, or by a
  resume or the space's erase. A run that never reached `run.started` has no
  session to resume (`no_session`): a new run is the way on.
- **What a missed try leaves.** Nothing of a try ended unconfirmed stays in the run's
  session: a miss, or any other end before its connectors are confirmed (a cancel, the
  timeout, rlxd stopping, a broken read, Claude Code's exit). On a first attempt (`--session-id`), the session file the try left is
  removed, so the next try starts it anew. On a resumed attempt (`--resume`), the file is
  the run's whole session: it is never removed, only cut back to its length before the
  attempt's first try, so a later resume goes on from what was delivered.
- **Accounts.** The map holds each Claude Code account rlx knows, by its slot (task #14,
  `crate::connector_map`). The brain says which there are (`accounts`, read-only: rlxd
  never writes the account registry or reads the Keychain): slot 1, the default account,
  the plain `claude`; and each managed slot, with its `CLAUDE_CONFIG_DIR` and
  `CLAUDE_CODE_TMPDIR`, and a mark of who is signed in there (a SHA-256 the brain makes of
  the account's id). rlxd keeps those homes and that mark in its own file, beside each
  account's connectors: the cache is keyed by each account's home, so a run's init is
  filed under the entry the brain gave for that home (its mark kept), and a new mark is a
  new sign-in, to read at once. The file is rlxd's alone (0600); the homes and the mark
  are never on the wire, in an event, or in rlxd's log. When the runs'
  `CLAUDE_CONFIG_DIR` names one (the app's when it set one, as runs get it, 4.3; else
  rlxd's own), or a run's init waits, rlxd asks the brain, at its start and after an
  `env.set` that leaves it unknown, so it knows which account each run used (with none
  named, the plain account). The ask runs on its own: an `env.set` made meanwhile is
  taken at once. Without a
  brain, there is the plain account alone; with the brain unavailable, the accounts stay
  as they were. A managed account is read only with both of its homes as rlx gave them:
  one whose `CLAUDE_CODE_TMPDIR` rlxd doesn't know (a restart with no brain to say it) is
  not read, `account_unknown`, rather than read with rlxd's own. An account gone from its
  list is dropped, with a `connector.removed {account, id}` for each of its connectors.
- **The cache.** Each `system/init` rlxd takes as a run's truth updates the account its
  own attempt ran on, as the brain gave it: by the `CLAUDE_CONFIG_DIR` that attempt
  started with (the app's then, when it set one, else rlxd's own), never the runs' home
  now, which an `env.set` may have changed since. That is the account whose
  `CLAUDE_CONFIG_DIR` it is, matched by its resolved path, or the plain account when it
  names none. Until rlx has said which accounts there are, rlxd holds the latest init
  with that home and files it by it then; one that is no account rlx knows is filed
  nowhere, never under a guess. That is an ungated run's (not `no_tools`, which lists none), a gated run's once
  confirmed, the last try's of one that failed, and a one-turn probe's. So does a
  `connectors.call` that finds its connector `needs-auth` or `failed`, and a login's
  end: each in the account of the home its own start read (the app's `CLAUDE_CONFIG_DIR`
  then, else rlxd's own), and nowhere when that is no account rlx knows. The runs'
  account now only says what a run, call or login started now runs on; it never files
  a result. A read that lists
  no server at all empties nothing, since a Claude Code that loaded none (E9's stdin at
  EOF) says the same. A server's `source` is its kind (`claude.ai`, or `mcp` for a local
  one), init's where it gives one (`claudeai` is a claude.ai connector), and its tools
  are those under `mcp__<name>__`, the name as Claude Code writes it (the tool-call
  gate's `claude_server_name`). Each connector has the `checked_at` of its last read, and
  an `identity`, `null` until rlxd reads one (below). The cache is kept in
  `<home>/rlxd/connectors.json` (0600), each account's entry by slot, written whole
  (`durable::write`) under the cache's lock before any change is published; a file from
  before accounts loads as the default account's. Each change is an event on the
  `connector` topic: `connector.added {account, id}`, `connector.removed {account, id}`,
  and `connector.changed {account, id, status, previous_status}` once for each real
  change.
- **The listing** (task #49). Each account's latest listing with no model turn
  (`refresh`'s `mcp_status`, below) is kept in its entry apart from its connectors, which
  every read replaces, a run's init too: it holds the read-only hints the tool-call gate
  takes for a tool when a run's own init carries none (hub #2718, ruled in #4436). It is
  rlxd's own, in `connectors.json`, and never on the wire. Each server's entry is made
  from its own `mcp_status` row alone (its own tools, its own `readOnly`), and a tool whose
  name fits two listed servers (as Claude Code writes their names: a local
  `claude_ai_Slack` beside the connector `claude.ai Slack`, or one named
  `claude_ai_Slack__x`) is in neither's, so no look-alike lends the connector a hint; a
  `connectors.call`'s own listing gives such a tool no hint either. Its staleness rule: a
  server's entries hold until that server is listed again.
  - The account's next listing replaces the last whole: a tool it lacks has none, and
    nothing of an older one is kept.
  - A later `system/init` of the account that lists servers but not that one, or lists
    it `connected` with another set of tools, drops its entries until the next listing
    (the server went, or changed). One that shows it `pending`, `needs-auth` or `failed`
    lists none of its tools, and leaves them.
  - A `connectors.call`'s own `mcp_status` of the account that shows it `connected` with
    other tools or hints drops them too; it never adds any.
  - Another sign-in (a new login mark) drops the account's whole listing, as it forgets
    who the account was.
  - The gate takes an entry only while the run's own init lists that server, from the
    same source, with exactly its tools. It reads the listings from memory, refreshed as
    the cache is written, so it never waits on the cache's lock or its file.

  There is no age bound: an entry holds as long as its server's tools are unchanged, and
  the background lists each account again daily.
- **`connectors.list {refresh?, allow_turn?, account?}`** gives the cache, to every
  role: `accounts`, each account's `{account, label, connectors, as_of, from, error}`
  (only `account`'s with one; a slot rlx doesn't know is `no_such_account`), and, at the
  top level as before, the plain account's (slot 1's) `connectors`, `as_of` and `from`.
  - With the capability `connectors.no_turn` (a test build with
    `RLXD_TEST_CONNECTORS_NO_TURN=1`; a release build only once the owner's probe,
    `rlxd/tests/probes/connector_map.sh`, confirms the route), `refresh` reads each account's connectors, or `account`'s, with
    no model turn (`runner/discover.rs`, spike #5's `mcp_status`), one Claude Code at a
    time: started on a control channel in `<home>/rlxd/connectors-read/<slot>/` (which
    must hold no Claude Code settings rlxd didn't write, as a `connectors.call`'s folder
    must not: else `untrusted_settings`), with no tools, no session and project settings
    only. It starts the `claude` the app's environment resolved to, on the account's
    environment: a run's (the app's values on top of rlxd's own), then a managed slot's
    `CLAUDE_CONFIG_DIR` and `CLAUDE_CODE_TMPDIR` from its record, or neither for the
    default account, even when the app's values carry `CLAUDE_CONFIG_DIR`. No account's
    read gets `CLAUDE_SECURESTORAGE_CONFIG_DIR`, the app's or rlxd's: it picks whose
    Keychain login Claude Code reads, which then keys on the account's own
    `CLAUDE_CONFIG_DIR` (the default item for the plain account). A managed account rlx
    gives its own (`secure_storage_dir`, once rlx pins one) is read with it. Runs keep the
    app's. It writes
    no user line and makes no call: `initialize`, then `mcp_status` every 250 ms until it
    lists a server and none is `pending`, and `model_turns: 0`, `from: "listing"`. An
    account that hasn't settled in 15 s keeps what was read before, with `error:
    {code: "settle_timeout"}`, and no event; one whose Claude Code refuses `mcp_status`,
    `no_route`. The refresh fails only when no account was read. A refresh of an
    account being read joins that read.
  - Without the capability, `refresh` is `no_route`, unless `allow_turn`, which `app`,
    `cli` and `tui` may pass (`remote` gets `role_not_allowed`): then rlxd runs its own
    one-turn probe of one account, `account` or the default one, never more: not a run,
    with the user's MCP servers loaded and every tool call it attempts denied by rlxd
    itself (its settings' hook is `rlxd __probe-deny`, which opens no connection), and
    reports `model_turns: 1`. Like a read, the probe starts the `claude` the app's
    environment resolved to, on the account's environment, and is refused
    `claude_not_found` or `claude_not_runnable` as `run.start` is. rlxd's log says when
    each probe and each read ran, of which slot, and holds neither a probe's prompt nor
    what either listed.
  - **Identity** (task #14, step 2; `crate::identity`): after an explicit refresh's reads
    by an `app`, `cli` or `tui` client (a `remote` refresh reads the statuses alone, as
    `connectors.call` refuses `remote`), and only with the capability `connectors.call`
    on and an app connected now, rlxd asks
    who each account is on each connector its identity table names: `{workspace?, user?,
    email?}`. One call per account and connector, at most, of the table's read tool with
    its fixed input, and only when that account's own listing holds the connector
    `connected` and the tool with `read_only_hint: true`. Each is a `connectors.call` run
    on that account's environment (as a read's: the app's `claude` and values, then the
    account's homes, and no Keychain login dir but its own), a gated `watch` run in
    `run.list` and the ledger
    started by `rlxd-identity`, and the app decides it. Its result is the identity
    reader's alone: the run's `run.tool_result` carries no content (`null`), so no event
    and nothing in the run's folder holds it; only the identity read from it, in the cache
    and `connectors.list`'s reply. A deny, a failure or an answer that says nothing
    changes nothing, and an identity read raises no needs-you: a connector it finds
    signed out is filed so under its account, and `connector.changed` tells the app; an identity stays as read until the account is signed in as someone
    else, and a new mark forgets it at once, before any read. Never from a tick, and
    never in rlxd's log. A release
    build's table is empty until the owner's probe (M4) names each connector's tool; a
    test build's holds the fixture's `claude.ai Fixture` `whoami`.
  - **In the background**, only with `connectors.no_turn` (no turn is ever spent unasked):
    every 10 minutes rlxd asks the brain for the accounts again and reads at once each
    new one and each signed in again (another mark); any other account is read again
    once its last read was tried over 24 h ago, whether that read succeeded or failed, so
    at most daily. A client that goes mid-read doesn't end the read: it runs on to its
    bound, and a later refresh of that account joins it.
- **`read_only_hint`** is each tool's MCP `readOnlyHint` when `system/init` lists the
  tool with annotations, else `null`: Claude Code 2.1 lists names only.
- **`connectors.login {id}`**, for `app`, `cli` and `tui` (`remote` gets
  `role_not_allowed`), runs `claude mcp login -- <id>` in an rlxd PTY, by Claude Code's
  absolute path, and returns `{login_id}`. An id that begins with `-` is refused
  (`invalid_params`). It reads the PTY's screen for the first URL:
  an `https://` one is `connector.login.open_url` then `connector.login.waiting`, and
  the login's exit 0 is `connector.login.done {status: "connected"}`; anything else is
  `connector.login.error {code}` (`not_https`, `no_url`, `failed`, `timed_out`,
  `claude_not_found`, `claude_not_runnable`). Its `claude` and environment are a run's:
  the app's (4.3), on top of rlxd's own, and its sign-in is filed in the account of the
  home it started on. No URL's query, where a login's secrets are, is
  ever in rlxd's log. The PTY is killed when the login ends. The login's events and
  its PTY reach `app`, `cli` and `tui` only, never `remote` (hub #4416): see the event
  bus and PTYs.
- **`connectors.call {run_id, connector, tool, input}`** (5.3 phase 2; spike #5, route a)
  makes exactly one call of the connector's tool through Claude Code's own MCP client,
  with no model turn, for `app`, `cli` and `tui` (`remote` gets `role_not_allowed`). It
  needs the capability `connectors.call`, which a release build doesn't announce until
  the owner-run probe confirms the route (test builds: `RLXD_TEST_CONNECTORS_CALL=1`);
  without it the call is `no_route`. The call is a run: kind `watch`, mounting the one
  connector, `pinned_call` its tool and its input's RFC 8785 SHA-256, never resumed
  (`not_resumable`). Its Claude Code is started on a control channel (`--permission-mode
  manual --permission-prompts host --permission-prompt-tool stdio`, no `--settings`, no
  session), the `claude` and environment a run's (4.3), and is never written a user line: `initialize`, whose capabilities must list
  `mcp_call_check_permissions_v1` (else the run fails `error`, naming it, and the call is
  `no_route`: an older Claude Code would run it unchecked); `mcp_status`, polled until the
  connector is `connected`, whose tools (named as Claude Code names them) and
  `readOnly: true` hints are what the gate's rules decide by. **rlxd's rules run before
  anything is sent:** the mount and the tool's one claude.ai server, kind `watch` (so the
  tool must be read-only) and the pinned call; one that denies is a deny `by: "rlxd"` in
  the ledger (`call_id: "rlxd_mcp_call"`) and the call is never sent, so nothing that might
  let Claude Code skip its ask can run a tool rlxd's rules deny. A tool the connectors'
  cache knows is not read-only is denied so before Claude Code starts. Then one
  `mcp_call`, always with `check_permissions: true`. Claude Code's `can_use_tool` takes
  the gate's own path (rlxd's rules again, then the app, then the ledger), and an allow
  answers with the pinned input as `updatedInput`, never the request's. A second
  `can_use_tool` (one rlxd can't read counts as the first) is a second call, which a
  `connectors.call` never makes: it is denied `by: "rlxd"` at once (never the app's), the
  tree is killed, and the call is `call_failed`, the first call's content dropped. **No settings but rlxd's:** Claude Code
  decides a `check_permissions` call by its settings' rules and hooks before it asks
  `can_use_tool`, and a rule that allowed the call would skip every rule of rlxd's. So it
  loads no user or local settings (`--setting-sources project`) and runs not in the space
  but in an empty, private folder of the run's own (`runs/<run_id>/call/`), which rlxd
  writes nothing into; before Claude Code starts and again before the call is sent, rlxd
  checks it holds no `.claude/settings.json` or `.claude/settings.local.json`, failing
  closed (anything there, or an error reading it, fails the run with no call made:
  `untrusted_settings`, `detail.path`). The checks are of a moment; an organisation's
  managed settings, which no flag turns off, are its own control. The run
  emits `run.started`,
  `run.tool_call`, `run.tool_decided` and `run.tool_result`, and ends `run.done
  {num_turns: 0}`, or `run.failed {reason: "denied"}` on a deny. The reply is `{run_id,
  decision, content?, is_error?, model_turns: 0}`; a deny is `denied` (`detail.by`,
  `detail.reason`, `detail.call_id`); any other end is `call_failed` (`detail.reason`,
  the run's). A call that comes back with no `can_use_tool` first (or after a deny) fails
  all the same, `call_failed` (never `denied`: it ran): its content is dropped, the ledger keeps it (`by: "rlxd"`, `unknown`, or
  `error`), and rlxd's log names what can skip the ask. Every read is bounded: a 4 MiB
  line, a wait for `initialize`'s reply (15 s), the connector (30 s), the `can_use_tool`
  (30 s, and at least the app's `deadline_ms` and 5 s), and the result (60 s from the
  moment any answer, allow or deny, is given), and the run's `timeout_s` (their sum and
  `deadline_ms`); any of them, or a model turn's line, kills the tree, and after a kill
  Claude Code's stderr is read for 5 s at most (a process that left the tree may hold
  it). A deny, however
  long the app took or by `timeout`, ends `run.failed {reason: "denied"}`.
- **The probe.** `rlxd/tests/probes/connectors_route.sh` is the owner-run check of what
  only the real Claude Code can say: the route, whether `system/init` carries
  annotations, `claude mcp login`'s output, and the handoff's `[real]` lines.
## The tool-call gate

Every tool call of every run is decided by rlxd (handoff 0.11.0, 5.1), the
`crate::runner::gate` module, and it fails closed.

- **A hook request is bound to its run.** It must name the run's running attempt, carry
  that attempt's key, and come from a process inside the run. The key is 256 random bits
  made at each attempt's start (an attempt with no randomness doesn't start) and given to
  Claude Code as `RLXD_HOOK_KEY`, so its hooks inherit it; it is compared in constant
  time, and never logged, published or written (not in `run.json`, the run's log, its
  settings, or rlxd's log). Any other request is denied at once, with no event and no
  ledger entry.
- **Inside the run** is by ancestry, not process group: Claude Code starts each hook
  detached, in a session and process group of its own. On macOS and Linux the asking
  process must descend from the run's guard by its parent chain, each step up checked
  to be the real parent (a parent never started after its child, so a pid given to
  another process since fails), and the asking process itself is the one pinned when
  the connection was accepted: Linux holds its pidfd across the check, macOS requires
  the process at its pid to have started before the connection was accepted. macOS has
  no public handle on a process, so its pin is a pid and a start time, with two windows
  left open: a peer that exits between its `connect` and rlxd's `accept`, its pid reused
  in that instant, and a process started after the wall clock was stepped back past the
  accept. Neither is in reach: macOS hands out pids in order, and a pid that passes must
  also be inside the run, whose processes hold the key already. On Windows it must be in
  the run's Job Object, checked through the process handle pinned when the pipe
  connected. fake-claude starts its hooks detached the same way.
- **What the key does not stop.** Every process Claude Code starts inherits the key, not
  only its hooks, so a process inside a run (a tool's shell, say) can send a request for
  its own run. It only ever gets the app's answer to its own request: each call is its
  `tool_use_id`, decided once, so a forged request can't get an allow for Claude Code's
  real call (a real call whose id was decided already is denied), and it can't reach
  another run, whose key it doesn't have and whose guard (or job) it isn't under.
- **rlxd's own rules come first**, before the app is looked for, and deny `by: "rlxd"`:
  the mount (`no_tools`, or a tool of a connector the mount doesn't name), the kind
  (`check`, `parse_instruction` and `widget_author` make no calls; `widget_refresh` and
  `watch` make read calls only), and the pinned call (`send_executor` and `watch`: the pinned tool with the pinned
  `input_sha256` only, and once: then every call is denied `pinned_call_used`, which
  `run.json` keeps across attempts and restarts).
- **A connectors run's calls are to tools its init listed.** A call reaches the app only
  when its tool's exact name is in the attempt's `system/init` tools, and the tool is
  one mounted server's; otherwise it is denied `by: "rlxd"`, a tool the init didn't list
  with the reason `tool_not_in_init`. A hook's call that reaches rlxd before rlxd has
  read the attempt's `system/init` (Claude Code prints it before any call, but the hook
  comes on its own connection) waits for it, up to 2 s, within the call's own
  `deadline_ms`, then is judged by what was read: still nothing is `tool_not_in_init`
  (#70). Each such wait is one `debug` line of rlxd's log, with when it started, how long
  it took, and how it ended (`taken`, `the try ended`, `a newer try started` or
  `capped`). A connector still connecting when the init is
  written has no tools in it, so its calls are denied: that is what 5.5's
  `needs_connectors` is for, since a run that names a connector there starts its first
  turn only once it is connected, so its tools are in the init. A tool's server is the
  one MCP server of the attempt's `system/init` whose name, as Claude Code writes it in
  tool names (each UTF-16 unit but a letter, a digit, `_` or `-` as `_`; for a
  `claude.ai ` connector, runs of `_` as one and none at the ends), begins the tool's
  name before a `__`. When none does, or more than one does (a local server named
  `claude_ai_Slack` or `claude_ai_Slack__x` beside the `claude.ai Slack` connector), the
  call is denied. A mount's `claude.ai ` connector is only a server whose init `source`
  is `claudeai`: a local, user, project or plugin server named exactly `claude.ai Slack`
  never passes as it.
- **Read-only** (hub #2718, ruled in #4436). A tool's hint is taken in one function,
  `hint_of`, which the kind rule reads (and the app-absent policy will):
  - its run's own `system/init` entry's `annotations.readOnlyHint`, `true` or `false`,
    when it carries one (`init`);
  - else the latest listing with no model turn (`mcp_status`) of the account the run's
    attempt ran on, never another's, for that exact tool of its one server (`listing`):
    `true`, or `null` when it lists the tool with no `readOnly` (`mcp_status` gives that
    for `readOnlyHint: false` and for no hint alike). The entry counts only while the
    run's own init lists that server, from the same source, with exactly the listing's
    tools; the listing's staleness rule is under Connectors. Listings are taken only by an
    rlxd with `connectors.no_turn`; with it off (release, until the owner's probe) there
    is none, and a listing another build kept is not taken;
  - else none: `null`.

  A tool more than one of the run's listed servers could own has no hint from any source.
  Anything but `true` is a write. A `connectors.call` run's own `mcp_status` is its
  account's freshest listing, so it decides alone: a tool it lists with no hint is a
  write, whatever an older listing said. Real Claude Code's init carries no annotations
  (spike #5's e2), so its hints are the listing's. That an init and `mcp_status` list a
  connected server's tools alike is an owner-run check; where they don't, the hint stays
  `null`.
- **Every other call goes to the app** as `run.tool_call {call_id, tool, input,
  input_sha256, deadline_ms}`, `input_sha256` being the SHA-256 of the input as RFC 8785
  canonical JSON. Only `run.decide {run_id, call_id, decision, reason, draft_id?, stop?}`
  from an app-role connection holding the gate answers it (any other gets `not_gate`);
  the first answer wins, a later one gets `already_decided`, one after the deadline
  `too_late`, one for a call the run never made `unknown_call`. `allow` lets the tool run;
  `deny` and `draft` are a deny to Claude Code, with the app's reason. `stop: true` on a
  deny also ends the run `run.needs_you {reason: "denied", call_id}`, which `run.resume`
  goes on with as a new attempt, gated as the first was. Each decision is published as
  `run.tool_decided {call_id, decision, by, reason}`, and `run.decide`'s reply says the
  decision taken (rlxd's deny, when it overrode an allow). Once the app stops a run, its
  other calls, waiting or to come, are denied by rlxd. Nothing a run writes (its text, a
  tool's result) decides a call.
- **No app, a lost app.** With no app connected, a call is denied `by: "unreachable"` at
  once, a read too, but for a `run_when: always` job's scheduled fire, its first attempt
  alone (the app-absent policy, #26, hub decision B; a resumed attempt's calls are
  `unreachable`, as any run's): after rlxd's own rules, its call is allowed `by: "rlxd"`,
  reason
  `app_absent_read`, only when its tool is in the job's `allowed_tools`, by its exact
  name, AND its read-only hint is `true` (`hint_of`, below); every other call is denied
  `by: "rlxd"`, reason `app_absent`, and kept as a pending candidate. Pre-approved and
  Auto write policies never apply then: nothing but a read goes out with no app. A call pending when the app leaves is held until its deadline, for
  the app to decide when it reconnects; then it is denied `by: "timeout"`. The hook's
  timeout in the run's settings is the deadline plus 10 s, so rlxd always answers first.
  A hook connection that ends before its call is decided (the hook killed, rlxd
  stopping) denies it `by: "rlxd"`, and a hook that can't reach rlxd denies.
- **The ledger**, `run.json`'s `calls` and `run.get`'s, holds each call, with the tool's
  `read_only_hint` as the gate took it (absent: `null`) and where from, `hint_from`
  (`init`, `listing`, or `none`; `app` is kept for app-supplied hints, which rlxd takes
  none of yet; a `connectors.call` denied before its Claude Code starts, on a `false` its
  account's connectors cache holds, says the read that gave it): `decided`, or `executing` for an allow, written and fsynced before the hook gets its answer, and an
  allow whose entry can't be written is a deny `by: "rlxd"` instead (a pinned call stays
  used); `ok` or `error` from the call's `tool_result`; `unknown` when the run ends, or
  rlxd restarts, with it still executing (it may have sent). A call still waiting as its
  run ends is denied `by: "rlxd"` first. The gate's writes of `run.json` keep the run's
  last state event in it, as every record write does.
- **Pending candidates** (#26, `crate::pending`). A call denied `app_absent` is kept,
  before its deny is written, through the runner's `PendingSink`: today a `FileSink`,
  `<home>/rlxd/pending-candidates/<run_id>/<candidate_id>.json` (folders 0700, files
  0600, written whole), each `{id, run_id, job_id, attempt, call_id, tool, input,
  input_sha256, space, decided_at}`. Its ledger entry holds `candidate: {id}`; `run.get`
  adds the drafted `input` for an app-role connection holding the gate alone, never for
  remote, tui or cli. The input is the user's own words: it is never in rlxd's log, an
  event (no `run.tool_call` is published with no app) or `run.json`. A candidate that
  can't be kept leaves the call denied all the same, and the log says so without its
  input. `space.erase` forgets the candidates of the runs it erases. When an app gate
  client connects, it takes the gate back: the next call of any run goes to it, a call
  held since the last app left is still its to answer (above), and the candidates stay
  for it to see. rlxd never carries a candidate out itself. The 0.10.2 sync wires the
  pending store (`pending.*`, task #18): `server.rs`, where the runner gets its sink,
  gives it a `BrainSink` that sends each candidate to the brain as
  `source.app_absent_denied` (a new source of docs/design/0.11.0-pending-api.md, kind
  `gate_call`, key `absent:<run_id>:<call_id>`, answered by the app alone), keeping the
  `FileSink` as its outbox until the brain has it.
- **Out of the gate:** PTYs (`pty.*`) are the user's own terminals, and are not gated.
- **Test builds** have `debug.pre_tool_use {run_id, attempt, key, stdin}`, a hook request
  from the connection's own process, and `debug.drop_hook_connections`, which ends every
  hook connection waiting on the gate. With `RLXD_TEST_HOOK` set, each run's settings name
  rlxd itself as the hook (the hidden `rlxd __test-hook pre-tool-use`, which asks
  `debug.pre_tool_use`); without it, they name the real rlxd-hook beside rlxd
  (`tests/hook_gate.rs`).
  `RLXD_TEST_FAIL_LEDGER=<space>` fails the ledger writes of that space's runs. A
  release build has none of these, nor their names.

## The scheduler

rlxapp's jobs (handoff 0.11.0, 2.3 and 7.6). The app owns their definitions and pushes
them by `job_id`; rlxd keeps a definition only to fire it, and records what each fire did.

- **Methods.** `job.put` creates or replaces a job, idempotently: `{job_id, type: "run",
  schedule, run, catch_up, enabled?, loud?, run_when?, allowed_tools?}`. `schedule` is `{"every_minutes": N}` or
  `{"cron": "*/15 * * * *", "tz": "Europe/London"}`. `run` is a `run.start` template
  without `run_id`, checked as `run.start` checks its params, so a template it would
  refuse is refused at `job.put`, with the same code. The job's own unknown fields are
  refused; the template's follow `run.start`'s rule, which ignores them. The same
  definition put again (the app pushes its jobs on each connect) changes nothing. A
  replace starts the schedule again from now only when its `schedule` changes or it is
  enabled again; otherwise it keeps where the schedule is, a fire it owes, and a missed
  fire waiting for an app. A replace keeps the job's record and whether it is paused. `job.list`, `job.delete`, `job.pause`, `job.resume`, and `job.run_now`, which
  fires the job now. `job.run_now` needs an app gate client (`app_absent` otherwise),
  for every job, a `run_when: always` one too (only a scheduled fire runs with no app
  watching, #4766);
  `paused` doesn't stop it, a live run of the job (`job_running`) or its rate limit
  (`rate_limited`, `detail.resets_at`) do. `job.list`'s `last_state` is the job's last run's state as the runner has it now.
- **When.** `every_minutes` fires on a grid from `job.put`, so a late fire never drifts
  it. Cron matches civil minutes in its IANA zone (jiff's bundled tz database, the same
  on every OS), each once: a time a DST gap skips fires once at the gap's end, and a time
  a fold repeats fires once, at its first occurrence.
- **The app-absent policy** (#26, hub decision B). `run_when` is `app_present`, the
  default, or `always`: such a job fires with no app gate client connected too, and rlxd
  decides its run's gated calls then (the tool-call gate's app-absent branch, below).
  `allowed_tools` names, by their exact names, the tools its run may call then, and only
  those whose read-only hint is `true`: at most 128, each beginning `mcp__`, none twice
  (`invalid_params` otherwise). Each run keeps the policy its fire had, in `run.json`.
  A job that runs with no app watching only ever does what the app set: from anything
  but an app-role connection holding the gate, `not_gate`, and nothing changes, for a
  `job.put` that adds a tool to any job's `allowed_tools`, or that changes a job that is,
  or becomes, `always` in any way (a new one too: its run template, its prompt, account,
  connectors, mount or space, its schedule, its tools, any field), and for `job.resume`
  of an `always` job. Narrowing is open to every client: removing tools, disabling it
  (`enabled: false`), `run_when` back to `app_present`, `job.pause`, `job.delete`, and
  putting it as it was. With no app gate client connected, only a scheduled fire starts
  or goes on with a run under the policy (#4766): `job.run_now` of any job, and
  `run.resume` of any run that carries a policy (after a restart too, whatever became of
  its job since), are `app_absent` from every role, remote included. With an app
  connected they work as ever, and the app decides each call; a `run_now` fire carries
  no policy, and a resumed attempt never runs under one, so if the app leaves, their
  calls are `unreachable`. `job.list` shows both fields. No setting turns the policy off: the jobs' fields are the
  policy.
- **Whether.** One function decides each fire, in this order: a paused job's due fire is
  skipped `paused`; with no app gate client connected, `app_absent` (2.3), unless the job
  is `run_when: always`; while the
  job's last run is queued or running, `overlap`; while a run of the job hit its rate
  limit (a `run.rate_limited` whose `status` isn't `allowed` or `allowed_warning`, until
  its `resets_at`, else 5 minutes; a warning holds nothing), `rate_limited`. A fire
  rlxd couldn't make on time (it was down, or the clock jumped) is one decision however
  many it passed: `catch_up: "once"` fires once, `"skip"` records `missed`. A fire missed
  while rlxd was down waits 10 s after rlxd starts for an app to connect, then is
  `app_absent`. Each `app_absent` skip is owed: when an app connects, `once` fires it
  once, and `skip` waits for the next time.
- **A fire** is a run of the template with a fresh `run_id`, the job's `job_id` on all
  its events, and the job's `loud`, which rlxd only echoes, on `job.fired` and on the
  run's `run.done` and `run.needs_you`. Events on topic `job`: `job.put`, `job.deleted`,
  `job.paused`, `job.resumed`, `job.fired {job_id, run_id, scheduled_for, fired_at,
  cause, loud}`, `job.skipped {job_id, scheduled_for, reason, code?, connector?, account?,
  resets_at?}` and `job.watch_result`. `job.fired`
  goes out once the run has started, so its first run events may come before it. A run
  that can't start is `job.skipped {reason: "start_failed", code}`, `code` being
  `run.start`'s refusal.
- **A routed fire** (task #15): a template with `connectors` (or `account`) routes as
  `run.start` does. Before a pass that may fire such a job, and before `job.run_now` of
  one, the scheduler reads the brain's usage, so the route never waits on the brain
  under the jobs' lock. A limited sole holder is `job.skipped {reason:
  "connector_account_limited", connector, account, resets_at?}` and starts no run; any
  other refusal is `start_failed` with its code.
- **Watch jobs** (`"type": "watch"`, with `connector`, `tool` and an object `input`) make
  one pinned call per tick, with no prompt of the job's; the tool must read as one of the
  connector's (`mcp__<connector as Claude Code writes it>__…`), else `invalid_params` at
  `job.put`. Every fire is a `watch` run with an rlxd-picked `run_id`, gated like any run
  (5.1): an app must be connected (else `app_absent`, as for any job) and must allow the
  call. With the capability `connectors.call`, each fire is a `connectors.call` run (the
  job's one call with no model turn, its `job_id` on its events, its allowed result
  `job.watch_result` as below); when that run finds no route (a Claude Code without
  `mcp_call_check_permissions_v1`), the scheduler makes the same fire again (the same
  `scheduled_for`, a second `job.fired`) by the fallback. Without the capability, the run
  is the fallback: Claude Code with rlxd's fixed prompt, "Call this
  tool once with exactly this input; do nothing else", as its appended system prompt (so
  its command line carries it) and as its message, which quotes the connector, the tool
  and the input as canonical JSON in a fence, as data, and nothing of the job's as text.
  Its mount is the connector, and its `pinned_call` is the tool and the input's RFC 8785
  SHA-256, so a connector's text can't steer the call, and a second call, even the
  identical one, is denied `pinned_call_used`. The allowed call's raw result is
  `job.watch_result {job_id, run_id, tool, input_sha256, content, is_error, truncated}`
  (`content` as `run.tool_result` carries it, up to 1 MiB): the app evaluates `match`
  itself, never on an error or a cut result. A denied call gives none, and so does a run
  job, even one whose template is a pinned `watch` run.
- **Once.** Before a fire's run starts, the job (its schedule moved past the fire) and a
  `starting` record of the fire, with its `run_id`, are written in one transaction. So
  a crash while the run starts never fires that time again: the next rlxd settles the
  fire as `job.fired` when the run was made, or `job.skipped start_failed
  (engine_restarted)` when it wasn't.
- **Storage.** `<home>/rlxd/rlxd.db`, SQLite (built in): one writer, WAL, `synchronous =
  FULL`, migrations numbered in `schema_migrations`. The folder is 0700 and the database,
  its `-wal` and its `-shm` 0600 on macOS and Linux (the templates hold prompts). One that
  can't be read (corrupt, or from a newer rlxd) is moved to `rlxd.db.unreadable-<time>`,
  logged, and reported in `status` (`jobs.db: "set_aside"`, `jobs.set_aside`), and a fresh
  one begun; it is never reset in place. Another failure to open it (busy, locked, no
  access) is tried three times, then the scheduler doesn't start (`jobs.db:
  "unavailable"`, and why) and the file is left as it is. Each job keeps its last 1000
  fire records.
- **Tests.** Test builds have a test clock: `RLXD_TEST_CLOCK=<RFC 3339>` starts the
  scheduler there, and `debug.clock_advance {seconds}` and `debug.clock_set {at}` move it,
  answering once every decision due by then is made (`tests/scheduler.rs`). A release
  build has neither. 7.6's Accept lines run on real one-minute schedules in
  `tests/scheduler_accept.rs`, `#[ignore]`d in the test job and run by rlxd.yml's
  `scheduler accept` job: `cargo test -p rlxd --test scheduler_accept -- --ignored`.

## `rlxd here`: what rlx.app asks a host before it connects

rlx.app runs `rlxd here --json --start` on a host over SSH, inside the authenticated
session, before it connects (the owner's remote brief, §3). One envelope answers: rlx's
and rlxd's versions, the protocol versions rlxd serves, whether it runs, where clients
connect and how they get in. With `--start`, an rlxd that is installed but not running is
started first.

**Why `rlxd here` and not `rlx here`:**

- rlxd is the program that serves the protocol, so the versions it reports are compiled
  into it, not looked up.
- It is one native binary, with nothing to resolve on `PATH` or in a virtualenv, so it
  runs as it is from a session that has read no profile, even `env -i`. A probe still
  takes about 0.4 s when rlx is installed: nearly all of it is `rlx --version`, run for
  `rlx.version`.
- `--start` is `rlxd serve --detach`, run by the same binary.
- Its answer is an rlxd-proto type, with its schema in `schemas/v1/` like every wire
  type.

rlx's own version is in the answer too (`rlx.version`), from `rlx --version`.

### Finding it with no profile

A non-login SSH session hasn't read the user's shell profile, so its `PATH` usually lacks
the folder rlx is installed in. Run rlxd by its absolute path, trying these folders in
order (`rlxd_client::install::dirs()` is the same list):

1. uv's tool bin folder, where `uv tool install` puts `rlx`: `$UV_TOOL_BIN_DIR`, else
   `$XDG_BIN_HOME`, else `$XDG_DATA_HOME/../bin`, else `~/.local/bin`. rlxd goes there
   too, beside rlx: it ships with 0.11.0's release binaries, which `rlx daemon install`
   (#21, PR #593) puts in place. The installer and `rlx upgrade` must put it there as
   well;
2. `~/.local/bin`, uv's default, in case a variable moved it only in the profile;
3. Homebrew's `/opt/homebrew/bin` and `/home/linuxbrew/.linuxbrew/bin`;
4. `/usr/local/bin`.

The command an app sends. ssh hands it to the user's login shell, which may be fish or
csh, so it runs under `sh -c`. It runs the first rlxd it finds. When there is none, it
looks for rlx in the same folders:

```sh
sh -c 'set -- "${UV_TOOL_BIN_DIR:-}" "${XDG_BIN_HOME:-}" "${XDG_DATA_HOME:+$XDG_DATA_HOME/../bin}" "$HOME/.local/bin" /opt/homebrew/bin /home/linuxbrew/.linuxbrew/bin /usr/local/bin; for d do if [ -n "$d" ] && [ -x "$d/rlxd" ]; then exec "$d/rlxd" here --json --start; fi; done; for d do if [ -n "$d" ] && [ -x "$d/rlx" ]; then "$d/rlx" --version; exit 5; fi; done; exit 127'
```

- **rlxd found:** its exit code and envelope, in the table below.
- **Exit 5: rlx, but no rlxd.** It is an rlx from before 0.11.0, or one whose rlxd was
  never installed, so it is case 2: "This rlx (vX) isn't supported. Upgrade rlx on the
  host." stdout is what `rlx --version` printed, `rlx 0.10.1`, so its last word is the vX.
- **Exit 127: neither.** rlx is not installed, case 4: "No active rlx instances found on
  <host>."

### Options and exit codes

| Option | |
|---|---|
| `--json` | Print the envelope. Without it, a description for a person, with the same exit code. |
| `--start` | Start rlxd if it is installed, not running, and supported. `data.started` says whether this call started it. |
| `--show-token` | Put the shared client token in `data.auth.token`. It is a secret. |
| `--protocols V` | The protocol versions the caller speaks: `1`, `1-3` or `1,2`. Default: the versions this rlxd speaks. |

| Exit | Case (brief §3) | Envelope |
|---|---|---|
| 0 | 1: rlxd runs and speaks one of the caller's protocol versions | `ok`, `running: true`, `supported: true` |
| 3 | 3: installed, not running (without `--start`) | `ok`, `running: false` |
| 4 | 2: unsupported. rlxd serves none of the caller's versions; `--start` starts nothing | `ok`, `supported: false` |
| 1 | the probe failed: an rlxd that holds its lock but takes no connections, a start that failed, or a home whose path is not UTF-8 | `ok: false` (`disconnected`, `start_failed`, …) |
| 2 | a usage error | none; the message is on stderr |
| 5 | 2: rlx with no rlxd. The command above says it, not rlxd | none; stdout is `rlx --version`'s line |
| 127 | 4: nothing installed. The command above, or the shell, says it | none |

**Exit 3 and 4 come with an `ok` envelope.** Everywhere else, `ok: true` means exit 0
(handoff 7.2, and `envelope.json`'s text). `rlxd here` is the one exception: its answer is
`ok` whenever the probe itself worked, and the exit code says which case it found. So
read `data.running` and `data.supported`, or the exit code, not `ok` alone. (`rlxd status`
also exits 3, with `ok: false` and `not_running`.)

### The answer

`data` is `schemas/v1/here-reply.json`:

```json
{"installed": true, "running": true, "started": false, "supported": true,
 "version": "0.11.0", "protocol_versions": [1], "pid": 4242,
 "socket": "/home/u/.aisquare/run/rlxd.sock", "home": "/home/u/.aisquare",
 "platform": "linux", "auth": {"token_file": "/home/u/.aisquare/rlxd/token"},
 "rlxd": {"version": "0.11.0", "path": "/home/u/.local/bin/rlxd", "protocol_versions": [1]},
 "rlx": {"installed": true, "version": "0.11.0", "path": "/home/u/.local/bin/rlx"}}
```

- **`version`, `protocol_versions`, `pid` and `socket`** are the running rlxd's, as it
  reported them, when it runs. Otherwise they are this rlxd's, which it serves once
  started, and there is no `pid`. A running rlxd that refuses this one's protocol is
  still `running`. Its versions come from its `incompatible_protocol` refusal, and its pid
  and version from the daemon registry when it is registered.
- **Paths** (`home`, `socket`, `auth.token_file`) are absolute, as the app can use them:
  a relative `RLX_HOME` is read from the directory the probe runs in. While rlxd's lock is
  free, it is not running, whatever sits at the socket's path, and `--start` replaces it.
- **`rlxd`** is the program that answered. It can differ from the running one after an
  upgrade that has not restarted it.
- **`socket`** is where to connect: the home's `run/rlxd.sock`, or its short socket in
  `/tmp/rlxd-<uid>/` for a deep home. Over SSH, the app forwards a direct-streamlocal
  channel to it ([Over SSH](#over-ssh-the-socket-through-a-direct-streamlocal-channel)).
- **`auth`**: `hello`'s `token` is the contents of `auth.token_file`, which the app reads
  inside the authenticated SSH session, or takes from `auth.token` with `--show-token`.
  The per-device gate credential (5.1) will be added here.
- **`platform`** is the OS as Rust names it (`std::env::consts::OS`): `macos`, `linux` or
  `windows` where rlxd ships, and another name, such as `freebsd`, elsewhere.
- **The protocol range.** This rlxd serves protocol version 1, and `hello`'s reply lists
  the same.

### The shared token over SSH

SSH user authentication is the boundary for the shared token (brief §5). Whoever can run
`rlxd here --show-token` as the host's user can already read `auth.token_file`, and the
exec channel is encrypted, so `--show-token` exposes nothing new. rlxd never writes the
token to its log or into an error. For the app:

- **Never log it.** Keep `data.auth.token` out of logs, error reports and crash dumps.
- **Fetch it again for each session.** Read it inside each authenticated SSH session and
  keep it in memory only. A shared token stored on a device can't be revoked for that
  device alone by `rlxd gate unpair`. Whether the app may store it is a decision the hub
  has not made yet, and until it does, the answer is no.

### The rlxd `--start` starts

It gets a `PATH` it can find Claude Code and rlx on: the session's own first, then this
rlxd's folder, the folders above and the system's (`/usr/bin`, `/bin`, `/usr/sbin`,
`/sbin`), each one only if it exists. It does not get the SSH session's own variables:
`SSH_AUTH_SOCK`, `SSH_CONNECTION`, `SSH_CLIENT`, `SSH_TTY` and `SSH_ORIGINAL_COMMAND` are
removed, so the Claude Code it runs can't use an agent the session forwarded. It runs in a
process group of its own with no terminal, so it outlives the SSH session, unless the
host's systemd-logind has `KillUserProcesses=yes` (no distribution's default), which ends
every process of a closed session. There, rlxd has to run as a user service instead
(`systemd-run --user`, with `loginctl enable-linger` so the user's services outlive the
session).

`.github/workflows/rlxd.yml`'s `ssh` job runs the probe through a real `ssh localhost`
on ubuntu, with the host key pinned and public-key auth only. It checks that each answer
matches the local one and that the started rlxd has no `SSH_*` variables. It also runs the
command above in all three of its cases: rlxd, rlx only (exit 5) and nothing (exit 127).

## Over SSH: the socket through a direct-streamlocal channel

rlx.app reaches a host's rlxd as VS Code Remote-SSH reaches its server: through the SSH
connection itself, on a direct-streamlocal channel to rlxd's socket (the owner's remote
brief, §3). Nothing listens on a TCP port, on the host or on the device.

1. Inside the authenticated session, run the probe: `rlxd here --json --start`, with
   `--show-token`, or read `auth.token_file` over the session. Its `socket` is the path to
   open the channel to, and the token is `hello`'s.
2. Open a direct-streamlocal channel to `socket`. sshd connects to the socket as the user
   who logged in, whom its 0600 mode admits. rlx.app's SSH client opens the channel
   itself. With OpenSSH, `ssh -N -L <local socket>:<socket> host` makes a local socket
   whose every connection is one such channel.
3. Speak the protocol on the channel as on the socket: `hello` with the token, then
   requests and event streams. From a shell, with OpenSSH:

   ```sh
   dir=$(mktemp -d)   # 0700: no one else can bind the forward's path first or read the token
   here=$(ssh host '<rlxd> here --json --start --show-token')
   (umask 077 && printf '%s' "$here" | jq -r .data.auth.token > "$dir/token")
   ssh -f -N -o ExitOnForwardFailure=yes \
     -L "$dir/rlxd.sock:$(printf '%s' "$here" | jq -r .data.socket)" host
   rlxd call --socket "$dir/rlxd.sock" --token-file "$dir/token" status
   rlxd events --socket "$dir/rlxd.sock" --token-file "$dir/token" --follow
   ```

   `<rlxd>` is rlxd's absolute path on the host ([Finding it with no
   profile](#finding-it-with-no-profile)). The forward's local socket goes in a folder
   only you may enter, so no other local user can take its path before ssh does.
   `ExitOnForwardFailure=yes` makes ssh exit rather than run on without the forward when
   it can't, and with it `-f` puts ssh in the background only once the forward is up, so
   the next command finds the socket. `--token-file` keeps the host's token out of the command line, which other
   local users can read (`ps`); `--token` works too, but shows it.

   `--socket` connects there instead of to the home's socket. It sends nothing of the
   local home's, and keeps nothing there:
   - the token must be given, with `--token-file` or `--token`: without either,
     `--socket` is a usage error (exit 2), and the home's token file is never read;
   - in a gate-dev-mode build, `--as-app` needs `--gate-credential-file <file>` (or
     `--gate-credential`), where the test client keeps its credential for the rlxd at
     `--socket`: the home's `test-gate-credential` is never sent there, nor that rlxd's
     credential kept here;
   - the socket must be a socket, not a link, that this user owns, as ssh makes it, and
     the process listening on it must run as this user, read from the connection
     itself (`getpeereid`, `SO_PEERCRED`): otherwise nothing is sent. A connection to
     the home's own socket is checked the same way;
   - when nothing listens there, the hint is the forward and `rlxd here --start` on
     the host, never this home's `rlxd serve`.

- **sshd must allow it,** as OpenSSH's defaults do. The channel needs local forwarding
  allowed twice: `AllowStreamLocalForwarding` `yes` or `local`, and
  `AllowTcpForwarding` `yes` or `local` with `PermitOpen any` (the default), because
  OpenSSH applies its local TCP forwarding permission to direct-streamlocal channels too
  (`session.c` disables all local forwarding for `AllowTcpForwarding no`, and
  `channel_connect_to_path` checks it). So a host hardened with `AllowTcpForwarding no`,
  a `PermitOpen` list, `AllowStreamLocalForwarding no` or `remote`, or
  `DisableForwarding yes` refuses the channel, and ssh says `open failed`. The narrowest
  setting that works is `AllowStreamLocalForwarding local` with `AllowTcpForwarding
  local`: no remote forwards of either kind, and no listening.
- **An rlxd that does not run** shows through the channel as a connection that closes
  before `hello`'s reply: sshd could not connect to the socket, and ssh says `connect
  failed`. Run `rlxd here --start` first, and again when a connection closes. An sshd
  that refuses socket forwarding closes the channel the same way. So when a connection
  through `--socket` closes without a whole reply to `hello`, `rlxd call` and `rlxd
  events` say `disconnected` (exit 1), with a hint naming both likely causes: the host's
  rlxd isn't running, or its sshd doesn't allow socket forwarding. A close after
  `hello`'s reply is rlxd's own, and a plain `disconnected` with no such hint. When
  nothing listens at `--socket` at all, as when the forward is down, it is
  `not_running` (exit 3), with a hint to check the forward.
- **A missing token.** With `--socket` or `--token-file`, a token file that can't be
  read is `unauthorized` (exit 1), from `rlxd call` and `rlxd events` alike, whatever
  runs in this home: each reads the token before it connects. Only the home's own token
  file, missing where no rlxd runs, reads as `not_running`.
- **The gate** checks a forwarded connection as it checks any other, on the short socket
  too: the token, then for the app role the credential and the peer. A forwarded
  connection's peer is sshd, not rlx's app, so outside gate dev mode it can neither pair
  nor be the gate, until SSH pairing (hub q1) gives SSH devices a credential of their own
  (see the gate's **SSH** note above). `rlxd call --socket … --as-app
  --gate-credential-file <file>` pairs with the rlxd at `--socket`, never with the local
  home's.
- **Windows hosts** are an open question for the hub (q2): rlxd serves a named pipe there,
  not a socket. This is built and checked for macOS and Linux hosts.

`.github/workflows/rlxd.yml`'s `ssh` job runs it on ubuntu through a real `ssh -N -L` to
localhost, for `~/.aisquare` and for a home too deep for its own socket. Its sshd is that
narrowest setting, `AllowStreamLocalForwarding local`, `AllowTcpForwarding local` and
`PermitListen none`, with no agent, X11 or tunnel forwarding, which `sshd -T` must show
in effect for the job's own connection (`-C user=…,host=localhost,addr=127.0.0.1`, so a
`Match` block counts). A remote (`-R`) forward of a Unix socket and of a TCP port must
each be refused. A second sshd with `AllowTcpForwarding no` must refuse the very `-L` to a
Unix socket that the first one serves, which shows the constraint above and fails if
OpenSSH ever drops it. The client side is a home with no rlxd and no token, and the
host's token goes in a 0600 file for `--token-file`. Through the forward:

- `--socket` with no token is a usage error;
- `status` must answer, naming the host's socket and home;
- the gate must refuse the unsigned test client: `--as-app` (with a credential file), a
  made-up credential and `gate.pair` each get `not_gate`, and nothing is paired or kept;
- an `rlxd events --since 0 --until daemon.stopping` stream must replay this rlxd's
  `daemon.started`, stay open through 60 quiet seconds, and take `daemon.stopping` live
  when rlxd stops over ssh;
- neither rlxd nor ssh may listen on TCP or UDP;
- once the forward is gone, the same call exits 3.

### Long homes: the short socket

A socket's path must fit `sockaddr_un`'s `sun_path`: 107 bytes on Linux and 103 on macOS
(`rlxd_client::SOCKET_PATH_MAX`). `rlxd_client::Home::socket` decides where it is, so
rlxd and every client agree, however each spells the home:

- the home's `run/rlxd.sock`, by its **canonical** path (links, `.` and `..` resolved;
  macOS's `/var` is `/private/var`), when that fits. rlxd binds it, and every client
  connects to it, by that path, so a home reached through a link, or as `/var` and
  `/private/var`, is one socket;
- else `/tmp/rlxd-<uid>/<hash>.sock`, about 40 bytes. `<hash>` is the first 16 hex
  digits of the SHA-256 of the home's canonical path, its bytes as they are, so two
  homes whose paths aren't UTF-8 never share one.

`status`'s `paths.socket` and `rlxd here`'s `socket` report the path in use, and rlxd's
log says why it uses the short one.

- **Why `/tmp`.** Every process of the user must name the same folder, whatever its
  environment holds: a desktop session, a non-login SSH session, `env -i`. `$TMPDIR`
  differs between them on macOS. logind removes `$XDG_RUNTIME_DIR` at the user's last
  logout, which an rlxd started over SSH outlives.
- **Only its user's.** `/tmp` is shared, so another user can make `/tmp/rlxd-<uid>/`
  first. rlxd makes the folder 0700, and refuses to start when that path is not a folder
  (a link included), is another user's, or has any mode wider than 0700. It never
  changes a folder it finds into shape: while it was wider, another user could have left
  entries in it. The error names the folder; remove it once no rlxd uses it, and rlxd
  makes it again. A client sends the token only to a socket its user owns, in a folder
  its user owns that no one else may enter. Otherwise it fails before it sends anything
  (`ConnectError::NotOurs`).
- **A sticky `/tmp`.** rlxd and its clients check the folder, then use it by path. That
  is safe because `/tmp` is root's with the sticky bit set, so no other user can rename
  or replace our folder in between. Both check that it is, and refuse otherwise. rlxd
  also looks at the folder again after it binds, and refuses one that changed.
- **Replacing a socket.** A socket rlxd finds at its path is replaced only when nothing
  listens on it, such as one left by an rlxd that was killed. One that still takes a
  connection is someone else's, and rlxd refuses to start rather than take it over.
- **A stop** removes the socket only if it is still the one this rlxd made, and leaves
  the folder, which other homes' sockets may share.

## Building and checking

`rust-toolchain.toml` pins the toolchain. rustup reads it from the directory cargo
runs in, so run cargo from here:

```sh
cd rlxd
cargo fmt --all --check
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace --locked   # also builds a release rlxd (tests/release_build.rs)
cargo build --release
cargo run -p rlxd-proto --bin gen-schemas -- --check
cargo deny check            # licences and advisories (deny.toml)
```

The gate's peer checks sign or build helpers with a test identity, or install them where
a test points the table (`RLXD_TEST_GATE_INSTALL`; on Linux `RLXD_TEST_FORCE_PIN` for an
older kernel's pin; on macOS `RLXD_TEST_NO_CSOPS` for a macOS without `csops_audittoken`),
which only the `gate-test-requirement` feature lets rlxd accept,
so they are their own runs. Each test compiles to nothing on another OS. The Linux
other-uid and root-owned package checks and the Windows signed tests need `sudo -n` or an
administrator: they skip with a note elsewhere, and `RLXD_GATE_PEER_REQUIRED=1` (CI)
makes them fail instead. `tests/release_build.rs` pairs an unsigned app with a release
build (on macOS in `/Applications/rlx.app`, in CI only, when none is there), and builds
rlxd once more with a test signer, in `target/signer-set`, to see it refuse one.

```sh
cargo test -p rlxd --features gate-test-requirement --test gate_peer_macos \
  --test gate_peer_linux --test gate_peer_windows
cargo test --release -p rlxd --test gate_peer_macos_release   # a release build's peer check
```

Every `cargo test` builds rlxd with the dev-only cargo features `debug-methods` and
`gate-dev-mode`, through rlxd's dev-dependency on itself, so the tests can start it with
`--gate-dev-mode`; nothing else is needed. To run such an rlxd by hand, as the test
client of the handoff's checks or an unsigned app build wants, build it with the
feature, and check that its version says so:

```sh
cargo build -p rlxd --features gate-dev-mode
target/debug/rlxd --version   # rlxd <version> (dev: gate-dev-mode)
target/debug/rlxd serve --detach --gate-dev-mode
```

A plain `cargo build` or `cargo build --release` has no dev mode: `--gate-dev-mode`
is then a usage error, and `tests/release_build.rs` checks a release build for it.

Two tests cross into Python's side of the daemon registry (4.1):
`crates/rlxd/tests/registry_interop.rs` (Python's `core.daemons` holds a record that
rlxd must read as live) and `../tests/test_daemon_registry.py` (Python reads the real
rlxd). They skip unless `RLXD_INTEROP_REQUIRED` or `RLXD_BIN` is set. With either set
they need `uv`, and the pytest needs `RLXD_BIN` to name a built rlxd:

```sh
RLXD_INTEROP_REQUIRED=1 cargo test --workspace --locked
cd .. && RLXD_BIN=rlxd/target/release/rlxd uv run --extra dev pytest tests/test_daemon_registry.py -q
```

`.github/workflows/rlxd.yml` runs all of these on ubuntu, macOS and Windows, with
`RLXD_INTEROP_REQUIRED=1`, so a missing uv or rlxd fails there. It runs for any PR
that touches `rlxd/`, `pyproject.toml`, the workflow, or the registry's Python side
(`src/aisquare/core/{daemons,registry,locking}.py`, `tests/test_daemon_registry.py`),
for every push to `main` or `rc/**`, and by hand.

`tests/stress-here.sh [RUNS]`, which CI does not run, runs `cargo test -p rlxd --test
here` RUNS times (30 by default), each within a time limit, and fails if a run fails,
hangs, or leaves an rlxd running. It builds and tests, so on a shared machine run it
through the memory gate: `rlx fleet gate -- tests/stress-here.sh 30`.

## One version number

rlxd's version is rlx's. `[workspace.package] version` in `Cargo.toml` must equal
`version` in the repo's `pyproject.toml`, and every crate takes the workspace's.
`crates/rlxd/tests/version.rs` fails when they differ. A release bumps three files
together:

1. `pyproject.toml`'s `version`;
2. `rlxd/Cargo.toml`'s `[workspace.package] version`;
3. `rlxd/Cargo.lock`, by running `cargo update --workspace` in `rlxd/`. Every CI step
   runs with `--locked`, so a stale lock fails.

`.github/workflows/rlxd.yml` also runs for a PR that changes only `pyproject.toml`, so
a bump on one side alone fails before it merges.

## Release archives

rlxd ships with rlx releases (handoff 0.11.0, 1.2). `.github/workflows/rlxd-release.yml`
builds `rlxd` and `rlxd-hook` for five targets and packs each flat
(`../scripts/rlxd_archive.py`): `rlxd-<target>.tar.gz` for aarch64 and x86_64 macOS
and Linux (glibc), `rlxd-x86_64-pc-windows-msvc.zip` with the `.exe`s, and
`rlxd-SHA256SUMS` over them, which `shasum -a 256 -c` reads. The Linux binaries are
built in Ubuntu 22.04, so they run on glibc 2.35 or newer (Ubuntu 22.04, Debian 12 and
later), and CI runs them there before packing them.

- **Every head.** rlxd.yml calls it, so each run uploads the artifact `rlxd-archives`,
  and installs it with `rlx daemon install` on ubuntu, macOS and Windows.
- **A release.** Publishing GitHub Release `vX.Y.Z` attaches the five archives and the
  sums to it. The tag must be `v` + `pyproject.toml`'s version.
- **By hand.** `gh workflow run rlxd.yml --ref vX.Y.Z -f release_tag=vX.Y.Z` does a
  dry run of that attach: every check, then the `gh release upload` it would run, printed.
  Add `-f dry_run=false` to attach for real. It runs on the tag only: any other `--ref` is
  refused (`ref_not_tag`), and so is a tag that has moved since (`tag_moved`), so what is
  attached is always built from the tag. After a failed release run, re-run its failed
  jobs instead: that run is the tag's.
- **No test or dev features.** The build names its cargo features (`RELEASE_FEATURES`,
  none) with `--no-default-features`, never `--all-features`, and refuses a list naming
  a test or dev one. Gate dev mode is a cargo feature releases never enable (#24), and
  `package` fails if any binary's `--version` carries its marker, `(dev: …)`, or is
  anything but `<binary> <version>`.
- **Signing.** None yet: notarization and Authenticode are an owner step, wired in at
  the marked step of the build job.

`rlx daemon install` (`../src/aisquare/services/rlxd_install.py`) fetches
`rlxd-SHA256SUMS` and this machine's archive for `rlx --version` from
`https://github.com/AISquare-Studio/rlx/releases/download/v<version>/`, or from
`$AISQUARE_RELEASES_URL/v<version>/` when that is set, which must be `https://`, or
`http://` to this machine (127.0.0.1, ::1, localhost) for a test server. A redirect is
followed only while it stays `https`. It checks the sha256 before it writes anything,
then installs both binaries into `uv tool dir --bin`, beside `rlx`: both or neither, so
`rlxd` and `rlxd-hook` are never from different versions. On Windows a running `rlxd.exe`
is renamed aside, and the next install removes it.

## Licence

MIT, as rlx is (`../LICENSE`).

Parts of `crates/rlxd` are ported from tmux 3.8 and stay under tmux's ISC licence, so
the crate's licence is `MIT AND ISC`:

- `src/vt/` (its grid, screen writes, input parser, UTF-8 handling, hyperlinks and
  `capture-pane`'s loop: grid.c, grid-view.c, screen.c, screen-write.c, input.c,
  utf8.c, utf8-combined.c, hyperlinks.c and cmd-capture-pane.c);
- `src/pty/keys.rs` (key names, the bytes for keys, and `paste-buffer -p`:
  key-string.c, input-keys.c, cmd-send-keys.c and cmd-paste-buffer.c).

Each of those files starts with the copyright lines and the permission notice of the
tmux files it comes from.

Every rlxd binary carries those notices too: `THIRD_PARTY_NOTICES` here holds tmux's
copyright and permission notice for each file ported from it, rlxd embeds it when it is
built, and `rlxd licenses` prints it. The release archives hold just `rlxd` and
`rlxd-hook`, so the notice travels inside the binary.
