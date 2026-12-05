"""A Kimi Code CLI session carried to another Kimi slot and resumed there (#119, KB4,
decision 115): ``agent_adapters.kimi_carry``, and the switch, Stop and usage reading using it.

Off recorded shapes and fakes alone: no real ``kimi``, no network, fake keys (never a real
one). The session folder is laid out as Kimi Code 2.9.0 wrote one on the loopback model
(2026-12-05): ``sessions/<workspace>/<id>/`` with the main agent's and a subagent's journals,
``state.json`` naming each agent's ``homedir``, a background task's output and a log; its
lock as 2.9.0's ``SessionLockService`` writes it (``locks/sessions/<id>.lock``). The records
are 2.9.0's types (``profile.bind``, ``config.update``, ``turn.prompt``, ``usage.record``,
``turn.ended``), cut to the fields rlx reads.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.core import claude_accounts as core
from aisquare.core import launch_seal
from aisquare.core.agent_adapters import get_adapter, kimi_carry, usage_tally
from aisquare.core.agent_adapters.types import CarriedSession, CarryRefused
from aisquare.core.store import store_session
from aisquare.models import ClaudeAccount, FleetAgent, ProjectInfo, SessionUsage, TeamSession
from aisquare.services import claude_accounts as service
from aisquare.services import fleet as fleet_service
from aisquare.services import hooks as hooks_service
from tests.test_fleet_service import (  # noqa: F401 - fixtures, by name
    FakeTmux,
    _command,
    _flag,
    claude_on_path,
    clock,
    project,
    repo,
    tmux,
)
from tests.test_kimi_accounts_usage import _usages
from tests.test_kimi_cli_accounts import (  # noqa: F401 - kimi_on_path is a fixture, by name
    QUOTA_TURN_ENDED,
    _enable,
    _Kimi,
    _monthly,
    _slot,
    _wire,
    kimi_on_path,
)

SID = "session_6f1c2d3e-4a5b-4c6d-8e7f-0a1b2c3d4e5f"
WD = "wd_repo_0123456789ab"
MAIN = Path("agents") / "main" / "wire.jsonl"
SUB = Path("agents") / "agent-0" / "wire.jsonl"
NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)


def _bind(alias: str) -> dict[str, Any]:
    return {"type": "profile.bind", "agentId": "main", "modelAlias": alias, "systemPrompt": "s"}


def _prompt(text: str, turn: int = 1) -> dict[str, Any]:
    return {
        "type": "turn.prompt",
        "agentId": "main",
        "turnId": turn,
        "input": [{"type": "text", "text": text}],
    }


def _ended(turn: int = 1) -> dict[str, Any]:
    return {"type": "turn.ended", "agentId": "main", "turnId": turn, "reason": "completed"}


USAGE = {"type": "usage.record", "agentId": "main", "usage": {"inputTokens": 7, "outputTokens": 3}}
SESSION_RECORDS = (_bind("plan-a"), _prompt("remember PELICAN-7"), USAGE, _ended())


def _session(home: Path, *records: Mapping[str, Any], wd: str = WD, sid: str = SID) -> Path:
    """A session folder in ``home`` as 2.9.0 lays one out, its main journal ``records``."""
    folder = home / "sessions" / wd / sid
    _wire(folder / MAIN, *(records or SESSION_RECORDS))
    _wire(folder / SUB, {"type": "turn.prompt", "agentId": "agent-0", "turnId": 1}, USAGE)
    (folder / "agents" / "agent-0" / "tasks" / "t1").mkdir(parents=True)
    (folder / "agents" / "agent-0" / "tasks" / "t1" / "output.log").write_text("bg\n")
    state = {
        "title": "carry me",
        "agents": {
            "main": {"homedir": str(folder / "agents" / "main"), "type": "main"},
            "agent-0": {"homedir": str(folder / "agents" / "agent-0"), "type": "coder"},
        },
    }
    (folder / "state.json").write_text(json.dumps(state, indent=2), encoding="utf-8")
    (folder / "logs").mkdir()
    (folder / "logs" / "kimi-code.log").write_text("started\n")
    return folder


def _models(account: ClaudeAccount, *aliases: str, default: str | None = None) -> None:
    """``config.toml``'s model aliases, as a sign-in that fetched the plan's models writes."""
    config = account.config_dir / "config.toml"
    text = config.read_text(encoding="utf-8")
    if default is not None:
        text = f'default_model = "{default}"\n' + text
    for alias in aliases:
        text += f'\n[models."{alias}"]\nprovider = "managed:kimi-code"\nmodel = "k2"\n'
    config.write_text(text, encoding="utf-8")


def _tree(root: Path) -> dict[str, str]:
    """Every entry under ``root``: a file by its bytes' digest, a folder or a link by kind."""
    seen: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            seen[str(path.relative_to(root))] = f"link:{os.readlink(path)}"
        elif path.is_file():
            seen[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
        else:
            seen[str(path.relative_to(root))] = "dir"
    return seen


def _homes(
    source: str = "plan-a", target: tuple[str, ...] = ("plan-a",)
) -> tuple[ClaudeAccount, ClaudeAccount]:
    a, b = _slot("a"), _slot("b")
    _models(a, source)
    _models(b, *target)
    return a, b


def _bytes_of_every_file(root: Path) -> bytes:
    return b"\n".join(p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file())


# --- the copy ------------------------------------------------------------------------------


def test_a_session_is_copied_whole_and_its_homes_named_in_the_new_slot(fake_home: Path) -> None:
    """The session's folder, every file, in the same place under the target's ``sessions``;
    ``state.json``'s ``homedir``s named there (2.9.0 reads blobs, cron jobs and background
    output by them), every other byte as it was. The source's home is not written, and
    nothing of its login reaches the target."""
    a, b = _homes()
    folder = _session(a.config_dir)
    before = _tree(a.config_dir)
    carry = kimi_carry.KimiCarry(env={})

    plan = carry.plan(a.config_dir, b.config_dir, SID)
    assert not plan.target.exists()  # a plan writes nothing
    carried = carry.copy(plan)

    target = b.config_dir / "sessions" / WD / SID
    assert (carried.target, carried.transcript, carried.model) == (target, target / MAIN, None)
    assert carried.source == folder and carried.home == b.config_dir
    assert _tree(a.config_dir) == before
    copied, source = _tree(target), _tree(folder)
    assert copied.keys() == source.keys()
    assert {k for k in copied if copied[k] != source[k]} == {"state.json"}
    state = json.loads((target / "state.json").read_text(encoding="utf-8"))
    assert state["title"] == "carry me"
    assert [state["agents"][n]["homedir"] for n in ("main", "agent-0")] == [
        str(target / "agents" / "main"),
        str(target / "agents" / "agent-0"),
    ]
    assert [p.name for p in target.parent.iterdir()] == [SID]  # no staging left beside it
    leaked = _bytes_of_every_file(b.config_dir)
    for secret in (b"kimi-test-access-a", b"kimi-test-refresh-a", str(a.config_dir).encode()):
        assert secret not in leaked


def test_a_home_named_through_a_link_has_its_homes_rewritten_too(
    fake_home: Path, tmp_path: Path
) -> None:
    """Kimi writes a ``homedir`` under the home as its launch named it, which may reach the
    slot through a link (macOS's ``/var``): that one is rewritten as well, and one that names
    another session's folder is not."""
    a, b = _homes()
    folder = _session(a.config_dir)
    link = tmp_path / "linked-home"
    link.symlink_to(a.config_dir)
    other = str(a.config_dir / "sessions" / WD / "session_other" / "agents" / "main")
    state = {
        "agents": {
            "main": {"homedir": str(link / "sessions" / WD / SID / "agents" / "main")},
            "agent-0": {"homedir": other},
        }
    }
    (folder / "state.json").write_text(json.dumps(state), encoding="utf-8")

    carried = kimi_carry.KimiCarry(env={}).copy(
        kimi_carry.KimiCarry(env={}).plan(a.config_dir, b.config_dir, SID)
    )

    homes = json.loads((carried.target / "state.json").read_text(encoding="utf-8"))["agents"]
    assert homes["main"]["homedir"] == str(carried.target / "agents" / "main")
    assert homes["agent-0"]["homedir"] == other


@pytest.mark.parametrize(
    ("journal", "target", "default", "env", "model"),
    [
        ((_bind("plan-a"),), ("plan-a",), None, {}, None),
        ((_bind("plan-a"),), ("plan-b",), "plan-b", {}, "plan-b"),
        (
            (_bind("plan-a"), {"type": "config.update", "agentId": "main", "modelAlias": "plan-b"}),
            ("plan-b",),
            None,
            {},
            None,
        ),
        ((), ("plan-b",), None, {}, None),
        ((_bind("__kimi_env_model__"),), (), None, {"KIMI_MODEL_NAME": "k2"}, None),
        ((_bind("__kimi_env_model__"),), ("plan-b",), "plan-b", {}, "plan-b"),
    ],
    ids=["same-alias", "default-there", "model-switched-since", "unbound", "env-model", "env-gone"],
)
def test_the_model_it_resumes_on(
    fake_home: Path,
    journal: tuple[dict[str, Any], ...],
    target: tuple[str, ...],
    default: str | None,
    env: dict[str, str],
    model: str | None,
) -> None:
    """2.9.0 refuses to resume a session whose bound alias (its last ``profile.bind`` or
    ``config.update``) the home does not define: the plan names the target's default to pass
    as ``--model``, which rebinds it with the conversation kept, and nothing where the alias
    resolves there (``KIMI_MODEL_NAME`` resolves the env model's)."""
    a, b = _slot("a"), _slot("b")
    _models(b, *target, default=default)
    _session(a.config_dir, *journal, _prompt("hi"), _ended())

    assert kimi_carry.KimiCarry(env=env).plan(a.config_dir, b.config_dir, SID).model == model


def test_a_session_on_a_model_the_new_slot_cannot_name_is_refused(fake_home: Path) -> None:
    a, b = _homes(target=("plan-b",))
    _session(a.config_dir)
    with pytest.raises(CarryRefused, match="does not define, and that home names no default"):
        kimi_carry.KimiCarry(env={}).plan(a.config_dir, b.config_dir, SID)
    _models(b, default="plan-z")  # a default it does not define is no default
    with pytest.raises(CarryRefused, match="names no default"):
        kimi_carry.KimiCarry(env={}).plan(a.config_dir, b.config_dir, SID)


@pytest.mark.parametrize(
    "case",
    [
        "same-home",
        "plain-home-source",
        "plain-home-target",
        "not-a-slot",
        "marker-gone",
        "an-option-for-an-id",
        "a-path-for-an-id",
        "not-there",
        "in-two-workspaces",
        "already-in-the-target",
        "no-journal",
    ],
)
def test_a_carry_it_cannot_make_is_refused_and_writes_nothing(
    fake_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """Only between two slot homes rlx made (never the owner's ``~/.kimi-code``), for one
    session id that is a folder's name and is in one workspace of the source, never already
    in the target."""
    a, b = _homes()
    _session(a.config_dir)
    source, target, sid = a.config_dir, b.config_dir, SID
    if case == "same-home":
        target = a.config_dir
    elif case == "plain-home-source":
        source = core.plain_home("kimi")
        _session(source)
    elif case == "plain-home-target":
        target = core.plain_home("kimi")
        target.mkdir(parents=True)
    elif case == "not-a-slot":
        target = tmp_path / "somewhere"
        target.mkdir()
    elif case == "marker-gone":
        (b.config_dir / core.MARKER).unlink()
    elif case == "an-option-for-an-id":
        sid = "-S"
    elif case == "a-path-for-an-id":
        sid = f"../{WD}/{SID}"
    elif case == "not-there":
        sid = "session_not-there"
    elif case == "in-two-workspaces":
        _session(a.config_dir, wd="wd_other_0123456789ab")
    elif case == "already-in-the-target":
        _session(b.config_dir)
    elif case == "no-journal":
        (a.config_dir / "sessions" / WD / SID / MAIN).unlink()
    before = {home: _tree(home) for home in {source, target} if home.is_dir()}
    said = {
        "same-home": "it runs in that home already",
        "plain-home-source": f"the source home {source} is not a Kimi slot rlx made",
        "an-option-for-an-id": "'-S' is not a Kimi session id",
        "a-path-for-an-id": "is not a Kimi session id",
        "not-there": f"its session {sid} is not in",
        "in-two-workspaces": f"its session {sid} is in 2 workspaces there",
        "already-in-the-target": f"already holds a session {sid}",
        "no-journal": f"its session {sid} has no journal in",
    }.get(case, f"the target home {target} is not a Kimi slot rlx made")

    with pytest.raises(CarryRefused, match=re.escape(said)):
        kimi_carry.KimiCarry(env={}).plan(source, target, sid)

    assert {home: _tree(home) for home in before} == before


def _holder(home: Path, pid: int, host: str | None = None) -> None:
    lock = home / "locks" / "sessions" / f"{SID}.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, "token": "t", "pid": pid, "hostname": host or socket.gethostname()}
    lock.write_text(json.dumps({**payload, "startedAt": 1, "clientIdentity": "kimi-cli"}))


def _gone_pid() -> int:
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    return child.pid


@pytest.mark.parametrize("holder", ["alive", "another-machine", "gone"])
def test_a_session_a_kimi_process_holds_is_never_copied(fake_home: Path, holder: str) -> None:
    """Kimi's own lock is per home, so the target never sees it: the copy reads the source's,
    and a holder alive here, or on another machine, refuses it (a copy then would fork the
    conversation). A lock its process left behind does not."""
    a, b = _homes()
    _session(a.config_dir)
    if holder == "alive":
        _holder(a.config_dir, os.getpid())
    elif holder == "another-machine":  # its pid means nothing here, gone or not
        _holder(a.config_dir, _gone_pid(), host="not-" + socket.gethostname())
    else:
        _holder(a.config_dir, _gone_pid())
    carry = kimi_carry.KimiCarry(env={})
    plan = carry.plan(a.config_dir, b.config_dir, SID)

    if holder == "gone":
        assert carry.copy(plan).target.is_dir()
        return
    with pytest.raises(CarryRefused, match="still holds its session"):
        carry.copy(plan)
    assert not (b.config_dir / "sessions").exists()


def test_a_copy_that_fails_partway_leaves_nothing_in_the_new_slot(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b = _homes()
    _session(a.config_dir)
    carry = kimi_carry.KimiCarry(env={})
    plan = carry.plan(a.config_dir, b.config_dir, SID)
    copytree = shutil.copytree
    copied: list[str] = []

    def filling_the_disk(src: str, dst: str, *, follow_symlinks: bool = True) -> str:
        if len(copied) == 3:
            raise OSError(28, "No space left on device")
        copied.append(src)
        return shutil.copy2(src, dst, follow_symlinks=follow_symlinks)

    def half(src: Path, dst: Path, *args: Any, **kwargs: Any) -> Any:
        monkeypatch.setattr(shutil, "copytree", copytree)  # its own recursion
        return copytree(src, dst, *args, **{**kwargs, "copy_function": filling_the_disk})

    monkeypatch.setattr(shutil, "copytree", half)
    with pytest.raises(CarryRefused, match="No space left on device"):
        carry.copy(plan)
    assert list((b.config_dir / "sessions" / WD).iterdir()) == []


def test_undo_removes_the_copy_alone_and_only_in_a_slot_rlx_made(fake_home: Path) -> None:
    a, b = _homes()
    _session(a.config_dir)
    before = _tree(a.config_dir)
    carry = kimi_carry.KimiCarry(env={})
    carried = carry.copy(carry.plan(a.config_dir, b.config_dir, SID))

    carry.undo(carried)

    assert not carried.target.exists() and _tree(a.config_dir) == before
    plain = core.plain_home("kimi")
    elsewhere = _session(plain)
    carry.undo(CarriedSession(SID, carried.source, elsewhere, plain, elsewhere / MAIN))
    assert elsewhere.is_dir()  # the owner's home is never written


# --- the source's copy, retired at the target's Stop -----------------------------------------


def _carried(a: ClaudeAccount, b: ClaudeAccount) -> CarriedSession:
    _session(a.config_dir)
    carry = kimi_carry.KimiCarry(env={})
    return carry.copy(carry.plan(a.config_dir, b.config_dir, SID))


def _turn_in(folder: Path, *records: Mapping[str, Any]) -> None:
    with open(folder / MAIN, "a", encoding="utf-8") as journal:
        for record in records or (_prompt("go on", 2), USAGE, _ended(2)):
            journal.write(json.dumps(record) + "\n")


@pytest.mark.parametrize(
    "case",
    [
        "a-turn-ran",
        "no-turn-yet",
        "bookkeeping-alone",
        "diverged",
        "subagent-diverged",
        "subagent-gone",
        "source-held",
        "stopped-in-the-source",
    ],
)
def test_the_source_copy_goes_out_of_sight_once_the_new_slot_ran_a_turn_on_it(
    fake_home: Path, case: str
) -> None:
    """Decision 115: at a Stop in the target, the source's folder is moved (a rename in its
    own home) to ``.rlx-handed-over/<id>/``, which Kimi never lists, only once the target's
    journals begin with every byte of the source's and its main journal holds a turn after
    them; until then, and for a source a live process holds, it stays where it was."""
    a, b = _homes()
    carried = _carried(a, b)
    before = _tree(a.config_dir)
    home = b.config_dir
    if case in ("a-turn-ran", "source-held", "subagent-gone", "stopped-in-the-source"):
        _turn_in(carried.target)
    elif case == "bookkeeping-alone":
        _turn_in(carried.target, USAGE, {"type": "notify.state", "agentId": "main"})
    elif case == "diverged":
        _turn_in(carried.target)
        copy = carried.target / MAIN
        copy.write_bytes(copy.read_bytes().replace(b"PELICAN-7", b"PELICAN-8"))
    elif case == "subagent-diverged":
        _turn_in(carried.target)
        (carried.target / SUB).write_text("{}\n")
    if case == "subagent-gone":
        (carried.target / SUB).unlink()
    elif case == "source-held":
        _holder(a.config_dir, os.getpid())
        before = _tree(a.config_dir)
    elif case == "stopped-in-the-source":
        home = a.config_dir

    source_journal = (carried.source / MAIN).read_bytes()

    said = kimi_carry.KimiCarry(env={}).settle(home, SID, now=NOW)

    if case != "a-turn-ran":
        assert said is None and _tree(a.config_dir) == before
        return
    kept = a.config_dir / kimi_carry.HANDED_OVER / SID
    assert said == f"its copy in {a.config_dir} was moved to {kept}"
    assert kimi_carry.session_dirs(a.config_dir, SID) == []
    assert not (a.config_dir / "sessions" / WD / SID).exists()
    assert (kept / MAIN).read_bytes() == source_journal
    note = json.loads((kept / kimi_carry.HANDED_OVER_NOTE).read_text(encoding="utf-8"))
    assert note == {"at": NOW.isoformat(), "to": str(b.config_dir)}
    assert kimi_carry.KimiCarry(env={}).settle(b.config_dir, SID, now=NOW) is None  # once


def test_a_session_moved_back_and_forth_keeps_both_retired_copies(fake_home: Path) -> None:
    """The second retirement of the same id in a home is kept beside the first, never over it."""
    a, b = _homes()
    shelf = a.config_dir / kimi_carry.HANDED_OVER
    (shelf / SID).mkdir(parents=True)
    carried = _carried(a, b)
    _turn_in(carried.target)

    kimi_carry.KimiCarry(env={}).settle(b.config_dir, SID, now=NOW)

    assert sorted(p.name for p in shelf.iterdir()) == [SID, f"{SID}-2"]


def test_the_owners_own_kimi_home_is_never_settled(fake_home: Path) -> None:
    """A Stop in the owner's ``~/.kimi-code`` retires no slot's copy, even one its journal
    begins with; and a Stop in a slot never moves the owner's."""
    a = _slot("a")
    plain = core.plain_home("kimi")
    in_slot, in_plain = _session(a.config_dir), _session(plain)
    _turn_in(in_plain)  # the owner's kimi went on with it in their own home
    slot_before = _tree(a.config_dir)

    assert kimi_carry.KimiCarry(env={}).settle(plain, SID, now=NOW) is None
    assert _tree(a.config_dir) == slot_before

    _turn_in(in_slot)
    _turn_in(in_slot)
    plain_before = _tree(plain)
    assert kimi_carry.KimiCarry(env={}).settle(a.config_dir, SID, now=NOW) is None
    assert _tree(plain) == plain_before


def test_retired_copies_are_pruned_after_seven_days(fake_home: Path, tmp_path: Path) -> None:
    """By the time rlx noted in each when it retired it; one without that note, and a link,
    are kept. Pruned at any Stop in a Kimi slot, not only one that retires."""
    a, b = _homes()
    shelf = a.config_dir / kimi_carry.HANDED_OVER
    for name, age in (("old", timedelta(days=7, minutes=1)), ("young", timedelta(days=6))):
        (shelf / name).mkdir(parents=True)
        note = {"at": (NOW - age).isoformat(), "to": str(b.config_dir)}
        (shelf / name / kimi_carry.HANDED_OVER_NOTE).write_text(json.dumps(note))
    (shelf / "unnoted").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / kimi_carry.HANDED_OVER_NOTE).write_text(json.dumps({"at": "2000-01-01T00:00:00"}))
    (shelf / "linked").symlink_to(outside)

    assert kimi_carry.KimiCarry(env={}).settle(b.config_dir, SID, now=NOW) is None

    assert sorted(p.name for p in shelf.iterdir()) == ["linked", "unnoted", "young"]
    assert (outside / kimi_carry.HANDED_OVER_NOTE).is_file()
    assert kimi_carry.prune(a.config_dir, now=NOW + timedelta(days=30)) == ["young"]


# --- the usage reading, from the copy point --------------------------------------------------


def test_the_usage_reading_goes_on_from_where_it_had_reached(
    fake_home: Path, tmp_path: Path
) -> None:
    """Every file under the session's old folder is read on from the same offset in the new
    one, by the name it was read under or through a link; every other file and field as it
    was. Nothing for no reading, nor for a state that is no JSON object."""
    a, b = _homes()
    carried = _carried(a, b)
    link = tmp_path / "linked"
    link.symlink_to(a.config_dir)
    main, sub = carried.source / MAIN, carried.source / SUB
    via_link = link / "sessions" / WD / SID / SUB
    other = tmp_path / "another.jsonl"
    state = {
        "offsets": {str(main): 120, str(via_link): 40, str(other): 9},
        "newest": {str(main): "t1"},
        "counted": {"k": [1, 2, 3, 4, 5]},
        "turns": {"a": "b"},
        "edited": True,
    }

    moved = json.loads(usage_tally.moved(json.dumps(state), carried.source, carried.target) or "")

    assert moved["offsets"] == {
        str(carried.target / MAIN): 120,
        str(carried.target / SUB): 40,
        str(other): 9,
    }
    assert moved["newest"] == {str(carried.target / MAIN): "t1"}
    assert {k: v for k, v in moved.items() if k not in ("offsets", "newest")} == {
        k: v for k, v in state.items() if k not in ("offsets", "newest")
    }
    assert usage_tally.moved(None, carried.source, carried.target) is None
    assert usage_tally.moved("[]", carried.source, carried.target) == "[]"
    assert sub.is_file()


# --- the switch ------------------------------------------------------------------------------


def _carryable_agent(board: ProjectInfo, on: ClaudeAccount) -> tuple[FleetAgent, Path]:
    """A Kimi agent on ``on`` whose session its monthly quota parked ``limited``: its folder in
    the slot's home, its board row, usage reading and launch record naming it as the agent's
    own hooks would."""
    agent = fleet_service.spawn(
        board, "coder", agent="kimi", worktree=False, account=str(on.slot)
    ).agent
    folder = _session(on.config_dir, *SESSION_RECORDS, _prompt("go on", 2), QUOTA_TURN_ENDED)
    wire = folder / MAIN
    now = datetime.now(UTC)
    with store_session() as store:
        store.upsert_session(
            TeamSession(
                id="kimi-session-one",
                project_id=board.id,
                role="coder",
                started_at=now,
                last_seen_at=now,
                transcript_path=str(wire),
                agent="kimi",
                account=str(on.config_dir),
            )
        )
        stored = store.get_fleet_agent(agent.id)
        assert stored is not None
        store.upsert_fleet_agent(stored.model_copy(update={"session_id": "kimi-session-one"}))
        store.mark_limited("kimi-session-one", now + timedelta(days=31))
        reading = SessionUsage(
            session_id="kimi-session-one",
            project_id=board.id,
            transcript_path=str(wire),
            state=json.dumps({"offsets": {str(wire): wire.stat().st_size}, "newest": {}}),
            started_at=now,
            updated_at=now,
            agent="kimi",
        )
        assert store.record_usage(reading, None, previous_state=None)
    record = launch_seal.read(agent.id)
    assert isinstance(record, launch_seal.LaunchRecord), record
    facts = launch_seal.SessionFacts(
        id="kimi-session-one",
        agent="kimi",
        native_id=SID,
        transcript=str(wire),
        home=str(on.config_dir),
        started_at=now,
    )
    assert launch_seal.write(record.model_copy(update={"session": facts})) is None
    return agent, wire


def _two_slots(
    monkeypatch: pytest.MonkeyPatch, target: tuple[str, ...], default: str | None
) -> tuple[ClaudeAccount, ClaudeAccount]:
    full, roomy = _slot("full"), _slot("roomy")
    _models(full, "plan-a")
    _models(roomy, *target, default=default)
    _enable(roomy)
    _monthly(full)
    monkeypatch.setattr(service, "http_get", _Kimi({"kimi-test-access-roomy": _usages(0.1)}))
    return full, roomy


def _resumed_id(command: list[str]) -> str | None:
    return _flag(command, "-S")


@pytest.mark.parametrize(
    ("target", "default", "model"),
    [(("plan-a",), None, None), (("plan-b",), "plan-b", "plan-b")],
    ids=["its-model-there", "the-targets-default"],
)
def test_a_limited_kimi_agent_resumes_its_session_in_the_slot_with_room(
    tmux: FakeTmux,  # noqa: F811 - pytest resolves fixtures by NAME
    kimi_on_path: Path,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    target: tuple[str, ...],
    default: str | None,
    model: str | None,
) -> None:
    """The hand-over between two Kimi slots no longer starts fresh: the session is copied into
    the target's home and resumed there with ``-S <id>`` (on the target's default model where
    it lacks the session's); the board's row, usage reading and launch record name the copy,
    and the old slot's is kept until a turn has run on it."""
    full, roomy = _two_slots(monkeypatch, target, default)
    agent, wire = _carryable_agent(project, full)
    before = _tree(full.config_dir)
    adapter, resumed_from = get_adapter("kimi"), []
    resume_args = type(adapter).resume_args

    def resuming(self: Any, native: str, transcript: Path | None) -> list[str]:
        resumed_from.append(transcript)
        return resume_args(self, native, transcript)

    monkeypatch.setattr(type(adapter), "resume_args", resuming)

    receipt = fleet_service.switch(project, agent.label, reason="monthly limit", automatic=True)

    copy = roomy.config_dir / "sessions" / WD / SID
    assert resumed_from == [copy / MAIN]  # the resume names the copy, never the old slot's
    assert (receipt.from_slot, receipt.to_slot, receipt.resumed) == (full.slot, roomy.slot, True)
    command = _command(tmux)
    assert _flag(command, "--account") == str(roomy.slot)
    assert _resumed_id(command) == SID
    assert _flag(command, "--model") == model
    assert any("carried to the new slot's home and resumed there" in n for n in receipt.notes)
    assert (copy / MAIN).read_bytes() == wire.read_bytes()
    assert _tree(full.config_dir) == before  # kept until a turn has run on the copy
    with store_session() as store:
        row = store.get_session("kimi-session-one")
        reading = store.session_usage("kimi-session-one")
    assert row is not None and row.transcript_path == str(copy / MAIN)
    assert reading is not None and reading.transcript_path == str(copy / MAIN)
    assert json.loads(reading.state)["offsets"] == {str(copy / MAIN): wire.stat().st_size}
    record = launch_seal.read(receipt.started.id)
    assert isinstance(record, launch_seal.LaunchRecord) and record.session is not None
    assert (record.session.home, record.session.transcript) == (
        str(roomy.config_dir),
        str(copy / MAIN),
    )


@pytest.mark.parametrize("case", ["no-model-there", "already-there", "not-recorded"])
def test_a_kimi_session_that_cannot_be_carried_starts_fresh_and_says_why(
    tmux: FakeTmux,  # noqa: F811 - pytest resolves fixtures by NAME
    kimi_on_path: Path,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    full, roomy = _two_slots(
        monkeypatch, ("plan-b",) if case == "no-model-there" else ("plan-a",), None
    )
    agent, wire = _carryable_agent(project, full)
    if case == "already-there":
        _session(roomy.config_dir)
    elif case == "not-recorded":
        record = launch_seal.read(agent.id)
        assert isinstance(record, launch_seal.LaunchRecord) and record.session is not None
        facts = record.session.model_copy(update={"native_id": None})
        assert launch_seal.write(record.model_copy(update={"session": facts})) is None
    # The sessions alone: the switch installs rlx's hooks in a target that lacks them.
    before = {home: _tree(home / "sessions") for home in (full.config_dir, roomy.config_dir)}

    receipt = fleet_service.switch(project, agent.label, reason="monthly limit", automatic=True)

    assert receipt.to_slot == roomy.slot and receipt.resumed is False
    assert _resumed_id(_command(tmux)) is None
    why = {
        "no-model-there": "its session cannot be carried to the new slot: its session runs on",
        "already-there": f"already holds a session {SID}",
        "not-recorded": "no session of its is recorded to carry to the new slot",
    }[case]
    assert any(why in note and "starts fresh" in note for note in receipt.notes), receipt.notes
    assert {home: _tree(home / "sessions") for home in before} == before
    with store_session() as store:
        reading = store.session_usage("kimi-session-one")
    assert reading is not None and reading.transcript_path == str(wire)


def test_a_replacement_that_cannot_start_on_the_copy_starts_fresh_and_the_copy_goes(
    tmux: FakeTmux,  # noqa: F811 - pytest resolves fixtures by NAME
    kimi_on_path: Path,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Decision 115's fallback: the session never ran in the target, so its copy is removed,
    the source's stays where it was, the board's row and reading go back to it, and the
    replacement starts fresh with the brief."""
    full, roomy = _two_slots(monkeypatch, ("plan-a",), None)
    agent, wire = _carryable_agent(project, full)
    before = _tree(full.config_dir)
    spawn = fleet_service.spawn

    def refusing_a_resume(*args: Any, **kwargs: Any) -> Any:
        if kwargs.get("resume") is not None:
            raise fleet_service.FleetError("the window would not open")
        return spawn(*args, **kwargs)

    monkeypatch.setattr(fleet_service, "spawn", refusing_a_resume)
    receipt = fleet_service.switch(project, agent.label, reason="monthly limit", automatic=True)

    assert receipt.resumed is False and _resumed_id(_command(tmux)) is None
    assert any("the window would not open" in n and "starts fresh" in n for n in receipt.notes)
    assert kimi_carry.session_dirs(roomy.config_dir, SID) == []
    assert _tree(full.config_dir) == before
    with store_session() as store:
        reading = store.session_usage("kimi-session-one")
    assert reading is not None and reading.transcript_path == str(wire)
    assert json.loads(reading.state)["offsets"] == {str(wire): wire.stat().st_size}


def test_the_stop_in_the_new_slot_retires_the_old_copy(fake_home: Path) -> None:
    """The Stop hook's own path (``hooks.observe_stop``, which every agent's Stop event runs)
    settles a carried Kimi session; another agent's Stop carries nothing."""
    a, b = _homes()
    carried = _carried(a, b)
    _turn_in(carried.target)
    wire = str(carried.target / MAIN)

    hooks_service.observe_stop("s", "claude-code", SID, wire, str(b.config_dir))
    assert carried.source.is_dir()
    hooks_service.observe_stop("s", "kimi", SID, wire, str(b.config_dir))

    assert not carried.source.exists()
    assert (a.config_dir / kimi_carry.HANDED_OVER / SID / MAIN).is_file()


def test_only_kimi_carries_a_session() -> None:
    """Claude Code resumes its transcript from any config dir and Codex's rollout is none
    another home resumes: neither carries, and their switches are as they were."""
    kimi = get_adapter("kimi").accounts
    assert kimi is not None and isinstance(kimi.carry, kimi_carry.KimiCarry)
    for agent in ("claude-code", "codex"):
        accounts = get_adapter(agent).accounts
        assert accounts is not None and accounts.carry is None
        assert service.settle_carry(agent, "/nowhere", SID) is None
