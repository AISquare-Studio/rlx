"""A named home's rlx, started by the OS, lands where the home runs (RB1 of 0.10.2).

Two paths start rlx outside its own process tree, with an environment the OS makes: the tray's
*Open rlx* on macOS (a ``.command`` that ``open`` hands the terminal app, whose window starts
from the login session and the person's shell profile) and the login item (launchd's plist,
systemd's unit, which also serve ``rlx service start`` once the item is there). Each carries the
variables that decide which tmux server, which accounts and which Codex home rlx uses
(``core.spawn.place_env_vars``), each only when set. Before, both carried the home alone: a
named home's TUI opened on the default home's tmux server, and took ``~/.claude`` as its
account.

Here, in the test's own sandbox home and with stand-ins: the service hands the tray the names,
the tray writes the ``.command``, and ``/bin/sh`` runs it as Terminal would, under a profile of
its own, into a stand-in rlx that records what it sees; the plist's program is run with the
plist's variables alone, as launchd runs it. No real ``open``, ``launchctl`` or tray. The
default home's file and item are byte for byte rc's (6dc1d720), and a catalog with any one
variable dropped is caught.
"""

from __future__ import annotations

import json
import os
import plistlib
import shlex
import stat
import sys
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from aisquare.core import claude_accounts as core
from aisquare.core import codex_accounts, paths, selfcli, spawn
from aisquare.core.tmux import TmuxServer
from aisquare.services import service_login, service_tray, tray
from aisquare.services.service_tray import TrayPart
from tests.conftest import LoginOs
from tests.test_tray_imports import _imported_by

PLACE = spawn.place_env_vars()
"""The catalog as the code reads it, before any test drops a name from it."""

POSIX_ONLY = pytest.mark.skipif(
    sys.platform == "win32", reason="a .command and a LaunchAgent are run by /bin/sh and launchd"
)

RLX = ["/Users/u/.local/share/uv/tools/aisquare-cli/bin/python", "-m", "aisquare"]

# What rc 6dc1d720 wrote for the default home, captured from its code: the item for
# `/Users/u/.local/bin/rlx`, PATH /opt/homebrew/bin:/usr/bin, and the .command for RLX.
RC_PLIST = (
    b'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"'
    b' "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n<plist version="1.0">\n<dict>\n'
    b"\t<key>AbandonProcessGroup</key>\n\t<true/>\n\t<key>EnvironmentVariables</key>\n\t<dict>\n"
    b"\t\t<key>PATH</key>\n\t\t<string>/opt/homebrew/bin:/usr/bin</string>\n\t</dict>\n"
    b"\t<key>KeepAlive</key>\n\t<dict>\n\t\t<key>SuccessfulExit</key>\n\t\t<false/>\n\t</dict>\n"
    b"\t<key>Label</key>\n\t<string>studio.aisquare.rlx.service</string>\n"
    b"\t<key>LimitLoadToSessionType</key>\n\t<string>Aqua</string>\n"
    b"\t<key>ProcessType</key>\n\t<string>Background</string>\n"
    b"\t<key>ProgramArguments</key>\n\t<array>\n\t\t<string>/Users/u/.local/bin/rlx</string>\n"
    b"\t\t<string>service</string>\n\t\t<string>run</string>\n\t\t<string>--at-login</string>\n"
    b"\t</array>\n\t<key>RunAtLoad</key>\n\t<true/>\n\t<key>StandardErrorPath</key>\n"
    b"\t<string>/Users/u/Library/Logs/rlx/studio.aisquare.rlx.service.log</string>\n"
    b"</dict>\n</plist>\n"
)
RC_UNIT = (
    "[Unit]\nDescription=rlx service: Remote, the usage reads and the fleet's nudges with no rlx "
    "window open\nDocumentation=https://github.com/AISquare-Studio/rlx/blob/main/docs/service.md"
    "\n\n[Service]\nType=simple\nExecStart=/Users/u/.local/bin/rlx service run --at-login\n"
    "Environment=PATH=/opt/homebrew/bin:/usr/bin\nRestart=on-failure\nRestartSec=5\n"
    "KillMode=process\n\n[Install]\nWantedBy=default.target\n"
)
RC_COMMAND = f"#!/bin/sh\nexec {shlex.join(RLX)}\n"

SANDBOX = {
    "TMUX_TMPDIR": "/Users/u/rlx try/tmux",
    "CLAUDE_CONFIG_DIR": "/Users/u/rlx try/claude's",
    "CLAUDE_CODE_TMPDIR": "/Users/u/rlx try/claude-tmp",
    "CODEX_HOME": "/Users/u/rlx try/codex",
    "CLAUDE_SECURESTORAGE_CONFIG_DIR": "/Users/u/rlx try/keychain",
}
"""A named home's own places, as a launcher like ~/rlx-try sets them: spaces and a quote, so
the quoting is read back, not assumed."""
PROFILE = {
    "TMUX_TMPDIR": "/profile/tmux",
    "CLAUDE_CONFIG_DIR": "/profile/claude",
    "CODEX_HOME": "/profile/codex",
    "CLAUDE_SECURESTORAGE_CONFIG_DIR": "/profile/keychain",
    "AISQUARE_PLAIN_CODEX_HOME": "/profile/plain-codex",
}
"""What the person's shell profile sets in a new Terminal window: the default home's."""


@pytest.fixture(autouse=True)
def no_place_of_the_runners(monkeypatch: pytest.MonkeyPatch) -> None:
    """None of the catalog from the suite's own environment (its private ``TMUX_TMPDIR``): each
    test sets what it means."""
    for name in PLACE:
        monkeypatch.delenv(name, raising=False)


def _missing(seen: Mapping[str, str], wanted: Mapping[str, str]) -> list[str]:
    """Each variable of ``wanted`` that ``seen`` does not hold as it was given."""
    return [name for name, value in wanted.items() if seen.get(name) != value]


def _drop(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The mutant: the catalog without ``name``."""
    kept = tuple(one for one in PLACE if one != name)
    monkeypatch.setattr(spawn, "place_env_vars", lambda: kept)


def _recorder(path: Path) -> Path:
    """A stand-in rlx at ``path``: it writes the environment it was started with, as JSON, to
    ``<path>.seen.json``, and does nothing else."""
    code = "import json, os, sys; json.dump(dict(os.environ), open(sys.argv[1], 'w'))"
    seen = path.with_name(path.name + ".seen.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    python = shlex.quote(sys.executable)
    path.write_text(
        f"#!/bin/sh\nexec {python} -I -c {shlex.quote(code)} {shlex.quote(str(seen))}\n"
    )
    path.chmod(0o700)
    return seen


def _run(argv: list[str], env: Mapping[str, str], seen: Path) -> dict[str, str]:
    import subprocess

    done = subprocess.run(argv, env=dict(env), capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    found: dict[str, str] = json.loads(seen.read_text())
    return found


# --- the catalog, read off the code ---------------------------------------------------------------


def test_the_catalog_holds_every_variable_that_moves_the_server_or_an_account(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each name is one the code reads to decide a place: shown by moving it."""
    assert {
        "TMUX_TMPDIR",
        "CLAUDE_CONFIG_DIR",
        "CLAUDE_SECURESTORAGE_CONFIG_DIR",
        "CODEX_HOME",
    } <= (set(PLACE)), "the contract's floor"

    if hasattr(os, "getuid"):  # tmux's socket folder: which server `-L asq` reaches
        before = TmuxServer(socket="asq").socket_path()
        monkeypatch.setenv(spawn.TMUX_DIR_ENV, "/elsewhere")
        assert TmuxServer(socket="asq").socket_path() != before
    assert spawn.TMUX_DIR_ENV in PLACE

    for agent in core.account_agents():  # each agent's plain account, and a launch's copies
        accounts = core.kind(agent)
        before_dir = core.default_account(agent=agent).config_dir
        monkeypatch.setenv(accounts.home_env, "/elsewhere/home")
        assert core.default_account(agent=agent).config_dir != before_dir, agent
        monkeypatch.delenv(accounts.home_env)
        for name in (accounts.home_env, *accounts.extra_env, *accounts.plain_vars.values()):
            assert name in PLACE, (agent, name)
    assert codex_accounts.HOME_VAR in PLACE

    plain = core.default_account()  # the Keychain item Claude Code keeps its login in
    before_item = core.keychain_service(plain, {})
    moved = {core.SECURE_STORAGE_VAR: "/elsewhere/keychain"}
    assert core.keychain_service(plain, moved) != before_item
    pinned = {**moved, core.KEYCHAIN_PIN_VAR: "/elsewhere/keychain"}
    assert core.keychain_service(plain, pinned) == before_item, "rlx's pin is a slot's, not ours"
    assert {core.SECURE_STORAGE_VAR, core.KEYCHAIN_PIN_VAR} <= set(PLACE)


def test_on_linux_the_terminal_is_the_trays_child_and_keeps_them() -> None:
    """No file there: the terminal is started with the tray's environment, less only the
    tracing identity (``core.spawn.untraced_env``)."""
    every = {name: f"/kept/{name}" for name in PLACE}
    assert _missing(spawn.untraced_env(every), every) == []


# --- the tray's Open rlx --------------------------------------------------------------------------


class Backend:
    def __init__(self) -> None:
        self.shown: list[tray.Tray] = []

    def run(self, shown: tray.Tray) -> int:
        self.shown.append(shown)
        return 0


def _open_from_the_service(
    folder: Path, monkeypatch: pytest.MonkeyPatch, rlx: list[str]
) -> tuple[str, Path]:
    """The whole chain in this process: the service's part starts the tray (argv recorded),
    the tray's ``main`` is given that argv, and its *Open rlx* writes the ``.command``. The
    ``open`` it would run, and the file."""
    started: list[list[str]] = []

    class Child:
        pid = 4242

        def poll(self) -> int | None:
            return None

    def spawner(argv: Any, env: Any = None) -> Any:
        started.append(list(argv))
        return Child()

    part = TrayPart(
        why_not=lambda _session: None,
        spawn=spawner,
        agents=list,
        settings=lambda: (True, "backslash", "default", ""),
    )
    part.tick_part()
    (argv,) = started
    tray_args = argv[argv.index(service_tray.TRAY_MODULE) + 1 :]
    # Run here, the tray's parent is this process's: the service it was handed, as a child's is.
    tray_args[tray_args.index("--service-pid") + 1] = str(os.getppid())
    backend = Backend()
    monkeypatch.setattr(tray, "backend_for", lambda platform=None: backend)
    assert tray.main(tray_args) == 0
    (shown,) = backend.shown
    opened: list[list[str]] = []
    monkeypatch.setattr(tray, "_spawn_terminal", lambda argv: opened.append(list(argv)))
    monkeypatch.setattr(selfcli, "argv_for", lambda args: [*rlx, *args])
    folder.mkdir(parents=True, exist_ok=True)
    shown.platform, shown.folder = "darwin", folder
    shown.act(tray.OPEN)
    assert shown.error is None, shown.error
    (how,) = opened
    assert how[0] == "open"
    script = Path(how[-1])
    assert script.parent == folder
    return script.read_text(encoding="utf-8"), script


def test_the_command_file_sets_each_variable_set_and_unsets_the_rest() -> None:
    env = {"RLX_HOME": "/Users/u/rlx try", "PATH": "/x", **SANDBOX}
    text = tray.command_script(RLX, env, PLACE)

    for name, value in SANDBOX.items():
        assert f"export {name}={shlex.quote(value)}\n" in text, name
    absent = [name for name in PLACE if name not in SANDBOX]
    assert f"unset {' '.join(absent)}\n" in text, text
    assert text.startswith("#!/bin/sh\nexport RLX_HOME='/Users/u/rlx try'\n")
    assert text.endswith(f"exec {shlex.join(RLX)}\n")
    assert "PATH" not in text, "the window's PATH is the person's own"


def test_a_name_that_is_no_variable_is_never_written() -> None:
    env = {"TMUX_TMPDIR": "/t", "X; rm -rf ~": "1", "RLX_HOME": "/h"}
    text = tray.command_script(RLX, env, ["TMUX_TMPDIR", "X; rm -rf ~", "RLX_HOME"])
    assert text == f"#!/bin/sh\nexport RLX_HOME=/h\nexport TMUX_TMPDIR=/t\nexec {shlex.join(RLX)}\n"


@POSIX_ONLY
def test_open_rlx_lands_the_new_rlx_on_this_homes_server_and_accounts(
    tray_seams: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The service (a named home's, run from its launcher) hands the tray the names; Terminal's
    profile sets the default home's places; the rlx the file starts sees the service's, and
    nothing of the profile's the service runs without."""
    standin = tmp_path / "bin" / "rlx"
    seen = _recorder(standin)
    home = tmp_path / "rlx try"
    monkeypatch.setenv("RLX_HOME", str(home))
    for name, value in SANDBOX.items():
        monkeypatch.setenv(name, value)

    text, script = _open_from_the_service(tmp_path / "service", monkeypatch, [str(standin)])

    assert stat.S_IMODE(script.stat().st_mode) == 0o700
    terminal = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), **PROFILE}
    found = _run(["/bin/sh", str(script)], terminal, seen)
    assert _missing(found, {"RLX_HOME": str(home), **SANDBOX}) == [], text
    assert "AISQUARE_PLAIN_CODEX_HOME" not in found, "the profile's, which the service had not"


@POSIX_ONLY
def test_open_rlx_from_a_service_on_a_slot_keeps_its_plain_copies(
    tray_seams: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A service started from an agent's pane on a managed slot: every variable of the catalog
    travels as the service holds it, the plain copies and the pin among them, so the new rlx
    reads the same plain account the service does."""
    standin = tmp_path / "bin" / "rlx"
    seen = _recorder(standin)
    every = {name: f"/service/{name.lower()}" for name in PLACE}
    for name, value in every.items():
        monkeypatch.setenv(name, value)

    _text, script = _open_from_the_service(tmp_path / "service", monkeypatch, [str(standin)])

    found = _run(["/bin/sh", str(script)], {"PATH": "/usr/bin:/bin", **PROFILE}, seen)
    assert _missing(found, every) == []


@POSIX_ONLY
@pytest.mark.parametrize("dropped", PLACE)
def test_a_tray_handed_one_name_less_is_caught(
    dropped: str, tray_seams: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mutant: the catalog without one name, so the service never hands it to the tray. The
    check the tests above make names exactly that one."""
    standin = tmp_path / "bin" / "rlx"
    seen = _recorder(standin)
    every = {name: f"/service/{name.lower()}" for name in PLACE}
    for name, value in every.items():
        monkeypatch.setenv(name, value)
    _drop(dropped, monkeypatch)

    _text, script = _open_from_the_service(tmp_path / "service", monkeypatch, [str(standin)])

    found = _run(["/bin/sh", str(script)], {"PATH": "/usr/bin:/bin", **PROFILE}, seen)
    assert _missing(found, every) == [dropped]


def test_the_default_homes_command_file_is_rcs() -> None:
    """None of the catalog set: rc's file, byte for byte, with the names handed or not."""
    assert tray.command_script(RLX, {"PATH": "/usr/bin"}, PLACE) == RC_COMMAND
    assert tray.command_script(RLX, {"PATH": "/usr/bin"}) == RC_COMMAND
    named = {"PATH": "/usr/bin", "AISQUARE_HOME": "/Users/u/.rlx"}
    rc_named = f"#!/bin/sh\nexport AISQUARE_HOME=/Users/u/.rlx\nexec {shlex.join(RLX)}\n"
    assert tray.command_script(RLX, named, PLACE) == rc_named


def test_the_tray_process_loads_no_adapter_to_know_the_names() -> None:
    """Why the service hands them over: read off the adapters, they cost the tray's process
    about 23 MB (25 to 48 MB measured, pydantic among them), for a menu that is idle."""
    loaded = _imported_by("import aisquare.services.tray_process")
    assert "aisquare.services.tray" in loaded, "the premise: the tray's own module"
    assert "aisquare.core.agent_adapters" not in loaded
    assert "aisquare.core.agent_adapters" in _imported_by(
        "from aisquare.core import spawn; spawn.place_env_vars()"
    ), "the control: reading the names does load them"


def test_the_tray_process_takes_the_names_from_its_command_line(
    tray_seams: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = Backend()
    monkeypatch.setattr(tray, "backend_for", lambda platform=None: backend)
    assert tray.main(["--carry", "TMUX_TMPDIR,CODEX_HOME"]) == 0
    assert tray.main([]) == 0, "a tray started by a service from before has none: rc's file"
    assert [shown.carry for shown in backend.shown] == [("TMUX_TMPDIR", "CODEX_HOME"), ()]


# --- the login item -------------------------------------------------------------------------------


@pytest.fixture
def named(no_real_login_item: LoginOs, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A named home (the suite's own), its places set as its launcher sets them."""
    home = paths.aisquare_home()
    monkeypatch.setattr(service_login, "_named_home", lambda: home)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    for name, value in SANDBOX.items():
        monkeypatch.setenv(name, value)
    return home


def _launchd(agent: Mapping[str, Any], seen: Path) -> dict[str, str]:
    """The plist's program run as launchd runs it: its arguments, its variables and no more."""
    return _run(list(agent["ProgramArguments"]), agent["EnvironmentVariables"], seen)


def _plist_agent() -> dict[str, Any]:
    found: dict[str, Any] = plistlib.loads(service_login.item_body("launchd"))
    return found


def test_a_named_homes_item_carries_its_places(named: Path) -> None:
    agent = _plist_agent()

    homes = {name: os.environ[name] for name in tray.HOME_VARS if os.environ.get(name)}
    assert homes, "the suite's home is a named one"
    assert agent["EnvironmentVariables"] == {"PATH": "/usr/bin:/bin", **homes, **SANDBOX}
    unit = service_login.item_body("systemd").decode()
    assert 'Environment="TMUX_TMPDIR=/Users/u/rlx try/tmux"\n' in unit, unit
    assert 'Environment="CLAUDE_CONFIG_DIR=/Users/u/rlx try/claude\'s"\n' in unit, unit
    assert 'Environment="CODEX_HOME=/Users/u/rlx try/codex"\n' in unit, unit


@POSIX_ONLY
def test_the_service_launchd_starts_sees_them(
    named: Path, no_real_login_item: LoginOs, tmp_path: Path
) -> None:
    seen = _recorder(service_login.entry_point())

    found = _launchd(_plist_agent(), seen)

    assert _missing(found, SANDBOX) == []


@POSIX_ONLY
@pytest.mark.parametrize("dropped", list(SANDBOX))
def test_an_item_written_one_name_less_is_caught(
    dropped: str, named: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mutant: the catalog without one name. The service launchd starts misses that one."""
    seen = _recorder(service_login.entry_point())
    _drop(dropped, monkeypatch)

    found = _launchd(_plist_agent(), seen)

    assert _missing(found, SANDBOX) == [dropped]


def test_from_an_agents_pane_on_a_slot_the_item_carries_the_plain_account(
    named: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``rlx service install`` or a refresh run in a pane on one of the home's slots: the item
    names the shell's own account, never the slot, and keeps no copy; a pinned slot's Keychain
    folder is the slot's, never the item's. It reads the same whoever writes it."""
    from_the_shell = _plist_agent()["EnvironmentVariables"]
    slot = core.create_account()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(slot.config_dir))
    monkeypatch.setenv("CLAUDE_CODE_TMPDIR", str(slot.tmp_dir))
    monkeypatch.setenv("AISQUARE_PLAIN_CLAUDE_CONFIG_DIR", SANDBOX["CLAUDE_CONFIG_DIR"])
    monkeypatch.setenv("AISQUARE_PLAIN_CLAUDE_CODE_TMPDIR", SANDBOX["CLAUDE_CODE_TMPDIR"])
    monkeypatch.setenv("CLAUDE_SECURESTORAGE_CONFIG_DIR", "/old/place")
    monkeypatch.setenv("AISQUARE_KEYCHAIN_PIN", "/old/place")

    in_the_pane = _plist_agent()["EnvironmentVariables"]

    assert in_the_pane["CLAUDE_CONFIG_DIR"] == SANDBOX["CLAUDE_CONFIG_DIR"], "the shell's own"

    without_the_keychain = {
        name: value for name, value in from_the_shell.items() if name != core.SECURE_STORAGE_VAR
    }
    assert in_the_pane == without_the_keychain


@pytest.mark.parametrize("how", ["launchd", "systemd"])
def test_the_default_homes_item_is_rcs(
    how: service_login.How, no_real_login_item: LoginOs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With every place set in the shell that writes it, the default home's item is rc's, byte
    for byte: PATH alone, whichever shell wrote it."""
    monkeypatch.setattr(service_login, "_named_home", lambda: None)
    monkeypatch.setattr(
        service_login, "entry_point", lambda: PurePosixPath("/Users/u/.local/bin/rlx")
    )
    agents = PurePosixPath("/Users/u/Library/LaunchAgents")
    monkeypatch.setattr(service_login, "launch_agents_dir", lambda: agents)
    monkeypatch.setenv("PATH", "/opt/homebrew/bin:/usr/bin")
    for name in PLACE:
        monkeypatch.setenv(name, f"/somewhere/{name}")

    rc = RC_PLIST if how == "launchd" else RC_UNIT.encode()
    assert service_login.item_body(how) == rc
    for name in PLACE:
        monkeypatch.delenv(name)
    assert service_login.item_body(how) == rc


# --- the places are the home's: a refresh from a shell without them keeps them (RB1b) ------------


class _Running:
    pid = 4242
    version = "0.10.2"


def _bare_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    """A shell that names the home by its variable alone (the tester's m1 on #89)."""
    for name in PLACE:
        monkeypatch.delenv(name, raising=False)


def _refresh_by(path: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """``rlx service start``, the upgrade's ``rlx service refresh``, or ``rlx init``'s step."""
    from typer.testing import CliRunner

    from aisquare.cli.app import app
    from aisquare.services import service_host

    if path == "init":
        service_login.register_by_default()
        return
    if path == "start":
        monkeypatch.setattr(service_host, "running_service", lambda **_: _Running())
        monkeypatch.setattr(service_host, "start_service", lambda **_: _Running())
    ran = CliRunner().invoke(app, ["service", path])
    assert ran.exit_code == 0, ran.output


def _item_places(how: service_login.How) -> dict[str, str]:
    body = service_login.item_path(how).read_bytes()
    if how == "launchd":
        env: dict[str, str] = plistlib.loads(body)["EnvironmentVariables"]
        return {name: value for name, value in env.items() if name in PLACE}
    return service_login._places_in(how, body)


@pytest.mark.parametrize("mutant", [None, "forgets-what-it-holds"])
@pytest.mark.parametrize("path", ["start", "refresh", "init"])
@pytest.mark.parametrize("how", ["launchd", "systemd"])
def test_a_refresh_from_a_shell_without_the_places_keeps_them(
    how: service_login.How,
    path: str,
    mutant: str | None,
    named: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Installed from the home's own environment, then started, upgraded (its ``service
    refresh``) or ``init``-ed from a shell that names the home alone: the item keeps where the
    home runs. A refresh that forgets what the item holds (rc's) is caught."""
    if how == "systemd":
        monkeypatch.setattr(service_login, "_platform", lambda: "linux")
        monkeypatch.setattr(service_login, "_systemd_runs", lambda: True)
    service_login.register_at_login()
    assert _item_places(how) == SANDBOX, "the premise: installed with them"
    _bare_shell(monkeypatch)
    monkeypatch.setenv("PATH", "/opt/new/bin:/usr/bin")
    if mutant is not None:
        monkeypatch.setattr(service_login, "_places_in", lambda _how, _body: {})

    _refresh_by(path, monkeypatch)

    assert (_item_places(how) == SANDBOX) is (mutant is None), _item_places(how)
    if how == "launchd":  # and the refresh did happen: the new PATH is the shell's
        agent = plistlib.loads(service_login.item_path(how).read_bytes())
        assert agent["EnvironmentVariables"]["PATH"] == "/opt/new/bin:/usr/bin"


@POSIX_ONLY
def test_after_a_bare_refresh_the_service_launchd_starts_lands_on_the_home(
    named: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _recorder(service_login.entry_point())
    service_login.register_at_login()
    _bare_shell(monkeypatch)

    assert service_login.refresh_the_item() is False, "nothing of the item changed"
    monkeypatch.setenv("PATH", "/opt/new/bin:/usr/bin")
    assert service_login.refresh_the_item() is True

    on_disk = plistlib.loads(service_login.item_path("launchd").read_bytes())
    assert _missing(_launchd(on_disk, seen), SANDBOX) == []


CLAUDE_GROUP = ("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_TMPDIR", "CLAUDE_SECURESTORAGE_CONFIG_DIR")


def _per_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    """The mutant: each place kept or taken on its own (round 1's merge)."""
    monkeypatch.setattr(
        service_login, "_place_groups", lambda: [(name,) for name in spawn.place_env_vars()]
    )


A_NEW_ACCOUNT = (
    {"CLAUDE_CONFIG_DIR": "/Users/u/rlx try/claude-2"},
    {
        **{k: v for k, v in SANDBOX.items() if k not in CLAUDE_GROUP},
        "CLAUDE_CONFIG_DIR": "/Users/u/rlx try/claude-2",
    },
)
"""A new account: Claude Code's whole set is the shell's, and the old account's Keychain and
scratch folders go with the old config folder; tmux and Codex are kept."""
A_NEW_TMUX_FOLDER = (
    {"TMUX_TMPDIR": "/Users/u/rlx try/tmux-2"},
    {**SANDBOX, "TMUX_TMPDIR": "/Users/u/rlx try/tmux-2"},
)
"""A new tmux folder alone: every account is kept whole."""


@pytest.mark.parametrize(
    ("case", "mutant"),
    [(A_NEW_ACCOUNT, None), (A_NEW_ACCOUNT, "per-variable"), (A_NEW_TMUX_FOLDER, None)],
    ids=["a-new-claude-account", "a-new-claude-account-per-variable", "a-new-tmux-folder"],
)
def test_a_refresh_takes_the_shells_places_a_set_at_a_time(
    case: tuple[dict[str, str], dict[str, str]],
    mutant: str | None,
    named: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reviewer's MINOR on #96: a shell that names a new Claude Code account alone kept
    the old account's CLAUDE_SECURESTORAGE_CONFIG_DIR beside it, and the service at login keyed
    the old folder's Keychain item. A merge per variable (round 1's) is caught."""
    sets, wanted = case
    service_login.register_at_login()
    _bare_shell(monkeypatch)
    for name, value in sets.items():
        monkeypatch.setenv(name, value)
    if mutant is not None:
        _per_variable(monkeypatch)

    assert service_login.refresh_the_item() is True

    found = _item_places("launchd")
    assert (found == wanted) is (mutant is None), found


def test_every_place_the_item_carries_is_in_one_group() -> None:
    """What ``place_env`` can give the item (every place but a launch's copies and rlx's pin)
    falls in exactly one of the groups a refresh keeps or takes whole."""
    every = {name: f"/elsewhere/{name.lower()}" for name in PLACE}
    carried = set(service_login.place_env(every))
    grouped = [name for group in service_login._place_groups() for name in group]
    assert sorted(grouped) == sorted(set(grouped)), "a place in two groups"
    assert set(grouped) == carried, (sorted(grouped), sorted(carried))


def test_an_install_records_this_shells_places_and_says_which_it_no_longer_sets(
    named: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """How one is cleared: an explicit install records the shell it runs in, and says so (no
    command named: App settings shows the same note)."""
    service_login.register_at_login()
    monkeypatch.delenv("CODEX_HOME")
    monkeypatch.delenv("TMUX_TMPDIR")

    done = service_login.register_at_login()

    assert _item_places("launchd") == {
        name: value for name, value in SANDBOX.items() if name not in ("CODEX_HOME", "TMUX_TMPDIR")
    }
    assert (
        "the login item no longer sets TMUX_TMPDIR, CODEX_HOME: this rlx was started without them"
        in done.notes
    ), done.notes


def test_the_default_homes_refresh_keeps_nothing_but_path(
    no_real_login_item: LoginOs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An item of the default home's that holds places (written by hand, or by another build)
    is refreshed to PATH alone, as rc's is: the default home records none."""
    monkeypatch.setattr(service_login, "_named_home", lambda: None)
    monkeypatch.setenv("PATH", "/usr/bin")
    item = service_login.item_path("launchd")
    item.parent.mkdir(parents=True, exist_ok=True)
    agent = plistlib.loads(service_login.item_body("launchd"))
    agent["EnvironmentVariables"] = {"PATH": "/usr/bin", **SANDBOX}
    item.write_bytes(plistlib.dumps(agent))

    assert service_login.refresh_the_item() is True

    assert plistlib.loads(item.read_bytes())["EnvironmentVariables"] == {"PATH": "/usr/bin"}
