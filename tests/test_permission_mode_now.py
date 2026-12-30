"""What a restart does to the permission mode an agent is in (``AgentScreen.mode_now``), asked of
each agent's own screen and records: a switch to the one model for every agent (UM1) moves no
agent that would come back in another. Claude Code's rows are 2.1.358's, Codex's the ones the
dialog guard's tests recorded, Kimi Code's as its source draws them."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.agent_adapters import adapters, get_adapter
from aisquare.core.agent_adapters.types import ModeNow, RunningSession, screen_of
from tests.captain_screens import INPUT_BOX, REAL_CHOOSER
from tests.test_nothing_rlx_types_goes_into_a_dialog import CODEX_FOOTERS

STARTED = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)
PLAN = ModeNow(lost="it is in plan mode")
CHANGED = ModeNow(lost="its permission mode was changed in its window")
KIMI_SCREENS = json.loads(
    (Path(__file__).parent / "fixtures" / "agent_screens" / "kimi.json").read_text("utf-8")
)


def _at(minutes: int) -> str:
    return (STARTED + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


def _lines(path: Path, records: Sequence[Mapping[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
    return path


def _ask(
    agent: str,
    rows: Sequence[str],
    *,
    launched: Sequence[str] = (),
    recorded: str | None = None,
    transcript: Path | None = None,
    home: Path = Path("nowhere"),
) -> ModeNow:
    asks = screen_of(get_adapter(agent)).mode_now
    assert asks is not None
    session = RunningSession(launched, recorded, home, "session_1", transcript, STARTED)
    return asks(rows, session)


# --- Claude Code ---------------------------------------------------------------------------------


def _claude(footer: str) -> list[str]:
    return [*INPUT_BOX[:3], footer]


def _prompts(tmp_path: Path, *modes: tuple[int, str]) -> Path:
    records: list[dict[str, Any]] = []
    for minutes, mode in modes:
        records.append({"type": "permission-mode", "permissionMode": mode})
        prompt = {"role": "user", "content": "go on"}
        stamp = _at(minutes)
        records.append(
            {"type": "user", "permissionMode": mode, "timestamp": stamp, "message": prompt}
        )
    return _lines(tmp_path / "session.jsonl", records)


AUTO, MANUAL = "  ⏵⏵ auto mode on (shift+tab to cycle)", "  ⏸ manual mode on · ? for shortcuts"
EDITS, PLANS = "  ⏵⏵ accept edits on (shift+tab to cycle)", "  ⏸ plan mode on (shift+tab to cycle)"
BYPASS = "  ⏵⏵ bypass permissions on (shift+tab to cycle)"
DONT_ASK = "  ⏵⏵ don't ask on (shift+tab to cycle)"


@pytest.mark.parametrize(
    ("footer", "asked", "prompted", "now"),
    [
        (AUTO, "auto", ("auto",), ModeNow()),
        (AUTO, "auto", (), ModeNow()),
        (BYPASS, "bypassPermissions", ("bypassPermissions",), ModeNow()),
        (DONT_ASK, "dontAsk", ("dontAsk",), ModeNow()),
        (MANUAL, "default", ("default",), ModeNow()),
        (MANUAL, None, ("default",), ModeNow()),
        (PLANS, "auto", ("auto",), PLAN),
        (PLANS, "plan", ("plan",), PLAN),
        (EDITS, "auto", ("auto",), CHANGED),
        (EDITS, "auto", (), CHANGED),
        (AUTO, "auto", ("plan", "auto"), CHANGED),
        (MANUAL, None, ("acceptEdits",), CHANGED),
        # The account has no auto: Claude Code began in manual by itself, and stays in it.
        (MANUAL, "auto", ("manual",), ModeNow(passes="manual")),
        (MANUAL, "auto", ("default", "default"), ModeNow(passes="manual")),
        (EDITS, "auto", ("acceptEdits",), ModeNow(passes="acceptEdits")),
        # No footer names one (a status line of one's own): the last prompt says it.
        ("  my status line", "auto", ("auto", "plan"), PLAN),
        ("  my status line", "auto", ("auto", "acceptEdits"), CHANGED),
        ("  my status line", "auto", ("auto",), ModeNow()),
        ("  my status line", "auto", (), ModeNow()),
    ],
)
def test_claude_code_comes_back_in_the_mode_its_window_began_in(
    tmp_path: Path, footer: str, asked: str | None, prompted: tuple[str, ...], now: ModeNow
) -> None:
    file = _prompts(tmp_path, *enumerate(prompted, start=1)) if prompted else None
    for launched, recorded in (((), asked), (("claude", "--permission-mode", asked or ""), None)):
        given = launched if asked else ()
        assert _ask("claude-code", _claude(footer), launched=given, recorded=recorded,
                    transcript=file) == now  # fmt: skip


def test_a_mode_from_before_its_window_was_started_says_nothing_of_it(tmp_path: Path) -> None:
    file = _prompts(tmp_path, (-60, "plan"), (-30, "manual"), (5, "auto"))
    assert _ask("claude-code", _claude(AUTO), recorded="auto", transcript=file) == ModeNow()


def test_words_in_a_draft_or_a_reply_are_no_mode() -> None:
    rows = ["⏺ I turned ⏸ plan mode on (shift+tab)", *_claude(AUTO)]
    assert _ask("claude-code", rows, recorded="auto") == ModeNow()
    assert _ask("claude-code", REAL_CHOOSER, recorded="auto") == ModeNow(), "no box is drawn"


# --- Codex ---------------------------------------------------------------------------------------


def _codex(*footer: str) -> list[str]:
    return ["• Done.", "", "\u203a ", "", *footer]


@pytest.mark.parametrize("footer", CODEX_FOOTERS)
def test_codex_names_its_plan_mode_under_its_composer(footer: str) -> None:
    said = _ask("codex", _codex(*CODEX_FOOTERS[footer]))
    assert said == (PLAN if footer.startswith("Plan mode") else ModeNow())


def test_plan_mode_in_a_codex_reply_is_no_mode() -> None:
    rows = ["  Plan mode (⇧tab to cycle)", "", *_codex(*CODEX_FOOTERS["plain"])]
    assert _ask("codex", rows) == ModeNow()


def _turns(tmp_path: Path, *turns: tuple[int, str, str]) -> Path:
    return _lines(
        tmp_path / "rollout.jsonl",
        [
            {
                "type": "turn_context",
                "timestamp": _at(minutes),
                "payload": {"approval_policy": policy, "sandbox_policy": {"type": sandbox}},
            }
            for minutes, policy, sandbox in turns
        ],
    )


@pytest.mark.parametrize(
    ("turns", "now"),
    [
        ((), ModeNow()),
        (((1, "never", "workspace-write"),), ModeNow()),
        (((1, "never", "workspace-write"), (2, "never", "workspace-write")), ModeNow()),
        (((1, "never", "workspace-write"), (2, "on-request", "workspace-write")), CHANGED),
        (((1, "never", "workspace-write"), (2, "never", "danger-full-access")), CHANGED),
        # What it ran before this window was started is no change in it.
        (((-9, "on-request", "read-only"), (2, "never", "workspace-write")), ModeNow()),
    ],
)
def test_codex_approvals_changed_since_its_start_would_be_lost(
    tmp_path: Path, turns: tuple[tuple[int, str, str], ...], now: ModeNow
) -> None:
    file = _turns(tmp_path, *turns)
    assert _ask("codex", _codex(*CODEX_FOOTERS["plain"]), transcript=file) == now


# --- Kimi Code -----------------------------------------------------------------------------------


def _kimi(footer: str) -> list[str]:
    [idle] = [one for one in KIMI_SCREENS["not_dialogs"] if one["what"].startswith("its empty prompt, fresh")]  # noqa: E501  # fmt: skip
    rows = list(idle["rows"])
    at = next(i for i, row in enumerate(rows) if row.strip().startswith("native-fixture thinking"))
    return [*rows[:at], footer, *rows[at + 1 :]]


@pytest.mark.parametrize(
    ("footer", "now"),
    [
        ("native-fixture thinking  /work/repo  master", ModeNow()),
        ("Never Ask  native-fixture thinking  /work/repo", ModeNow()),
        ("plan  native-fixture thinking  /work/repo", PLAN),
        ("Never Ask plan  native-fixture thinking  /work/repo", PLAN),
        ("Ask When Needed plan  native-fixture thinking  /work/repo", PLAN),
        ("native-fixture thinking  /work/plan  plan", ModeNow()),
    ],
)
def test_kimi_code_names_its_plan_mode_first_under_its_box(footer: str, now: ModeNow) -> None:
    assert _ask("kimi", _kimi(footer)) == now


def test_no_recorded_kimi_screen_reads_as_plan_mode() -> None:
    for one in (*KIMI_SCREENS["dialogs"], *KIMI_SCREENS["not_dialogs"]):
        assert _ask("kimi", one["rows"]) == ModeNow(), one["what"]


@pytest.mark.parametrize(
    ("flag", "mode", "now"),
    [
        ("--auto", None, ModeNow()),
        ("--auto", "auto", ModeNow()),
        ("--auto", "manual", CHANGED),
        ("--yolo", "auto", CHANGED),
        (None, "yolo", ModeNow()),  # resumed with no flag, a session keeps its own
    ],
)
def test_a_kimi_mode_changed_since_its_start_would_be_lost(
    tmp_path: Path, flag: str | None, mode: str | None, now: ModeNow
) -> None:
    if mode is not None:
        set_mode = {"type": "permission.set_mode", "agentId": "main", "mode": mode}
        _lines(tmp_path / "sessions/repo/session_1/agents/main/wire.jsonl", [set_mode])
    launched = ["kimi", *([flag] if flag else [])]
    rows = _kimi("native-fixture thinking  /work/repo")
    assert _ask("kimi", rows, launched=launched, home=tmp_path) == now


def test_every_agent_rlx_runs_answers() -> None:
    assert [each.id for each in adapters() if screen_of(each).mode_now is None] == []
