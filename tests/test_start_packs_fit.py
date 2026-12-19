"""MS1 (#179): no session start passes what Claude Code shows of a hook's output.

Past 10,000 characters Claude Code puts a 2 KB preview and a file's path in place of the WHOLE
output. A manager's start pack was allowed 20,000, so on 37 of 52 starts the manager saw its
preferences and the top of its state file, and never its open tasks, the protocol or its cycle.
Nothing bounded the other roles' starts either: a busy enough board would have done the same.

Every case here reads what ``rlx hook session-start`` prints, which is what the limit is on.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import harness, paths, personas
from aisquare.core.injection import PREFERENCES_CAP
from aisquare.core.orchestrator import team_project
from aisquare.core.store import store_session
from aisquare.models import ClientReason, FleetAgent, TeamSession, TurnMetric
from aisquare.services import context as context_service
from aisquare.services import team as team_service
from tests import ordered_ids

pytestmark = pytest.mark.usefixtures("project_capture")

#: Claude Code's limit, written out: the product's own constant must not move it.
LIMIT = 10_000
ME = "aaaa1111-0000-0000-0000-000000000000"
ROLES = (
    "manager",
    "planner",
    "coder",
    "coder7",
    "runner",
    "tester",
    "reviewer",
    "validator",
    "ui-tester",
    "agent",
)

REALISTIC = "Installer: ask for sudo once, say why, and leave the doctor's row green afterwards"
HUGE = "長い題名 «quoted» — " * 60


@pytest.fixture(autouse=True)
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    work = tmp_path / "repo"
    work.mkdir()
    monkeypatch.chdir(work)
    ordered_ids.install(monkeypatch)
    return work


def _start(monkeypatch: pytest.MonkeyPatch, work: Path, role: str, *, persona: str = "") -> str:
    payload = json.dumps({"cwd": str(work), "session_id": ME, "source": "startup"})
    with monkeypatch.context() as patch:
        patch.setenv("AISQUARE_ROLE", role)
        if persona:
            patch.setenv("AISQUARE_PERSONA", persona)
        result = CliRunner().invoke(app, ["hook", "session-start"], input=payload)
    assert result.exit_code == 0, result.output
    return result.stdout


def _board(work: Path, *, text: str, sessions: int, tasks: int, entry: str, entries: int) -> None:
    """A fleet at the size the owner's reaches: live agents with a focus each, open tasks,
    results among the latest updates, unanswered questions, saved entries, rules, and a state
    file three times what a manager is asked to keep."""
    project = team_project(work)
    now = datetime.now(tz=UTC)
    with store_session() as store:
        store.onboard_project(project)
        for n in range(sessions):
            sid = f"dddd{n:04d}-0000-0000-0000-000000000000"
            store.upsert_session(
                TeamSession(
                    id=sid,
                    project_id=project.id,
                    role="coder",
                    focus=f"focus {n} {text}",
                    model="claude-opus-5-5",
                    started_at=now,
                    last_seen_at=now,
                )
            )
            store.upsert_fleet_agent(
                FleetAgent(
                    id=f"agt_{n:04d}",
                    project_id=project.id,
                    label=f"coder-{n:04d}",
                    role="coder",
                    pane_id=f"%{n}",
                    session_id=sid,
                    cwd=work,
                    account_slot=n % 5,
                    created_at=now,
                )
            )
    for n in range(tasks):
        team_service.add_task(f"T{n:03d} {text}", role="coder")
    for n in range(entries):
        context_service.add_entry(f"Entry {n}: {entry}", "user", [])
        context_service.add_entry(f"Fact {n}: {entry[:60]}", "project", [])
    rules = work / ".aisquare" / "rules"
    rules.mkdir(parents=True)
    for n in range(40):
        (rules / f"rule-{n:02d}.md").write_text(f"# Rule {n}: {text[:90]}\n", encoding="utf-8")
    state = paths.manager_state_file(project.id)
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(
        "goal: ship it\n" + f"- {text}\n" * (40_000 // len(text.encode("utf-8"))), encoding="utf-8"
    )
    for n in range(5):
        sid = f"dddd{n:04d}-0000-0000-0000-000000000000"
        team_service.add_note(f"question {n}? {text}", kind="question", session_ref=sid)
    for n in range(5):
        sid = f"dddd{sessions - 1 - n:04d}-0000-0000-0000-000000000000"
        team_service.add_note(f"result {n}: {text}\n" + "r" * 1_500, kind="result", session_ref=sid)


def _persona(text: str) -> str:
    folder = paths.personas_dir() / "very-long"
    folder.mkdir(parents=True)
    line = f"{text}\n"
    body = line * (personas.BODY_HARD_CAP // len(line))
    (folder / "SKILL.md").write_text(
        f"---\nname: very-long\ndescription: a long one\n---\n{body}", encoding="utf-8"
    )
    return "very-long"


def _says_what_it_must(started: str, role: str) -> None:
    """Whole, whatever was cut: who it is, the protocol, its cycle to the last line."""
    assert started.rstrip().endswith("</aisquare-team>"), started[-200:]
    assert "Protocol: check this board before starting work" in started
    cycle = harness.role_cycle(
        role, team_service.short_id(ME), fleet=lambda verb: f"aisquare fleet {verb}"
    )
    # Its first and last lines name no project, so they are the same here as in the pack.
    for line in cycle[:1] + cycle[-1:]:
        assert line in started, (role, line)


@pytest.mark.parametrize("role", ROLES)
def test_every_roles_start_fits_on_a_large_board(
    monkeypatch: pytest.MonkeyPatch, work: Path, role: str
) -> None:
    _board(work, text=REALISTIC, sessions=30, tasks=60, entry="p" * 650, entries=2)

    started = _start(monkeypatch, work, role)

    assert len(started.encode("utf-8")) < LIMIT, len(started.encode("utf-8"))
    _says_what_it_must(started, role)
    assert "T000 Installer" in started, started
    left = re.search(r"… (\d+) more(?: open tasks)? — `aisquare task list`", started)
    assert left and int(left[1]) == 60 - len(re.findall(r"\] T\d{3} Installer", started))


@pytest.mark.parametrize("role", ROLES)
def test_no_board_however_large_takes_a_start_past_the_limit(
    monkeypatch: pytest.MonkeyPatch, work: Path, role: str
) -> None:
    """Every part at once, each far past what it may take and in text of three bytes a
    character: 30 agents, 40 tasks, 16 saved entries, a persona as long as one may be."""
    _board(work, text=HUGE, sessions=30, tasks=40, entry=HUGE * 3, entries=8)
    persona = _persona(HUGE[:60])

    started = _start(monkeypatch, work, role, persona=persona)

    assert len(started.encode("utf-8")) < LIMIT, len(started.encode("utf-8"))
    _says_what_it_must(started.replace("</aisquare-persona>", ""), role)
    assert f"… the rest of it: `aisquare persona show {persona}`" in started
    assert "</aisquare-persona>" in started, "the persona's closing tag stays"
    assert "aisquare context show ctx_" in started, "a cut entry names the command that shows it"
    assert "aisquare task list" in started


def test_a_managers_tasks_and_protocol_come_before_its_state_file(
    monkeypatch: pytest.MonkeyPatch, work: Path
) -> None:
    _board(work, text=REALISTIC, sessions=12, tasks=20, entry="p" * 650, entries=1)

    started = _start(monkeypatch, work, "manager")

    order = ["Protocol:", "Your standing cycle (manager)", "unanswered questions:", "open tasks ("]
    order += ["live agents:", "rules (cite by path", "Resume: your state file", "goal: ship it"]
    places = [started.index(part) for part in order]
    assert places == sorted(places), list(zip(order, places, strict=True))
    state = paths.manager_state_file(team_project(work).id)
    assert re.search(rf"… clipped at [\d,]+ chars; the rest is in {re.escape(str(state))}", started)


def test_a_short_board_is_shown_whole(monkeypatch: pytest.MonkeyPatch, work: Path) -> None:
    """The control: nothing is cut, and nothing says it was, where everything fits."""
    _board(work, text="short", sessions=10, tasks=6, entry="kept", entries=1)
    paths.manager_state_file(team_project(work).id).write_text("goal: g\nnext: n\n")
    for role in ("manager", "coder"):
        started = _start(monkeypatch, work, role)
        assert all(f"T{n:03d} short" in started for n in range(6))
        assert "Entry 0: kept" in started and "Fact 0: kept" in started
        assert " more" not in started.replace("more waiting", "").split("Protocol:")[0]
        assert "clipped" not in started


def test_what_was_retrieved_is_left_out_when_the_board_leaves_no_room(
    monkeypatch: pytest.MonkeyPatch, work: Path
) -> None:
    """The experiment's text may be 16,384 characters on its own. The board stays, and the
    turn's row says nothing was injected."""
    from aisquare.core.injection import build_retrieved_block
    from aisquare.services import ci_augment
    from aisquare.services import metrics as metrics_service

    _board(work, text=REALISTIC, sessions=30, tasks=60, entry="p" * 650, entries=2)
    rendered = build_retrieved_block("found " * 2_000)
    monkeypatch.setattr(
        ci_augment,
        "for_session_start",
        lambda **kwargs: ci_augment.Augmentation(
            "session_start",
            "trace-1",
            ClientReason.none,
            block=rendered.text,
            rendered=rendered,
        ),
    )
    rows: list[TurnMetric] = []
    monkeypatch.setattr(metrics_service, "open_turn", rows.append)

    started = _start(monkeypatch, work, "coder")

    assert len(started.encode("utf-8")) < LIMIT
    assert "found found" not in started
    _says_what_it_must(started, "coder")
    assert [row.injected_chars for row in rows] == [0]
    assert rows[0].rendered_chars == rendered.rendered_chars


def test_the_limit_is_the_products(work: Path) -> None:
    assert team_service.HOOK_OUTPUT_CAP == LIMIT and LIMIT - team_service.START_CAP >= 300
    assert PREFERENCES_CAP < team_service.START_CAP // 2
