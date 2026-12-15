# fake-watch

A stand-in for `rlx`, as rlxd runs it for the fleet watcher (#105): `rlx fleet watch
--under-rlxd`. It also answers `rlx brain --stdio` as a brain that says a good hello (brain
protocol 2) and waits for its stdin to close, since one `RLXD_RLX_BIN` names both. `watch`
is the POSIX shell script; `watch.cmd` runs `watch.ps1`, the same for Windows.

It writes what it saw under `$RLX_HOME`:

- `fake-watch.starts`: a line per start, its pid, the `RLXD_WATCH_PARENT` rlxd gave it, and
  its arguments (on Windows the pid is PowerShell's, not the `cmd` rlxd started);
- `fake-watch.heard`: each line rlxd wrote on its stdin (the topics wanted);
- `fake-watch.order`: `ended <pid>` as its stdin ends, rlxd's way of ending it.

What it does, the test decides with files in `$RLX_HOME`:

- `fake-watch.queue`: lines to write on its stdout, said as soon as the file is there (a test
  writes it under another name and renames it into place). Each is said once.
- `fake-watch-dies`: it exits 1 as it starts, a crash loop rlxd restarts with backoff.
- `fake-watch-protocol`: the watcher protocol its hello names, instead of 1.
- `fake-watch.early`: lines it writes before its hello, at each start.
