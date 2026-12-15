"""#88 against the real rlxd (``RLXD_BIN``): the fleet's host for an agent on rlxd
(``services.rlxd_host``) drives a real PTY, and the rlxd a spawn starts serves rlx's own home.

They skip where ``RLXD_BIN`` is unset, as tests/real_rlxd.py's do; tests/test_daemon_registry.py
imports them, so rlxd.yml's interop step runs them with the rlxd it built.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from aisquare.services import fleet as fleet_service
from aisquare.services import rlxd_host, upgrade_daemons
from tests.real_rlxd import (  # noqa: F401 - the fixture, by name
    RLX_CONFIG,
    Rlxd,
    _rlxd,
    gives_the_real_rlxd,
    rlx_program,
    rlxd,
)

#: A program that prints the variable rlx.app attributes an agent's writes by, from itself
#: and from a child of its own, then echoes each line it reads: an agent and its stdio MCP
#: server, as far as acceptance 5 of #88 asks.
AGENT = (
    "import os, subprocess, sys\n"
    "print('agent=' + os.environ.get('AISQUARE_FLEET_AGENT', '-'), flush=True)\n"
    "subprocess.run([sys.executable, '-c', "
    "\"import os; print('child=' + os.environ.get('AISQUARE_FLEET_AGENT', '-'), flush=True)\"])\n"
    "for line in sys.stdin:\n"
    "    print('echo:' + line.strip(), flush=True)\n"
)


def _until(what: str, holds: Callable[[], bool], timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while not holds():
        assert time.monotonic() < deadline, f"never: {what}"
        time.sleep(0.05)


def _asked_here(monkeypatch: pytest.MonkeyPatch, binary: Path) -> None:
    """rlx's rlxd command line is ``binary`` (the one ``RLXD_BIN`` names): the rlxd installed
    beside rlx, which rlxd_host asks."""
    monkeypatch.setattr(
        upgrade_daemons,
        "find_rlxd",
        lambda timeout=upgrade_daemons.RLXD_CALL_TIMEOUT_SECONDS: upgrade_daemons.Rlxd(
            (str(binary),), timeout
        ),
    )
    monkeypatch.setattr(upgrade_daemons, "installed_rlxd", lambda: binary)


def test_an_agent_on_real_rlxd_is_spawned_read_typed_into_and_killed(
    rlxd: Rlxd,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rlxd.start()
    _asked_here(monkeypatch, rlxd.binary)
    host = fleet_service.server_for(fleet_service.RLXD_SOCKET)
    assert isinstance(host, rlxd_host.RlxdHost)
    window = host.spawn_window(
        rlxd_host.SESSION,
        name="coder-1",
        cwd=Path(tempfile.gettempdir()),
        command=[sys.executable, "-c", AGENT],
        env={"AISQUARE_FLEET_AGENT": "agt_real"},
        width=80,
        height=24,
    )
    pty_id = window.pane_id
    assert len(pty_id) == 32

    def screen() -> str:
        return "\n".join(host.screen_text(pty_id))

    _until("its process and its child carry the agent's id", lambda: "child=agt_real" in screen())
    assert "agent=agt_real" in screen()
    every, times = host.every_window()
    [listed] = [w for w in every[rlxd_host.SESSION] if w.pane_id == pty_id]
    assert (listed.name, listed.dead) == ("coder-1", False)
    assert pty_id in times, "pty.list says when it last printed"
    facts = host.pane_facts(pty_id)
    assert facts is not None and (facts.width, facts.height, facts.dead) == (80, 24, False)

    host.paste(pty_id, "hello")
    host.send_keys(pty_id, "Enter")
    _until("what was typed reached it", lambda: "echo:hello" in screen())
    assert any("echo:hello" in line for line in host.capture(pty_id).lines)

    host.kill_window(pty_id)

    def ended() -> bool:
        now = host.pane_facts(pty_id)  # rlxd forgets a killed PTY: gone, as a killed tmux pane
        return now is None or now.dead

    _until("it ended", ended)
    assert all(w.pane_id != pty_id or w.dead for w in host.every_window()[0].get("rlxd", []))
    host.kill_window(pty_id)  # killed again: as tmux's kill of a window it no longer holds


#: A program that counts each ``x`` it is typed until a ``y``, then says how many: the whole
#: of a long text, and none of it twice.
COUNTS = (
    "import sys, termios, tty\n"
    "tty.setraw(sys.stdin.fileno())\n"
    "print('ready', flush=True)\n"
    "total, over = 0, False\n"
    "while not over:\n"
    "    got = sys.stdin.buffer.read1(65536)\n"
    "    total, over = total + got.count(b'x'), b'y' in got\n"
    "print('had:%d.' % total, flush=True)\n"
    "sys.stdin.buffer.read1(1)\n"
)


@pytest.mark.skipif(sys.platform == "win32", reason="a raw terminal, by termios")
def test_a_text_longer_than_one_argument_reaches_the_agent_whole(
    rlxd: Rlxd,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review 1 of #88, 6a: more than Linux lets one argument hold (128 KiB), typed whole."""
    rlxd.start()
    _asked_here(monkeypatch, rlxd.binary)
    host = fleet_service.server_for(fleet_service.RLXD_SOCKET)
    pty_id = host.spawn_window(
        rlxd_host.SESSION,
        name="coder-1",
        cwd=Path(tempfile.gettempdir()),
        command=[sys.executable, "-c", COUNTS],
        width=80,
        height=24,
    ).pane_id

    def screen() -> str:
        return "\n".join(host.screen_text(pty_id))

    _until("it reads raw", lambda: "ready" in screen())
    size = 300_000
    assert size > rlxd_host.WRITE_BYTES, "more than one piece"
    host.send_literal(pty_id, "x" * size + "y")
    _until("its end came", lambda: "had:" in screen(), 60)
    assert f"had:{size}." in screen()
    host.kill_window(pty_id)


def test_the_cleanup_leaves_a_real_rlxd_with_a_live_pty_and_stops_an_empty_one(
    rlxd: Rlxd,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review 1 of #88, 1: rlxd decides it, in one step (``stop_if_idle``). A PTY started after
    it agreed is refused with ``stopping`` or ``not_running``: the two a spawn goes on after."""
    rlxd.start()
    _asked_here(monkeypatch, rlxd.binary)
    host = fleet_service.server_for(fleet_service.RLXD_SOCKET)
    window = host.spawn_window(
        rlxd_host.SESSION,
        name="coder-1",
        cwd=Path(tempfile.gettempdir()),
        command=[sys.executable, "-c", AGENT],
        width=80,
        height=24,
    )
    assert rlxd_host.wind_down() == (False, "rlxd holds 1 live PTY")
    assert rlxd_host.why_kept() == "rlxd holds 1 live PTY", "the same words `fleet ls` says"
    assert rlxd_host.rlxd_running() and host.pane_facts(window.pane_id) is not None

    host.kill_window(window.pane_id)
    _until("its PTY ended", lambda: not host.live_panes_or_raise())
    assert rlxd_host.wind_down() == (True, None)
    with pytest.raises(rlxd_host.RlxdUnreachable) as refused:
        host.spawn_window(
            rlxd_host.SESSION,
            name="coder-2",
            cwd=Path(tempfile.gettempdir()),
            command=[sys.executable, "-c", AGENT],
            width=80,
            height=24,
        )
    assert refused.value.code in (rlxd_host.STOPPING, rlxd_host.NOT_RUNNING), refused.value
    _until("it is gone", lambda: host.server_absent())
    assert rlxd_host.wind_down() == (False, None), "none runs: nothing to say"


def test_a_quit_ends_the_terminals_it_named_on_real_rlxd_and_never_another(
    rlxd: Rlxd,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#101, on rlxd's own answers: a quit that named one of two stops nothing, one that named
    both ends them and rlxd, and the rlxd left by a plain stop's look runs on."""
    from aisquare.services import service_host, service_rlxd

    rlxd.start()
    _asked_here(monkeypatch, rlxd.binary)
    mine = upgrade_daemons.Rlxd((str(rlxd.binary),))
    monkeypatch.setattr(service_rlxd, "find", lambda timeout=0.0: mine)
    host = fleet_service.server_for(fleet_service.RLXD_SOCKET)
    here = {"cwd": Path(tempfile.gettempdir()), "width": 80, "height": 24}
    command = [sys.executable, "-c", AGENT]
    one, two = (
        host.spawn_window(rlxd_host.SESSION, name=name, command=command, **here).pane_id  # type: ignore[arg-type]
        for name in ("coder-1", "coder-2")
    )
    assert {each.id for each in service_rlxd.live_in(mine)} == {one, two}
    assert service_rlxd.stop_unless_held(mine) == "rlxd holds 2 live PTYs"

    with pytest.raises(service_host.NotNamed, match="the terminal coder-2 runs in rlx too"):
        service_host.stop_the_service(force=True, named=[one])
    assert len(service_rlxd.live_in(mine)) == 2, "nothing was ended"

    stopped = service_host.stop_the_service(force=True, named=[one, two])
    assert stopped.rlxd_runs is False
    assert set(stopped.ended) == {"the terminal coder-1", "the terminal coder-2"}
    assert mine.daemon_status() is None


@pytest.fixture
@gives_the_real_rlxd
def three_homes(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Path, Path]]:
    """A short temp HOME holding ``~/.rlx`` and ``~/.aisquare``, and a third home rlx reads
    through ``RLX_HOME``: (HOME, the third home)."""
    binary = _rlxd()
    user = Path(tempfile.mkdtemp(prefix="h3-"))
    for name in (".rlx", ".aisquare"):
        (user / name).mkdir()
        (user / name / "config.toml").write_text(RLX_CONFIG, encoding="utf-8")
    third = user / "r"
    third.mkdir()
    (third / "config.toml").write_text(RLX_CONFIG, encoding="utf-8")
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(user))
    monkeypatch.setenv("RLX_HOME", str(third))
    monkeypatch.delenv("AISQUARE_HOME", raising=False)
    monkeypatch.setenv("RLXD_CLAUDE_BIN", str(third / "no-claude"))
    monkeypatch.setenv("RLXD_RLX_BIN", rlx_program())
    _asked_here(monkeypatch, binary)
    try:
        yield user, third
    finally:
        with contextlib.suppress(upgrade_daemons.RlxdError):
            upgrade_daemons.Rlxd((str(binary),)).stop()
        shutil.rmtree(user, ignore_errors=True)


def test_the_rlxd_a_spawn_starts_serves_rlxs_own_home(three_homes: tuple[Path, Path]) -> None:
    """#88's home rule (#74): rlx names its home to the rlxd it starts (``rlxd_env``), so with
    ``~/.rlx`` and ``~/.aisquare`` both there and ``RLX_HOME`` naming a third, rlxd serves the
    third. Its status names it; no socket appears in the other two."""
    user, third = three_homes
    assert not rlxd_host.rlxd_running()
    rlxd_host.ensure_running(hint="(not used)")  # what `fleet spawn` does on rlxd
    status = rlxd_host.status_or_none()
    assert status is not None
    paths = status["paths"]
    assert Path(paths["home"]).resolve() == third.resolve()
    if sys.platform != "win32":
        assert Path(paths["socket"]).resolve().is_relative_to(third.resolve())
    for other in (user / ".rlx", user / ".aisquare"):
        found = [p for p in other.rglob("*") if p.is_socket() or p.name.endswith(".sock")]
        assert found == [], f"a socket in {other}: {found}"
    assert os.environ["RLX_HOME"] == str(third)
