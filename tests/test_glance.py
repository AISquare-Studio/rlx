from __future__ import annotations

import json
import os
import socket
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import paths
from aisquare.core.ids import new_event_id, new_task_id
from aisquare.core.store import store_session
from aisquare.core.workspace import project_id_for
from aisquare.models import (
    ClaudeAccount,
    FleetAgent,
    FleetAgentStatus,
    ProjectInfo,
    TeamEvent,
    TeamSession,
    TeamTask,
    UsageSample,
)
from aisquare.services import claude_accounts as accounts
from aisquare.services import fleet, glance, pending, project

NOW = datetime(2026, 12, 1, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


def _project(root: Path) -> ProjectInfo:
    root.mkdir()
    p = ProjectInfo(id=project_id_for(root), root=root)
    with store_session() as store:
        store.onboard_project(p)
    return p


def _validate(doc: dict[str, Any]) -> None:
    schema = Path(__file__).parents[1] / "docs/glance-v1.schema.json"
    jsonschema.validate(doc, json.loads(schema.read_text()))


def test_boards_and_waiting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _validate(json.loads(Path(__file__).with_name("glance-v1.json").read_text()))
    p = _project(tmp_path / "shop")
    other = _project(tmp_path / "billing")
    project.switch_to(p)
    task = new_task_id()
    with store_session() as store:
        store.upsert_task(
            TeamTask(
                id=task,
                key="cart",
                title="Cart",
                project_id=p.id,
                detail="Stage: plan",
                created_at=NOW - 10 * MINUTE,
                updated_at=NOW,
            )
        )
        for pid, kind, text, age, to in [
            (p.id, "note", "Stage: test", 6, "manager"),
            (p.id, "question", "Private?", 5, "team"),
            (other.id, "decision", "Move?", 4, "owner"),
            (p.id, "note", "PR #12 ready for your review", 2, "owner"),
        ]:
            review = store.add_team_event(
                TeamEvent(
                    id=new_event_id(),
                    project_id=pid,
                    kind=kind,
                    text=text,
                    created_at=NOW - age * MINUTE,
                    to_role=to,
                    task_id=task if pid == p.id else None,
                )
            )
    monkeypatch.setattr(glance, "_PAGE", 1)
    doc = glance.snapshot(now=NOW)
    _validate(doc)
    assert [r["project"] for r in doc["projects"]] == [p.id, other.id]
    assert doc["tasks"][0]["stage"] == "test"
    assert doc["tasks"][0]["status_since"] == (NOW - 10 * MINUTE).timestamp()
    assert [r["kind"] for r in doc["todo"]] == ["review", "decision"]
    assert doc["todo"][0]["group"] == "not_sure"
    pending.close_waiting(str(review.seq), now=NOW)
    assert [r["kind"] for r in glance.snapshot(now=NOW)["todo"]] == ["decision"]


def test_read_only_agent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    p = _project(tmp_path / "shop")
    work = _project(tmp_path / "checkout")
    sid = "ses-builder"
    session = TeamSession(
        id=sid,
        project_id=p.id,
        started_at=NOW - 10 * MINUTE,
        last_seen_at=NOW - MINUTE,
        limit_resets_at=NOW + MINUTE,
        state="limited",
    )
    agent = FleetAgent(
        id="agt_demo",
        project_id=work.id,
        board=p.id,
        label="builder",
        role="manager",
        pane_id="%1",
        session_id=sid,
        cwd=p.root,
        created_at=NOW - 10 * MINUTE,
        account_slot=1,
    )
    task = new_task_id()
    with store_session() as store:
        store.upsert_session(session)
        store.upsert_fleet_agent(agent)
        store.upsert_task(
            TeamTask(
                id=task,
                key="cart",
                title="Cart",
                project_id=p.id,
                detail="Stage: build",
                created_at=NOW - 10 * MINUTE,
                updated_at=NOW,
            )
        )
        assert store.claim_task(task, sid, NOW + MINUTE)
        for kind, text, age in [
            ("task_claimed", "Cart", 8),
            ("note", "Reading history demo@example.org", 2),
        ]:
            store.add_team_event(
                TeamEvent(
                    id=new_event_id(),
                    project_id=p.id,
                    kind=kind,
                    text=text,
                    session_id=sid,
                    task_id=task,
                    created_at=NOW - age * MINUTE,
                )
            )
        store.add_usage_sample(
            UsageSample(
                slot=1,
                fetched_at=NOW,
                session_percent=10,
                week_percent=80,
                week_resets_at=NOW + MINUTE,
                token_fingerprint="example",
            )
        )
        store.add_usage_sample(
            UsageSample(
                slot=2,
                fetched_at=NOW - timedelta(days=1),
                session_percent=100,
                token_fingerprint="old",
            )
        )
    monkeypatch.setattr(
        accounts,
        "list_accounts",
        lambda: [ClaudeAccount(slot=i, config_dir=tmp_path) for i in (1, 2)],
    )

    def logins(*args: Any, say: bool = True) -> accounts._Logins:
        assert not say
        return accounts._Logins(NOW, {1: "example", 2: "old"}, [], [])

    monkeypatch.setattr(accounts, "_logins", logins)
    calls: list[str] = []

    def forbidden(*args: Any, **kwargs: Any) -> None:
        calls.append("unexpected")

    for name in ("_end_dead_rows", "_record_failed_turns", "_with_first_prompts"):
        monkeypatch.setattr(fleet, name, forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(accounts, "cached_usage", forbidden)
    original = sqlite3.connect
    connections: list[sqlite3.Connection] = []
    writes: list[str] = []

    def tracked(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        conn: sqlite3.Connection = original(*args, **kwargs)
        connections.append(conn)
        conn.set_trace_callback(
            lambda sql: (
                writes.append(sql.split()[0])
                if sql.lstrip().upper().startswith(("UPDATE", "INSERT", "DELETE", "REPLACE"))
                else None
            )
        )
        return conn

    monkeypatch.setattr(sqlite3, "connect", tracked)
    assert glance.snapshot(now=NOW)["agents"][0]["label"] == "builder"

    def status(*args: Any, **kwargs: Any) -> FleetAgentStatus:
        return FleetAgentStatus(agent=agent, session=session, state="limited")

    monkeypatch.setattr(fleet, "_status", status)
    doc = glance.snapshot(now=NOW)
    _validate(doc)
    row = doc["agents"][0]
    assert doc["usage"]["accounts"][1]["percent_left"] is None
    assert doc["usage"]["week_percent_left"] == 20
    assert row["role"] == "manager" and row["stage"] == "build"
    assert row["task"]["since"] == doc["tasks"][0]["status_since"] == (NOW - 8 * MINUTE).timestamp()
    assert row["now"]["text"].startswith("Reading history")
    assert "demo@example.org" not in json.dumps(doc)
    assert row["usage_left_pct"] == 20 and row["resets_at"] == (NOW + MINUTE).timestamp()
    assert [r["kind"] for r in doc["todo"]] == ["limit"]
    assert glance.snapshot(now=NOW + MINUTE)["todo"] == []
    assert glance.snapshot(now=NOW + MINUTE)["usage"]["percent_left"] is None
    assert (
        glance.snapshot(now=NOW + timedelta(days=1))["usage"]["accounts"][0]["percent_left"] is None
    )
    monkeypatch.setattr(
        fleet,
        "_status",
        lambda *args, **kwargs: FleetAgentStatus(agent=agent, session=session, state="attention"),
    )
    dialog = glance.snapshot(now=NOW)["todo"]
    assert len(dialog) == 1 and dialog[0]["kind"] == "permission"
    assert connections and not writes
    assert not calls


@pytest.mark.parametrize("operation", ["forget", "purge", "prune"])
def test_write_and_invalidate(tmp_path: Path, operation: str) -> None:
    p = _project(tmp_path / "shop")
    target = paths.run_dir() / "glance.json"
    assert not target.exists()
    result = CliRunner().invoke(app, ["--json", "fleet", "glance", "--write"])
    assert result.exit_code == 0, result.output
    assert result.stdout == target.read_text()
    _validate(json.loads(result.stdout))
    if os.name != "nt":
        assert target.stat().st_mode & 0o777 == 0o600
    if operation == "prune":
        p.root.rmdir()
        plan = project.prune_candidates(missing=True, worktrees=False)
        project.prune(plan, purge=True, missing=True, worktrees=False)
    else:
        project.forget_project(p, purge=operation == "purge")
    assert not target.exists()


def test_rename_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    target = paths.run_dir() / "glance.json"
    glance.document(write=False)
    assert not target.exists()
    target.parent.mkdir(exist_ok=True)
    target.write_text("old")
    original = os.replace

    def reject(source: Path, dest: Path) -> None:
        if dest == target:
            raise OSError("rename refused")
        original(source, dest)

    monkeypatch.setattr(os, "replace", reject)
    with pytest.raises(OSError, match="rename refused"):
        glance.document(write=True)
    assert target.read_text() == "old"
