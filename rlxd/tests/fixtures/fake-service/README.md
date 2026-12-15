# fake-service

Stand-ins for `rlx`, as rlxd runs it for the rlx service (#19, SP1): `rlx service run
--under-rlxd`, the child, and the tray process the child asks rlxd to start. Each also
answers `rlx brain --stdio` as a brain that says a good hello (brain protocol 2) and waits
for its stdin to close, since one `RLXD_RLX_BIN` names both.

POSIX shell scripts only: native Windows runs no rlx service in this release, and its
check starts none. Each writes what it saw under `$RLX_HOME`:

- `fake-service.starts`: a line per child start, its pid and the `RLXD_SERVICE_PARENT`
  rlxd gave it;
- `fake-service.heard`: each line rlxd wrote on its stdin;
- `fake-service.order`: `service <pid>` as the child's stdin ends, and `tray <pid>` as the
  tray's does, in the order they came.

| Scenario | What it is |
|---|---|
| `runs` | Says its hello and start at login (`{"autostart": {"choice": true, "registered": true}}`), asks for the `tray` below when `$RLX_HOME/fake-service-wants-tray` exists, writes down what it hears, and exits 0 when its stdin closes, as the real child does |
| `dies` | Exits 1 as it starts: a crash loop, which rlxd restarts with backoff |
| `ends` | Says its hello, then `{"ended": "asked to quit"}`, and exits 0: rlxd does not start it again until asked |
| `ends-slowly` | As `ends`, but exits a second after: rlxd reads why as it comes, not only once the child has ended |
| `autostart` | rlx as `rlxd autostart` and `autostart.refresh` run it: `--json service install --no-linger` and `uninstall` keep the choice in `$RLX_HOME/fake-autostart.choice`, `--json service reconcile` says it back, every command noted in `$RLX_HOME/fake-autostart.calls`; an install fails, with rlx's own words, while `$RLX_HOME/fake-autostart-fails` exists |
| `tray` | The tray process: writes its pid to `$RLX_HOME/fake-tray.pid`, and exits when its stdin, rlxd's lifeline, closes, or at a SIGTERM to its group, noting its end either way |
