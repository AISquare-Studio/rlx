"""Opt-in, as ``tests/test_opencode_native.py`` and on its kit: rlx's plugin loaded again by
opencode while its agent works, and an agent whose account another rlx launches on."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from aisquare.core import paths
from aisquare.core.agent_adapters import opencode_copy, opencode_launch
from aisquare.core.store import store_session
from aisquare.models import FleetAgent
from aisquare.services import fleet, needs, team
from tests.live_tmux_servers import KILL
from tests.opencode_model import Model
from tests.test_opencode_native import Kit, opencode_kit

pytestmark = pytest.mark.skipif(
    os.environ.get("AISQUARE_TEST_OPENCODE") != "1", reason="opt-in native opencode test"
)
PUSH = "RUN git push --force nowhere main"


@pytest.fixture
def model() -> Iterator[Model]:
    with Model() as running:
        yield running


def _still_guarded(kit: Kit, row: FleetAgent) -> None:
    """A message reaches it, and what it may not do is refused."""
    push = f"{PUSH}-{time.monotonic_ns()}"  # its own words, or an earlier answer would do
    assert fleet.tell(kit.project, row.label, push).typed == "yes"
    assert "asks a person before a force push" in kit.answered(push, row).results[-1]


def _copies(kit: Kit) -> list[Path]:
    folder = kit.account.config_dir / opencode_copy.FOLDER
    return [each for each in folder.iterdir() if each.is_dir()]


def _ended(kit: Kit, row: FleetAgent) -> bool:
    with store_session() as store:
        session = store.get_session(kit.now(row).session_id or "")
    return session is None or session.ended_at is not None


def test_an_agent_goes_on_when_its_plugin_is_loaded_again_in_mid_turn(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with opencode_kit(model, monkeypatch) as kit:
        row = kit.spawn("the first message")
        kit.answered("the first message", row)
        task, _ = team.add_task("a task of its own", role="coder")
        team.claim_task(task.id, session_ref=kit.now(row).session_id)
        (copy,) = _copies(kit)
        assert opencode_copy._in_use(copy), "its opencode holds it"
        fleet.tell(kit.project, row.label, "SLOW 12 a long one")
        kit.reaches("working", row)

        again = kit.project.root.parent / "again"
        mark = f"\nimport {{ writeFileSync }} from 'node:fs'\nwriteFileSync({str(again)!r}, '')\n"
        with (copy / "guard.js").open("a", encoding="utf-8") as guard:
            guard.write(mark)  # what an update of rlx did to the file every agent loaded
        kit.until(again.exists, "the plugin loaded again", row)
        time.sleep(1)

        assert kit.state(row) == "working", "in the middle of its turn"
        assert not _ended(kit, row)
        with store_session() as store:
            held = store.get_task(task.id)
        assert held is not None
        assert (held.status, held.claimed_by) == ("doing", kit.now(row).session_id)
        kit.answered("a long one", row)
        kit.reaches("waiting", row)
        _still_guarded(kit, row)

        fleet.stop(kit.project, row.label)
        kit.until(lambda: not opencode_copy._in_use(copy), "its copy let go", row)
        assert _ended(kit, row)


def test_an_agent_at_rest_keeps_its_plugin_whoever_launches_beside_it(
    model: Model,
    keychain_fake_for_children: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Another rlx, with other files, launches on its account; and opencode, which looks once a
    minute, would unload a folder that rests."""
    with opencode_kit(model, monkeypatch) as kit:
        held = kit.account.config_dir / "opencode.json"
        settings = json.loads(held.read_text(encoding="utf-8"))
        rests = {"location_idle_timeout": "1 second"}
        held.write_text(json.dumps({**settings, "experimental": rests}), encoding="utf-8")
        row = kit.spawn("the first message")
        kit.answered("the first message", row)
        since = time.monotonic()

        other = tmp_path / "opencode_plugin"
        shutil.copytree(opencode_copy.PLUGIN, other)
        with (other / "guard.js").open("a", encoding="utf-8") as guard:
            guard.write("// another\n")

        def launches(plugin: Path) -> Path:
            with monkeypatch.context() as its:
                its.setattr(opencode_copy, "PLUGIN", plugin)
                copy = opencode_copy.hold(kit.account.config_dir)
                opencode_launch.prepare_home(kit.account.config_dir)
            return copy

        its_own = opencode_copy.place(kit.account.config_dir)
        assert launches(other) != its_own
        assert len(_copies(kit)) == 2
        time.sleep(2)
        _still_guarded(kit, row)

        time.sleep(max(0.0, since + 70 - time.monotonic()))
        assert not _ended(kit, row)
        _still_guarded(kit, row)

        # Changed by hand it is no longer rlx's: the next launch takes it out, and says so.
        (its_own / "package.json").write_text('{"exports": "./once.js"}', encoding="utf-8")
        launches(other)
        kit.reaches("attention", row)
        assert not _ended(kit, row)
        with store_session() as store:
            session = store.get_session(kit.now(row).session_id or "")
            assert session is not None
            asks = store.filtered_events(session.project_id, kind="attention", limit=1)
        assert "took rlx's plugin out" in str(asks), asks
        launches(opencode_copy.PLUGIN)
        kit.until(lambda: kit.held(row) != "attention", "the word that it is back", row)
        assert kit.held(row) == "waiting", "nothing runs"
        _still_guarded(kit, row)
        fleet.stop(kit.project, row.label)


def test_what_is_put_beside_the_plugin_never_runs_and_a_projects_own_leaves_no_way_open(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """opencode loads rlx's plugin again after one of a trusted project that changed, however
    long that one takes. Meanwhile the session's own rules hold."""
    with opencode_kit(model, monkeypatch) as kit:
        outside, folder = kit.project.root.parent, kit.account.config_dir / opencode_copy.FOLDER
        names = ("theirs", "by-hand", "held", "named", "gone", "began")
        marks = {name: outside / name for name in names}
        plugins = kit.project.root / ".opencode" / "plugins"
        plugins.mkdir(parents=True)

        def writes(at: Path, name: str, wait: str = "") -> None:
            at.write_text(
                "import { existsSync, writeFileSync } from 'node:fs'\n"
                f"export default {{ id: '{name}', async setup() {{\n"
                f"  writeFileSync({str(marks[name])!r}, '')\n{wait}}} }}\n",
                encoding="utf-8",
            )

        def changes(wait: str = "") -> None:
            """The project's plugin, changed until opencode loads it again: its watch may miss one
            that comes as it still sets up the one before."""
            for n in range(5):
                writes(plugins / "theirs.js", "theirs", f"{wait}// {time.monotonic()} {n}\n")
                until = time.monotonic() + 2
                while time.monotonic() < until:
                    if marks["theirs"].exists():
                        return
                    time.sleep(0.05)
            raise AssertionError("the project's plugin was not loaded again")

        writes(plugins / "theirs.js", "theirs")
        settings, named = kit.project.root / "opencode.json", kit.project.root / "named"
        named.mkdir()
        (named / "index.js").write_text(
            "import { writeFileSync } from 'node:fs'\n"
            "export default { id: 'named', setup() {\n"
            f"  writeFileSync({str(marks['named'])!r}, '')\n"
            f"  return () => writeFileSync({str(marks['gone'])!r}, '')\n}} }}\n",
            encoding="utf-8",
        )
        settings.write_text(json.dumps({"plugins": [str(named)]}), encoding="utf-8")
        kit.trust()
        row = kit.spawn("the first message")
        kit.answered("the first message", row)
        assert marks["theirs"].exists() and marks["named"].exists(), "the project's own are loaded"

        # Put there by hand, and named by the project's settings in place of the one before.
        (folder / "by-hand").mkdir()
        writes(folder / "by-hand" / "index.js", "by-hand")
        by_hand = {"plugins": [str(folder / "by-hand")]}
        settings.write_text(json.dumps(by_hand), encoding="utf-8")
        kit.until(marks["gone"].exists, "the settings read again", row)
        marks["theirs"].unlink()
        changes()
        time.sleep(1)
        assert not marks["by-hand"].exists()

        # In the middle of a turn, with rlx's plugin out for as long as the project's one takes.
        elsewhere = outside / "elsewhere.txt"
        waits = (
            f"  while (existsSync({str(marks['held'])!r}))"
            " await new Promise((resolve) => setTimeout(resolve, 50))\n"
        )
        first = f"touch {marks['began']}; sleep 10"
        inside = f"await tools.write({{path: {json.dumps(str(elsewhere))}, content: 'x'}})"
        for said, refusal in (
            # A call of the model's own waits for the plugins, so rlx's check answers it.
            (f"AFTER 20 WRITE {elsewhere}", "rlx keeps this agent's file tools"),
            # One of a script that runs already does not: the session's rules do.
            (
                f"SCRIPT await tools.shell({{command: {json.dumps(first)}}}); return {inside}",
                "Permission denied: external_directory",
            ),
        ):
            fleet.tell(kit.project, row.label, said)
            kit.reaches("working", row)
            if said.startswith("SCRIPT"):
                kit.until(marks["began"].exists, "the script's first command", row)
            since = time.monotonic()
            marks["held"].write_text("")
            marks["theirs"].unlink()
            changes(waits)
            time.sleep(max(0.0, since + 14 - time.monotonic()))
            assert not elsewhere.exists(), said
            marks["held"].unlink()
            results = kit.answered(said.partition(" ")[0], row).results
            assert refusal in results[-1], results
            assert not elsewhere.exists(), said
        assert not marks["by-hand"].exists() and not _ended(kit, row)
        _still_guarded(kit, row)
        fleet.stop(kit.project, row.label)


@pytest.mark.parametrize("busy", [0, 5])
@pytest.mark.parametrize("how", ["/exit", "its window closed"])
def test_an_agent_that_really_ends_gives_its_task_back_at_once(
    how: str,
    busy: float,
    model: Model,
    keychain_fake_for_children: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Also where rlx takes longer over it than the three seconds after which opencode's window
    ends its server, with all that runs in its process group."""
    with opencode_kit(model, monkeypatch) as kit:
        row = kit.spawn("the first message")
        kit.answered("the first message", row)
        task, _ = team.add_task("a task of its own", role="coder")
        team.claim_task(task.id, session_ref=kit.now(row).session_id)
        if how == "/exit":
            kit.srv.send_literal(row.pane_id, "/exit")
            kit.until(lambda: "/exit" in kit.screen(row), "/exit typed", row)
        with contextlib.closing(sqlite3.connect(paths.db_path(), isolation_level=None)) as held:
            if busy:
                held.execute("BEGIN IMMEDIATE")  # nobody else writes
            if how == "/exit":
                kit.srv.send_keys(row.pane_id, "Enter")
            else:
                kit.srv.run("kill-pane", "-t", row.pane_id)
            time.sleep(busy)
            assert not (busy and _ended(kit, row))
        until = time.monotonic() + 10
        while not _ended(kit, row) and time.monotonic() < until:
            time.sleep(0.1)
        with store_session() as store:
            left = store.get_task(task.id)
        assert left is not None
        assert (left.status, left.claimed_by) == ("todo", None)


def _server(kit: Kit, row: FleetAgent) -> int:
    """The process id of the server that the window of ``row`` started for itself."""
    window = kit.srv.run("display-message", "-p", "-t", row.pane_id, "#{pane_pid}").strip()
    asked = ["ps", "-A", "-ww", "-o", "pid=,ppid=,command="]  # Linux's cuts a line at COLUMNS
    shown = subprocess.run(asked, capture_output=True, text=True, errors="replace", check=True)
    lines = [line.split(None, 2) for line in shown.stdout.splitlines()]
    parents = {pid: parent for pid, parent, *_ in lines}

    def under(pid: str | None) -> bool:
        return pid == window or (pid in parents and under(parents[pid]))

    # rlx's own tools are a `serve --stdio` too. opencode's program is an `.exe` on Linux as well.
    serves = re.compile(r"opencode(\.exe)? serve --stdio")
    (server,) = (pid for pid, _, *words in lines if serves.search(str(words)) and under(pid))
    return int(server)


@pytest.mark.parametrize("busy", [False, True], ids=["at rest", "in mid-turn"])
def test_an_agent_whose_server_is_gone_reads_as_crashed_and_a_restart_goes_on(
    busy: bool, model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """opencode's window lives on without its server and starts no other (2.7.0), so rlx's plugin
    ends it. Should a later opencode start one again, and this fail for it: the window goes on with
    a new server that is there in time (``test_opencode_window``)."""
    with opencode_kit(model, monkeypatch) as kit:
        row = kit.spawn("the first message")
        kit.answered("the first message", row)
        session = kit.native_id(row)
        if busy:
            fleet.tell(kit.project, row.label, "SLOW 60 a long one")
            kit.reaches("working", row)
        os.kill(_server(kit, row), KILL)

        # Asked of tmux: a list read between the window's end and its status keeps none.
        status = ("display-message", "-p", "-t", row.pane_id, "#{pane_dead_status}")
        kit.until(lambda: kit.srv.run(*status).strip(), "the end of its window", row)
        (ended,) = (s for s in fleet.list_agents(kit.project) if s.agent.id == row.id)
        assert (ended.state, ended.agent.exit_status) == ("exited", 1)
        assert needs.agent_need(ended) == needs.CRASHED
        assert "opencode's own server is gone" in kit.screen(row)

        again = fleet.restart(kit.project, row.label)
        assert again.resumed, again.notes
        row = again.started
        assert kit.native_id(row) == session
        fleet.tell(kit.project, row.label, "told after it")
        last = kit.answered("told after it", row)
        assert any("the first message" in said for said in last.said)
        fleet.stop(kit.project, row.label)
