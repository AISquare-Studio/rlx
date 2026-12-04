"""Kimi Code CLI's adapter (KB1, #110), without its binary: its ``config.toml`` hooks and the
home files a launch writes, its modes, its sessions, and the seams it brought to the fleet (a
resumed session that starts at rest, a transcript named only at a turn's end).

``tests/test_adapter_contract.py`` holds it to every adapter's contract, and
``tests/test_kimi_native.py`` runs the real ``kimi`` 2.9.0; these pin what is Kimi Code's own.
"""

from __future__ import annotations

import copy
import json
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from aisquare.core import agents, launch_seal
from aisquare.core.agent_adapters import get_adapter, kimi_config
from aisquare.core.agent_adapters.types import PermissionIntent
from aisquare.core.orchestrator import team_project
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, LaunchSpec
from aisquare.services import agent_events
from aisquare.services import fleet as fleet_service

KIMI = get_adapter("kimi")
CLAUDE = get_adapter("claude-code")
FIXTURE: dict[str, Any] = json.loads(
    (Path(__file__).parent / "fixtures" / "agent_events" / "kimi.json").read_text(encoding="utf-8")
)
SESSION = "session_4ce5c614-2c8a-4dec-9e61-e405f80e2c1c"

#: An operator's own ``config.toml``: a comment, settings, a table, and a hook of theirs.
THEIRS = """\
# my Kimi Code settings
default_model = "kimi-k3"
theme = "dark"

[[hooks]]
# my guard, before every Bash call
event = "PreToolUse"
matcher = "Bash"
command = "my-guard.sh"
timeout = 5

[providers.moonshot]
base_url = "https://example.invalid/v1"
"""


def _payload(event: str, cwd: Path, **changes: Any) -> dict[str, Any]:
    payload: dict[str, Any] = copy.deepcopy(FIXTURE["events"][event]["payload"])
    payload["cwd"] = str(cwd)
    payload.update(changes)
    return payload


# --- its config.toml's [[hooks]] ---------------------------------------------------------------


def test_its_hooks_are_read_as_groups_under_each_event() -> None:
    read = kimi_config.KimiHooksFile().read(THEIRS)
    assert read["hooks"] == {
        "PreToolUse": [
            {
                "hooks": [{"type": "command", "command": "my-guard.sh", "timeout": 5}],
                "matcher": "Bash",
            }
        ]
    }
    assert read["default_model"] == "kimi-k3"
    assert read["providers"] == {"moonshot": {"base_url": "https://example.invalid/v1"}}


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ('hooks = "off"\n', r"not \[\[hooks\]\] tables"),
        ('[[hooks]]\ncommand = "x"\n', "names no event"),
        ("not = = toml\n", "not valid TOML"),
    ],
)
def test_a_file_whose_hooks_cannot_be_read_is_refused(text: str, why: str) -> None:
    with pytest.raises(ValueError, match=why):
        kimi_config.KimiHooksFile().read(text)


def test_written_back_every_line_of_the_operators_stays_and_the_hooks_come_after() -> None:
    codec = kimi_config.KimiHooksFile()
    document = codec.read(THEIRS)
    document["hooks"]["Stop"] = [
        {"hooks": [{"type": "command", "command": "rlx hook event kimi", "timeout": 30}]}
    ]
    written = codec.write(THEIRS, document)
    assert written.startswith("# my Kimi Code settings\n")
    assert '[providers.moonshot]\nbase_url = "https://example.invalid/v1"\n' in written
    assert codec.read(written) == document
    tables = tomllib.loads(written)["hooks"]
    assert tables == [
        {"event": "PreToolUse", "matcher": "Bash", "command": "my-guard.sh", "timeout": 5},
        {"event": "Stop", "command": "rlx hook event kimi", "timeout": 30},
    ]


def test_a_document_that_reorders_one_events_hooks_is_written_in_its_order() -> None:
    codec = kimi_config.KimiHooksFile()
    document = codec.read(THEIRS)
    ours = {"hooks": [{"type": "command", "command": "first.sh"}]}
    document["hooks"]["PreToolUse"].insert(0, ours)
    written = codec.write(THEIRS, document)
    assert [t["command"] for t in tomllib.loads(written)["hooks"]] == ["first.sh", "my-guard.sh"]
    assert codec.read(written) == document


def test_a_crlf_file_stays_crlf() -> None:
    text = THEIRS.replace("\n", "\r\n")
    codec = kimi_config.KimiHooksFile()
    written = codec.write(text, codec.read(text))
    assert "\r\n" in written and "\n" not in written.replace("\r\n", "")
    assert codec.read(written) == codec.read(THEIRS)


def test_connect_and_disconnect_keep_the_operators_file(tmp_path: Path) -> None:
    home = tmp_path / "k"
    home.mkdir()
    (home / "config.toml").write_text(THEIRS, encoding="utf-8")
    assert agents.install_hooks("kimi", home)
    connected = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
    events = [table["event"] for table in connected["hooks"]]
    assert "PreToolUse" in events and {spec.event for spec in KIMI.capabilities.hooks} <= set(
        events
    )
    assert agents.remove_hooks("kimi", home)
    assert (home / "config.toml").read_text(encoding="utf-8") == THEIRS


def test_defaults_go_where_the_operator_set_none_and_their_own_are_kept() -> None:
    body, kept = kimi_config.with_defaults(
        THEIRS, {"theme": "light", "disable_feedback_survey": True}
    )
    assert kept == ("theme",)
    data = tomllib.loads(body)
    assert data["theme"] == "dark" and data["disable_feedback_survey"] is True
    assert "disable_feedback_survey" not in data["providers"]["moonshot"]
    assert body.startswith("# my Kimi Code settings\n")
    assert kimi_config.with_defaults(body, {"theme": "light"}) == (body, ("theme",))


def test_servers_go_into_its_mcp_json_beside_the_operators() -> None:
    theirs = json.dumps({"mcpServers": {"docs": {"command": "npx"}}, "other": 1})
    merged = json.loads(kimi_config.with_servers(theirs, {"aisquare": {"command": "rlx"}}))
    assert merged == {
        "mcpServers": {"docs": {"command": "npx"}, "aisquare": {"command": "rlx"}},
        "other": 1,
    }
    for refused in ("[]", '{"mcpServers": []}', "{"):
        with pytest.raises(ValueError):
            kimi_config.with_servers(refused, {})


def test_a_launch_writes_its_home_files_and_names_the_home(tmp_path: Path) -> None:
    home = tmp_path / "k"
    home.mkdir()
    (home / "tui.toml").write_text("cache_expiry_hint = true\n", encoding="utf-8")
    settings = {
        "config.toml": {"disable_feedback_survey": True},
        "tui.toml": {"cache_expiry_hint": False},
        "mcp.json": {"aisquare": {"command": "rlx", "args": ["mcp"]}},
    }
    part = KIMI.settings_layer(settings, tmp_path / "unused", home=home, env={}, cwd=tmp_path)
    assert part is not None and part.env == {"KIMI_CODE_HOME": str(home)}
    assert tomllib.loads((home / "config.toml").read_text())["disable_feedback_survey"] is True
    assert tomllib.loads((home / "tui.toml").read_text())["cache_expiry_hint"] is True
    assert any("cache_expiry_hint" in note for note in part.notes)
    assert json.loads((home / "mcp.json").read_text())["mcpServers"]["aisquare"]["args"] == ["mcp"]
    assert (home / ".skip-migration-from-kimi-cli").is_file()
    with pytest.raises(ValueError, match="no settings layer"):
        KIMI.settings_layer({"settings.json": {}}, tmp_path, home=home, env={}, cwd=tmp_path)


# --- its modes and sessions ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("intent", "flags"),
    [
        ("read_only:ask", ["--plan"]),
        ("read_only:auto", ["--plan", "--yolo"]),
        ("workspace:ask", []),
        ("workspace:auto", ["--yolo"]),
        ("full:ask", []),
        ("full:auto", ["--yolo"]),
        ("full:never", ["--auto"]),
    ],
)
def test_each_intent_is_its_mode(intent: str, flags: list[str]) -> None:
    assert list(KIMI.permission_args(PermissionIntent.parse(intent), "coder").args) == flags


@pytest.mark.parametrize("intent", ["read_only:never", "workspace:never"])
def test_never_ask_is_refused_short_of_full(intent: str) -> None:
    with pytest.raises(ValueError, match="Never Ask"):
        KIMI.permission_args(PermissionIntent.parse(intent), "coder")


def test_a_mode_flag_of_the_launchs_own_wins() -> None:
    intent = PermissionIntent.parse("workspace:auto")
    assert list(KIMI.permission_args(intent, "coder", ["--plan"]).args) == []


def test_it_resumes_by_its_own_id_and_forks_only_with_its_own_command() -> None:
    assert KIMI.resume_args(SESSION, None) == ["-S", SESSION]
    assert KIMI.fork_args(SESSION, None) is None
    assert KIMI.adoptable(["kimi", "--yolo", "-S", SESSION]) == SESSION
    bundle = "/usr/lib/node_modules/@moonshot-ai/kimi-code/dist/main.mjs"
    assert KIMI.adoptable(["node", bundle, "--session", SESSION]) == SESSION
    assert KIMI.adoptable(["codex", "-S", SESSION]) is None
    assert launch_seal.native_id(SESSION) == SESSION
    for refused in ("-S", "session_", "session_not-a-uuid", f"{SESSION} --auto"):
        assert launch_seal.native_id(refused) is None, refused


# --- the fleet's seams ---------------------------------------------------------------------------


@pytest.fixture
def board(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, project_capture: None) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(agents, "_home", lambda: tmp_path)
    monkeypatch.setenv("AISQUARE_HARNESS_PROBE", "0")
    monkeypatch.setenv("AISQUARE_TEAM", "1")
    monkeypatch.setenv("AISQUARE_ROLE", "coder")
    team_project(tmp_path)
    return tmp_path


@pytest.mark.parametrize(("source", "state"), [("startup", "working"), ("resume", "waiting")])
def test_a_resumed_session_starts_at_rest_and_a_new_one_with_its_first_prompt(
    board: Path, source: str, state: str
) -> None:
    """Its new session starts with its first message, which is working; a resumed one
    (``kimi -S <id>``) at launch, at rest at its prompt (``resumes_at_its_prompt``)."""
    home = board / "k"
    agent_events.handle(KIMI, _payload("SessionStart", board, source=source), home)
    key = agent_events.session_key(KIMI, home, SESSION)
    with store_session() as store:
        session = store.get_session(key)
    assert session is not None and session.state == state
    assert not CLAUDE.capabilities.resumes_at_its_prompt


def test_its_stop_names_the_transcript_its_restart_resumes(
    board: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its ``SessionStart`` and prompt name no transcript, its ``Stop`` does: the fleet row's
    launch record takes it there, so a restart resumes the session instead of starting fresh
    (``fleet._resumable``). Merged with what the start recorded; a Stop with none changes
    nothing."""
    monkeypatch.setenv("AISQUARE_FLEET_AGENT", "agt-kimi")
    record = launch_seal.LaunchRecord(
        id="agt-kimi",
        project_id=team_project(board).id,
        project_root=str(board),
        role="coder",
        agent="kimi",
        binary="kimi",
        cwd=str(board),
        spec=LaunchSpec(binary="kimi"),
    )
    assert launch_seal.write(record) is None
    home = board / "k"
    agent_events.handle(KIMI, _payload("SessionStart", board), home)
    started = launch_seal.read("agt-kimi")
    assert isinstance(started, launch_seal.LaunchRecord) and started.session is not None
    assert started.session.native_id == SESSION and started.session.transcript is None
    transcript = board / "wire.jsonl"
    agent_events.handle(KIMI, _payload("Stop", board, transcript_path=None), home)
    assert launch_seal.read("agt-kimi") == started
    # The next turn's (one turn's Stop again is a redelivery, answered as the first was).
    later = _payload("Stop", board, transcript_path=str(transcript), turn_id=1)
    agent_events.handle(KIMI, later, home)
    stopped = launch_seal.read("agt-kimi")
    assert isinstance(stopped, launch_seal.LaunchRecord) and stopped.session is not None
    assert stopped.session.transcript == str(transcript)
    assert stopped.session.native_id == SESSION
    assert stopped.session.started_at == started.session.started_at


def _placed(agent: str, pane: Mock | None = None) -> fleet_service.Placed:
    row = FleetAgent(
        id="agt-1", project_id="prj", label="coder-1", role="coder", pane_id="%1",
        cwd=Path("/repo"), agent=agent, session_id="board-1", created_at=datetime.now(UTC),
    )  # fmt: skip
    return fleet_service.Placed(
        row=row, agent=row, record=Mock(), pane=pane or Mock(), session=None
    )


@pytest.mark.parametrize(("resumed", "at_its_start"), [(True, True), (False, False)])
def test_a_resumed_replacements_prompt_waits_for_its_start(
    monkeypatch: pytest.MonkeyPatch, resumed: bool, at_its_start: bool
) -> None:
    """A restart's prompt to a resumed Kimi Code session is typed once its start has come
    (``_type_at_its_start``); a new one's is typed once its process runs, as Codex's."""
    monkeypatch.setenv("AISQUARE_TEAM", "1")
    waited: list[str] = []

    def at_start(*args: Any, **kwargs: Any) -> tuple[str, bool]:
        waited.append("start")
        return "yes", True

    monkeypatch.setattr(fleet_service, "_type_at_its_start", at_start)
    pane = Mock()
    pane.facts.return_value = None  # the plain path: no pane, nothing typed
    placed = _placed("kimi", pane)
    typed = fleet_service._type_prompt(
        placed, "go on", [], project=Mock(), session_id="board-1",
        launched=datetime.now(UTC), resumed=resumed,
    )  # fmt: skip
    assert (waited == ["start"]) is at_its_start
    assert typed == (("yes", True) if at_its_start else ("no", None))


@pytest.mark.parametrize(("agent", "settles"), [("kimi", True), ("claude-code", False)])
def test_a_start_that_comes_before_its_input_is_read_is_given_its_moment(
    monkeypatch: pytest.MonkeyPatch, agent: str, settles: bool
) -> None:
    """Kimi Code's resumed start fires at launch, while it still draws the conversation back:
    typed at once, the keys were lost (2.9.0). An agent whose box is read (Claude Code's)
    waits for its box instead, as before."""
    slept: list[float] = []
    typed: list[str] = []
    monkeypatch.setattr(fleet_service, "_sleep", slept.append)
    monkeypatch.setattr(fleet_service, "_started_since", lambda session_id, launched: True)
    monkeypatch.setattr(fleet_service, "_past_trust_prompt", lambda *a, **k: True)
    monkeypatch.setattr(fleet_service, "_at_input_box", lambda *a, **k: True)

    def typed_prompt(pane: Any, prompt: str, *args: Any, **kwargs: Any) -> tuple[str, bool]:
        typed.append(prompt)
        return "yes", True

    monkeypatch.setattr(fleet_service, "_typed_prompt", typed_prompt)
    pane = Mock()
    pane.facts.return_value = SimpleNamespace(dead=False)
    placed = _placed(agent)
    result = fleet_service._type_at_its_start(
        pane, placed.agent, get_adapter(agent), "go on", [], Mock(), "board-1",
        datetime.now(UTC),
    )  # fmt: skip
    assert result == ("yes", True) and typed == ["go on"]
    assert slept == ([fleet_service._PROMPT_SETTLE] if settles else [])
