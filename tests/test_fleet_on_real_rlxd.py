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
from tests.real_rlxd import RLX_CONFIG, Rlxd, _rlxd, rlx_program, rlxd  # noqa: F401 - by name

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


@pytest.fixture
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
