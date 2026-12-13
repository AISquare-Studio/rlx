"""#93: ``fleet pause <label>`` pauses ONE agent, as the fleet view's Pause does (rlx.app).

``fleet_service.pause_agent`` for that label, the project's ``fleet-paused`` signal left as it
is, and ``fleet stop <label>``'s receipt under ``--json``; ``fleet restart <label>`` resumes it.
Driven over the fleet's fake tmux, with tests/test_fleet_pause_resume.py's two projects (a
manager and a coder each, the coder holding a task). Without a label, ``fleet pause`` is the
fleet's pause it was: tests/test_fleet_pause_resume.py holds it.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.services import fleet as fleet_service
from tests.test_fleet_pause_resume import (  # noqa: F401 - the fixtures, by name
    Fleet,
    _coder_label,
    _row,
    _states,
    _task,
    fleet,
    tmux,
)
from tests.test_fleet_service import FakeTmux, _with_transcript


def _coder(of: Fleet, name: str) -> Any:
    return of.agents[_coder_label(of, name)]


def _rlx(*argv: str) -> Any:
    return CliRunner().invoke(app, list(argv))


def test_a_label_pauses_that_agent_alone_and_sets_no_signal(
    fleet: Fleet,  # noqa: F811
) -> None:
    coder = _coder(fleet, "alpha")

    paused = _rlx("--json", "fleet", "pause", coder.label, "-P", fleet.alpha.id)

    assert paused.exit_code == 0, paused.output
    receipt = json.loads(paused.stdout)
    assert set(receipt) == {"agent", "claims_released", "release_failed", "killed", "marked_only"}
    assert receipt["agent"]["id"] == coder.id and receipt["agent"]["paused_at"] is not None
    assert not fleet_service.is_paused(fleet.alpha), "a label's pause sets no signal"
    assert _states(fleet.alpha) == {"manager": "working", coder.label: "paused"}
    listed = json.loads(_rlx("--json", "fleet", "ls", "--all", "-P", fleet.alpha.id).stdout)
    states = {row["agent"]["label"]: row["state"] for row in listed["agents"]}
    assert states[coder.label] == "paused"
    assert _states(fleet.beta)[_coder(fleet, "beta").label] == "working"  # nothing else


def test_restart_brings_it_back_under_its_label_with_its_session(
    fleet: Fleet,  # noqa: F811
    tmp_path: Path,
) -> None:
    coder = _coder(fleet, "alpha")
    transcript = tmp_path / f"{coder.session_id}.jsonl"
    transcript.write_text('{"type":"user"}\n', encoding="utf-8")
    _with_transcript(coder, transcript)  # what it said, for --resume to carry on from
    assert _rlx("fleet", "pause", coder.label, "-P", fleet.alpha.id).exit_code == 0

    restarted = _rlx("--json", "fleet", "restart", coder.label, "-P", fleet.alpha.id)

    assert restarted.exit_code == 0, restarted.output
    receipt = json.loads(restarted.stdout)
    assert receipt["replaced"]["id"] == coder.id
    assert receipt["started"]["label"] == coder.label
    assert receipt["resumed"] is True
    assert receipt["started"]["session_id"] == coder.session_id
    assert _task(fleet.tasks["alpha"]).claimed_by == receipt["started"]["session_id"]
    assert _states(fleet.alpha)[coder.label] != "paused"


def test_a_label_that_is_not_running_is_no_such_agent(
    fleet: Fleet,  # noqa: F811
) -> None:
    refused = _rlx("--json", "fleet", "pause", "nobody-here", "-P", fleet.alpha.id)

    assert refused.exit_code == 1, refused.output
    payload = json.loads(refused.stdout)
    assert payload["error"] == "no_such_agent", payload
    assert "nobody-here" in payload["detail"]


def test_what_else_pause_agent_refuses_is_fleet_error(
    fleet: Fleet,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise fleet_service.FleetError("coder-1 is being handed over to another account")

    monkeypatch.setattr(fleet_service, "pause_agent", refuse)

    refused = _rlx("--json", "fleet", "pause", "coder-1", "-P", fleet.alpha.id)

    assert refused.exit_code == 1, refused.output
    assert json.loads(refused.stdout)["error"] == "fleet_error"


@pytest.mark.parametrize(
    "flags",
    [["--all"], ["--group", "work"], ["--managers"]],
    ids=["--all", "--group", "--managers"],
)
def test_a_label_with_a_fleets_flag_is_a_usage_error(flags: list[str]) -> None:
    result = _rlx("fleet", "pause", "coder-1", *flags)

    assert result.exit_code == 2, result.output


def test_force_without_a_label_is_a_usage_error() -> None:
    assert _rlx("fleet", "pause", "--force").exit_code == 2


def test_force_and_as_reach_pause_agent(
    fleet: Fleet,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[dict[str, Any]] = []
    real = fleet_service.pause_agent

    def spy(project: Any, label: str, **kwargs: Any) -> Any:
        asked.append({"project": project.id, "label": label, **kwargs})
        return real(project, label, **kwargs)

    monkeypatch.setattr(fleet_service, "pause_agent", spy)
    coder = _coder(fleet, "alpha")

    result = _rlx("fleet", "pause", coder.label, "-P", fleet.alpha.id, "--force", "--as", "mgr-1")

    assert result.exit_code == 0, result.output
    assert asked == [{"project": fleet.alpha.id, "label": coder.label, "actor": "mgr-1",
                      "force": True}]  # fmt: skip
    assert "fleet restart" in " ".join(result.stdout.split())  # the way back, named


def test_its_row_and_claims_are_what_the_fleet_views_pause_leaves(
    fleet: Fleet,  # noqa: F811
) -> None:
    """The same fixture through the CLI (alpha's coder) and through the call the fleet view's
    Pause makes (``cli.ui.views.agent.start_pause``: beta's coder): the same row and claim."""
    by_cli, by_view = _coder(fleet, "alpha"), _coder(fleet, "beta")

    assert _rlx("fleet", "pause", by_cli.label, "-P", fleet.alpha.id).exit_code == 0
    fleet_service.pause_agent(
        fleet_service.project_of(by_view), by_view.label, agent_id=by_view.id, actor="user"
    )

    def kept(agent: Any, task_name: str) -> tuple[Any, ...]:
        row, task = _row(agent.id), _task(fleet.tasks[task_name])
        return (
            row.ended_by,
            row.paused_at is not None,
            row.exit_status,
            task.status,
            task.claimed_by == agent.session_id,
        )

    assert kept(by_cli, "alpha") == kept(by_view, "beta")
    assert kept(by_cli, "alpha")[1], "paused"


def test_a_label_pause_leaves_no_auto_park_mark_so_a_tell_never_wakes_it(
    fleet: Fleet,  # noqa: F811
    tmux: FakeTmux,  # noqa: F811
) -> None:
    """AS1 (0.10.4): only auto-stop's park wakes when told. A person's pause of one agent is
    no park: no mark is left, and a tell starts nothing, the row staying paused."""
    from aisquare.core.store import store_session

    coder = _coder(fleet, "alpha")
    assert _rlx("--json", "fleet", "pause", coder.label, "-P", fleet.alpha.id).exit_code == 0
    with store_session() as store:
        assert fleet_service.auto_parked(store, _row(coder.id)) is None
        assert store.get_meta(fleet_service.auto_parked_key(coder.id)) is None
    windows = len(tmux.spawned)

    with contextlib.suppress(fleet_service.FleetError):
        fleet_service.tell(fleet.alpha, coder.label, "wake up")

    assert len(tmux.spawned) == windows, "nothing was started"
    assert _states(fleet.alpha)[coder.label] == "paused"
    assert _row(coder.id).paused_at is not None


def test_the_versioned_form_of_a_label_pause_is_refused_before_it_runs(
    fleet: Fleet,  # noqa: F811
) -> None:
    """``fleet pause`` has no v1 form: under ``--schema-version 1`` it is refused before it
    runs, ``no_versioned_form``, exit 70, the agent left running."""
    coder = _coder(fleet, "alpha")

    refused = _rlx(
        "--json", "--schema-version", "1", "fleet", "pause", coder.label, "-P", fleet.alpha.id
    )

    assert refused.exit_code == 70, refused.output
    document = json.loads(refused.stdout)
    assert document["schema_version"] == 1 and document["ok"] is False
    assert document["error"]["code"] == "no_versioned_form"
    assert _states(fleet.alpha)[coder.label] == "working", "it never ran"
