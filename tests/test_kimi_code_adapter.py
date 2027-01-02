"""Kimi Code CLI's adapter (KB1, #110), without its binary: its ``config.toml`` hooks and the
home files a launch writes, its modes, its sessions, and the seams it brought to the fleet (a
resumed session that starts at rest, a transcript named only at a turn's end).

``tests/test_adapter_contract.py`` holds it to every adapter's contract, and
``tests/test_kimi_native.py`` runs the real ``kimi`` 2.9.0; these pin what is Kimi Code's own.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, call

import pytest

from aisquare.core import agents, kimi_accounts, launch_seal, prompt_origin
from aisquare.core.agent_adapters import get_adapter, kimi, kimi_asks, kimi_config
from aisquare.core.agent_adapters.types import PermissionIntent
from aisquare.core.orchestrator import team_project
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, LaunchSpec
from aisquare.services import agent_events, delivery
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


def _launch(home: Path, tmp_path: Path) -> None:
    """A fleet launch's settings written into ``home``, as a spawn writes them in an account's
    that rlx made."""
    settings = {"config.toml": kimi.CONFIG_DEFAULTS, "tui.toml": kimi.TUI_DEFAULTS}
    KIMI.settings_layer(settings, tmp_path / "unused", home=home, env={}, cwd=tmp_path)


def test_a_hook_whose_rlx_is_away_for_a_moment_is_no_hooks_no(tmp_path: Path) -> None:
    """Kimi Code takes a hook that ends with 2 for its no: a prompt is blocked (2.9.0 then never
    ends the turn), a ``Stop`` sends the agent round again. 2 is how Python ends on a script that
    is away, as ``bin/aisquare`` is while rlx is replaced, so no hook runs it: each runs this
    interpreter's ``-m aisquare``, which ends with 1 where the module is away."""
    home = tmp_path / "kimi"
    home.mkdir()
    assert agents.install_hooks("kimi", home)
    hooks = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))["hooks"]
    assert {hook["event"] for hook in hooks} >= {"SessionStart", "UserPromptSubmit", "Stop"}
    for hook in hooks:
        program, *args = agents._split_command(hook["command"])  # as its shell splits it
        module = args.index("-m")
        assert program == sys.executable and args[module + 1] == "aisquare", hook
        assert "-P" in args[:module], "a project's own aisquare folder is never run"
        assert ("-E" in args[:module]) == (kimi_asks.HOOK in args), hook

    wrapped = f"{sys.executable} -P tap.py log -m aisquare hook agent-event --agent kimi"
    spec = next(spec for spec in kimi.KimiAdapter().capabilities.hooks if spec.event == "Stop")
    assert get_adapter("kimi").hook_entry(spec, wrapped)["command"] == wrapped, "a module already"

    prompt = next(hook for hook in hooks if hook["event"] == "UserPromptSubmit")
    ours = agents.quote_hook_word(sys.executable)
    assert prompt["command"].startswith(f"{ours} ")
    line = (
        f"{ours} -S{prompt['command'].removeprefix(ours)}"  # -S: no site-packages, so no aisquare
    )
    env = {name: value for name, value in os.environ.items() if name != "PYTHONPATH"}
    away = subprocess.run(  # by the system's shell, as Kimi Code runs it: cmd.exe on Windows
        line, shell=True, cwd=tmp_path, env=env, capture_output=True, timeout=60
    )
    assert away.returncode == 1 and b"No module named aisquare" in away.stderr


def test_disconnect_takes_back_the_launch_settings_and_leaves_the_operators_files(
    tmp_path: Path,
) -> None:
    """A launch's settings are marked rlx's where it writes them, and a disconnect takes them
    back out: the operator's files read as they did before connect, byte for byte."""
    home = tmp_path / "k"
    home.mkdir()
    (home / "config.toml").write_text(THEIRS, encoding="utf-8")
    (home / "tui.toml").write_text('# mine\ntheme = "dark"\n', encoding="utf-8")
    assert agents.install_hooks("kimi", home)
    _launch(home, tmp_path)
    for name in ("config.toml", "tui.toml"):
        assert kimi_config.LAUNCH_MARK in (home / name).read_text(encoding="utf-8")
    assert agents.remove_hooks("kimi", home)
    assert (home / "config.toml").read_text(encoding="utf-8") == THEIRS
    assert (home / "tui.toml").read_text(encoding="utf-8") == '# mine\ntheme = "dark"\n'
    assert not (home / kimi.NO_MIGRATION).exists()  # the launch made it: it goes


@pytest.mark.parametrize(
    ("config", "tui"),
    [
        pytest.param(THEIRS.replace("\n", "\r\n"), '# mine\r\ntheme = "dark"\r\n', id="CRLF"),
        pytest.param(THEIRS, 'theme = "dark"', id="no last new line"),
        pytest.param(
            'theme = "dark"\r\n\r\n[x]\r\ny = 1\r\n', "# only a comment", id="CRLF, table"
        ),
    ],
)
def test_disconnect_gives_back_the_operators_files_byte_for_byte_whatever_their_line_ends(
    tmp_path: Path, config: str, tui: str
) -> None:
    """Connect, a launch, disconnect: each file is the operator's bytes again, its ``\\r\\n``
    line ends and a last line with no new line as they were (tester-km1's review of round 3)."""
    home = tmp_path / "k"
    home.mkdir()
    (home / "config.toml").write_bytes(config.encode("utf-8"))
    (home / "tui.toml").write_bytes(tui.encode("utf-8"))
    (home / kimi.NO_MIGRATION).write_bytes(b"")  # the operator's own: it stays
    assert agents.install_hooks("kimi", home)
    _launch(home, tmp_path)
    if "\r\n" in config:
        written = (home / "config.toml").read_bytes()
        assert b"\r\n" in written and b"\n" not in written.replace(b"\r\n", b"")
    assert agents.remove_hooks("kimi", home)
    assert (home / "config.toml").read_bytes() == config.encode("utf-8")
    assert (home / "tui.toml").read_bytes() == tui.encode("utf-8")
    assert (home / kimi.NO_MIGRATION).is_file()


def test_disconnect_removes_the_files_connect_and_a_launch_made(tmp_path: Path) -> None:
    """Connect made ``config.toml`` and a launch made ``tui.toml`` and the migration marker,
    in a home that had none: a disconnect leaves the home as it found it, no empty file
    behind (tester-km1's review of round 3). Kimi Code's ask rule, which stands beside the
    hooks, goes with them."""
    home = tmp_path / "k"
    home.mkdir()
    assert agents.install_hooks("kimi", home)
    _launch(home, tmp_path)
    made = sorted(path.name for path in home.iterdir())
    assert {"config.toml", "tui.toml", kimi.NO_MIGRATION} <= set(made), made
    (home / kimi_accounts.PROFILE_FILE).write_text('{"name": "me"}', encoding="utf-8")  # its list's
    assert agents.remove_hooks("kimi", home)
    left = [path.name for path in home.iterdir() if path.name not in {"mcp.json"}]
    assert left == [], left


def test_disconnect_keeps_a_file_a_launch_made_that_the_operator_wrote_in(tmp_path: Path) -> None:
    home = tmp_path / "k"
    home.mkdir()
    assert agents.install_hooks("kimi", home)
    _launch(home, tmp_path)
    tui = home / "tui.toml"
    tui.write_bytes(tui.read_bytes() + b'theme = "dark"\n')
    (home / kimi.NO_MIGRATION).write_bytes(b"x")
    assert agents.remove_hooks("kimi", home)
    assert tui.read_bytes() == b'theme = "dark"\n'
    assert (home / kimi.NO_MIGRATION).read_bytes() == b"x"


def test_disconnect_keeps_a_launch_setting_the_operator_set_or_changed(tmp_path: Path) -> None:
    home = tmp_path / "k"
    home.mkdir()
    (home / "config.toml").write_text("disable_feedback_survey = true\n", encoding="utf-8")
    changed = f"cache_expiry_hint = true  # {kimi_config.LAUNCH_MARK}\n"
    (home / "tui.toml").write_text(changed, encoding="utf-8")
    assert agents.install_hooks("kimi", home)
    _launch(home, tmp_path)
    assert agents.remove_hooks("kimi", home)
    assert (home / "config.toml").read_text(encoding="utf-8") == "disable_feedback_survey = true\n"
    assert (home / "tui.toml").read_text(encoding="utf-8") == changed


@pytest.mark.parametrize(
    "theirs",
    [
        'theme = "dark"',
        'theme = "dark"\r\n',
        "",
        "# only a comment",
        "\n\n",
        "[x]\ny = 1",
        "a = 1\r\n\r\n[x]\r\ny = 1\r\n",
        "a = 1\r\nb = 2\n[x]\r\ny = 1",
    ],
)
def test_a_launchs_marked_lines_come_out_as_they_went_in(theirs: str) -> None:
    """Put first in the file, rlx's lines come out leaving the operator's bytes: a last line
    with no new line, ``\\r\\n`` line ends or both kinds, an empty file, a table first."""
    defaults = {"disable_feedback_survey": True, "other": 1}
    marked, _ = kimi_config.with_defaults(theirs, defaults, mark=True)
    assert marked.startswith(f"disable_feedback_survey = true  # {kimi_config.LAUNCH_MARK}")
    assert ("\r\n" in marked) == ("\r\n" in theirs)
    assert kimi_config.without_defaults(marked, defaults) == theirs


def test_without_defaults_takes_only_rlxs_marked_lines_before_the_first_table() -> None:
    marked, _ = kimi_config.with_defaults(THEIRS, {"disable_feedback_survey": True}, mark=True)
    assert kimi_config.without_defaults(marked, {"disable_feedback_survey": True}) == THEIRS
    crlf = marked.replace("\n", "\r\n")
    assert kimi_config.without_defaults(crlf, {"disable_feedback_survey": True}) == (
        THEIRS.replace("\n", "\r\n")
    )
    in_a_table = f"[x]\ndisable_feedback_survey = true  # {kimi_config.LAUNCH_MARK}\n"
    assert kimi_config.without_defaults(in_a_table, {"disable_feedback_survey": True}) == (
        in_a_table
    )
    with pytest.raises(ValueError):
        kimi_config.without_defaults("x = [", {"disable_feedback_survey": True})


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
        ("read_only:ask", []),
        ("read_only:auto", ["--yolo"]),
        ("read_only:never", ["--auto"]),
        ("workspace:ask", []),
        ("workspace:auto", ["--yolo"]),
        ("full:ask", []),
        ("full:auto", ["--yolo"]),
        ("full:never", ["--auto"]),
    ],
)
def test_each_intent_is_its_mode(intent: str, flags: list[str]) -> None:
    assert list(KIMI.permission_args(PermissionIntent.parse(intent), "coder").args) == flags


def test_never_ask_is_refused_for_a_workspace_it_does_not_keep_to() -> None:
    with pytest.raises(ValueError, match="Never Ask"):
        KIMI.permission_args(PermissionIntent.parse("workspace:never"), "coder")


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


# --- an intent that asks never runs looser (the #110 reopen) -------------------------------

MODE_LINE = 'default_permission_mode = "{}"  # set by its web settings\n'


@pytest.fixture
def no_machine_policy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Its machine's policy folder, empty, under this test's: never the real one's."""
    from aisquare.core.agent_adapters import kimi

    root = tmp_path / "machine"
    monkeypatch.setattr(kimi, "_machine_policy", lambda: root)
    return root


def _kimi_home(tmp_path: Path, config: str | None) -> Path:
    home = tmp_path / "kimi-home"
    home.mkdir(parents=True, exist_ok=True)
    if config is not None:
        (home / "config.toml").write_text(config, encoding="utf-8")
    return home


@pytest.mark.parametrize("mode", ["auto", "yolo"])
@pytest.mark.parametrize("intent", ["workspace:ask", "read_only:ask", "full:ask"])
def test_an_intent_that_asks_reads_its_homes_mode_and_finds_it_looser(
    tmp_path: Path, no_machine_policy: Path, mode: str, intent: str
) -> None:
    """2.9.0 starts in its home's ``default_permission_mode`` when no ``--yolo`` or ``--auto``
    names one (``--plan`` is beside one): the tester's p1f (``auto``, Never Ask) and p9
    (``--plan``, Never Ask plan) ran a write unasked. ``auto`` and ``yolo`` are each looser,
    named as the file spells them, with the line that asks."""
    from aisquare.core.agent_adapters.types import LooserMode

    home = _kimi_home(tmp_path, MODE_LINE.format(mode) + THEIRS)
    args = KIMI.permission_args(PermissionIntent.parse(intent), "coder").args
    assert KIMI.home_mode is not None
    assert KIMI.home_mode.looser(home, args) == LooserMode(
        f'default_permission_mode = "{mode}"',
        home / "config.toml",
        pinnable=True,
        asking='default_permission_mode = "manual"',
    )


@pytest.mark.parametrize(
    ("config", "args"),
    [
        (None, []),  # no file: Always Ask
        (THEIRS, ["--plan"]),  # no key: Always Ask
        (MODE_LINE.format("manual"), []),
        (MODE_LINE.format("auto"), ["--yolo"]),  # a mode of its own: the home's is not read
        (MODE_LINE.format("yolo"), ["--plan", "--yolo"]),
        (MODE_LINE.format("yolo"), ["--auto"]),
        (MODE_LINE.format("auto"), ["-y"]),
    ],
)
def test_a_home_that_asks_or_a_mode_of_its_own_is_not_looser(
    tmp_path: Path, no_machine_policy: Path, config: str | None, args: list[str]
) -> None:
    assert KIMI.home_mode is not None
    assert KIMI.home_mode.looser(_kimi_home(tmp_path, config), args) is None


def test_its_pin_sets_the_mode_to_ask_in_place_and_keeps_every_other_line(
    tmp_path: Path, no_machine_policy: Path
) -> None:
    """In a slot rlx made: the one line set to ``manual`` where it was, its comment gone with
    it, every other line (the operator's hooks among them) as it was; the note names the file
    and what it had. Once set, the home asks."""
    before = MODE_LINE.format("yolo") + THEIRS
    home = _kimi_home(tmp_path, before)
    assert KIMI.home_mode is not None

    said = KIMI.home_mode.pin(home)

    after = (home / "config.toml").read_text(encoding="utf-8")
    assert after == 'default_permission_mode = "manual"\n' + THEIRS
    assert said == (
        f"Kimi Code in this slot was set to Ask When Needed (yolo) ({home / 'config.toml'}); rlx "
        "made the slot, so it set it to Always Ask, which this launch's intent asks for"
    )
    assert KIMI.home_mode.looser(home, []) is None


def test_with_value_sets_a_top_level_key_before_any_table_and_refuses_one_it_cannot_keep() -> None:
    with_value = kimi_config.with_value
    assert with_value("", "k", "v") == 'k = "v"\n'
    assert with_value('a = 1\n[t]\nk = "x"\n', "k", "v") == 'a = 1\nk = "v"\n\n[t]\nk = "x"\n'
    assert with_value('a = 1\r\nk = "x"\r\n', "k", "v") == 'a = 1\r\nk = "v"\r\n'
    assert with_value("\"k\" = 'x'\n", "k", "v") == 'k = "v"\n'
    with pytest.raises(ValueError, match="not set on a line of its own"):
        with_value('k = """\nx"""\n', "k", "v")
    with pytest.raises(ValueError, match="not valid TOML"):
        with_value("k = ", "k", "v")


@pytest.mark.parametrize(
    ("files", "found"),
    [
        ({"config.toml": MODE_LINE.format("yolo")}, ("config.toml", '= "yolo"')),
        (  # the last of config.d wins
            {
                "config.toml": MODE_LINE.format("manual"),
                "config.d/10-a.toml": MODE_LINE.format("auto"),
                "config.d/20-b.toml": MODE_LINE.format("yolo"),
            },
            ("config.d/20-b.toml", '= "yolo"'),
        ),
        (
            {"policy.toml": '[permission]\nallowed_modes = ["yolo", "auto"]\n'},
            ("policy.toml", 'allowed_modes = ["yolo", "auto"]'),
        ),
        ({"policy.toml": '[permission]\nallowed_modes = ["yolo", "manual"]\n'}, None),
        ({"config.d/10-a.toml": MODE_LINE.format("manual")}, None),
        ({"config.toml": "not toml ["}, None),  # Kimi Code refuses to start on it
    ],
)
def test_its_machines_policy_overrides_every_home_and_is_never_pinned(
    tmp_path: Path, no_machine_policy: Path, files: dict[str, str], found: tuple[str, str] | None
) -> None:
    """Its managed policy (``/etc/kimi/code`` on Linux, read on 2.9.0) pins a mode over every
    home's and every flag's: looser there is ``pinnable`` false, whatever the home says."""
    for name, text in files.items():
        (no_machine_policy / name).parent.mkdir(parents=True, exist_ok=True)
        (no_machine_policy / name).write_text(text, encoding="utf-8")
    home = _kimi_home(tmp_path, MODE_LINE.format("manual"))
    assert KIMI.home_mode is not None

    looser = KIMI.home_mode.looser(home, ["--plan"])

    if found is None:
        assert looser is None
        return
    assert looser is not None and not looser.pinnable
    assert looser.path == no_machine_policy / found[0]
    assert found[1] in looser.setting, looser


def test_a_kimi_spawn_on_a_home_of_yours_that_would_not_ask_is_refused_naming_file_and_line(
    tmp_path: Path, no_machine_policy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fleet's gate with Kimi Code's own reading (KB1 has no Kimi slots: every home is
    yours): refused, the file unwritten; as a slot rlx made, set to ask with the note."""
    home = _kimi_home(tmp_path, MODE_LINE.format("auto") + THEIRS)
    args = KIMI.permission_args(PermissionIntent.parse("workspace:ask"), "coder").args

    with pytest.raises(fleet_service.FleetError) as refused:
        fleet_service._asks_as_its_intent_says(KIMI, home, args, [])

    assert str(refused.value) == (
        "Kimi Code would run this launch without asking what its intent asks: "
        f'{home / "config.toml"} sets default_permission_mode = "auto", in a home of yours '
        "that rlx does not write at a launch, and Kimi Code starts in that mode when no flag "
        'names one — nothing was started; with default_permission_mode = "manual" there, or '
        "the line taken out, it asks"
    )
    assert (home / "config.toml").read_text(encoding="utf-8") == MODE_LINE.format("auto") + THEIRS
    fleet_service._asks_as_its_intent_says(CLAUDE, home, [], [])  # no home_mode: not read

    from aisquare.core import claude_accounts

    monkeypatch.setattr(claude_accounts, "managed_slot", lambda h, a: 2)
    notes: list[str] = []
    fleet_service._asks_as_its_intent_says(KIMI, home, args, notes)
    assert notes and "so it set it to Always Ask, which this launch's" in notes[0], notes
    assert 'default_permission_mode = "manual"\n' in (home / "config.toml").read_text("utf-8")


# --- every spelling of the mode, a typed command, a resumed mode (the #110 round-3 reopen) --

CAMEL = 'defaultPermissionMode = "{}"\n'


@pytest.mark.parametrize(
    ("lines", "found"),
    [
        (CAMEL.format("auto"), 'defaultPermissionMode = "auto"'),
        ('default_permissionMode = "yolo"\n', 'default_permissionMode = "yolo"'),
        ('defaultPermission_mode = "auto"\n', 'defaultPermission_mode = "auto"'),
        # the last in the file wins (tester's q3: it saw "manual" and Kimi Code ran Never Ask)
        (MODE_LINE.format("manual") + CAMEL.format("auto"), 'defaultPermissionMode = "auto"'),
        (CAMEL.format("auto") + MODE_LINE.format("manual"), None),
        ('default_Permission_mode = "auto"\n', None),  # `_P` is no camelized letter
    ],
)
def test_every_spelling_kimi_code_camelizes_to_the_mode_is_read_and_the_last_wins(
    tmp_path: Path, no_machine_policy: Path, lines: str, found: str | None
) -> None:
    """2.9.0's TOML loaders read a key by its ``snakeToCamel`` (``/_([a-z])/g``), in the
    file's order: every key that becomes ``defaultPermissionMode`` sets the mode."""
    home = _kimi_home(tmp_path, lines + THEIRS)
    assert KIMI.home_mode is not None
    looser = KIMI.home_mode.looser(home, [])
    assert (looser.setting if looser is not None else None) == found


def test_its_pin_leaves_one_line_that_asks_of_every_spelling(
    tmp_path: Path, no_machine_policy: Path
) -> None:
    before = MODE_LINE.format("manual") + 'defaultPermission_mode = "yolo"\n' + CAMEL.format("auto")
    home = _kimi_home(tmp_path, before + THEIRS)
    assert KIMI.home_mode is not None

    said = KIMI.home_mode.pin(home)

    after = (home / "config.toml").read_text(encoding="utf-8")
    assert after == 'default_permission_mode = "manual"\n' + THEIRS
    settings = tomllib.loads(after)
    assert kimi_config.spellings(settings, "defaultPermissionMode") == [
        ("default_permission_mode", "manual")
    ]
    assert said == (
        f"Kimi Code in this slot was set to Never Ask (auto) ({home / 'config.toml'}); rlx made "
        "the slot, so it set it to Always Ask, which this launch's intent asks for"
    )
    assert KIMI.home_mode.looser(home, []) is None


@pytest.mark.parametrize(
    ("files", "found"),
    [
        ({"config.d/10-a.toml": CAMEL.format("yolo")}, ("config.d/10-a.toml", 'Mode = "yolo"')),
        (  # a key keeps its first place in the merge: the snake one, set later, is last
            {"config.toml": CAMEL.format("auto"), "config.d/10-a.toml": MODE_LINE.format("manual")},
            None,
        ),
        (
            {"config.toml": MODE_LINE.format("manual"), "config.d/10-a.toml": CAMEL.format("yolo")},
            ("config.d/10-a.toml", 'Mode = "yolo"'),
        ),
        # its policy's schema takes `allowed_modes` alone and drops any other spelling
        ({"policy.toml": '[permission]\nallowedModes = ["yolo"]\n'}, None),
    ],
)
def test_its_machines_policy_is_read_by_every_spelling_as_kimi_merges_it(
    tmp_path: Path, no_machine_policy: Path, files: dict[str, str], found: tuple[str, str] | None
) -> None:
    for name, text in files.items():
        (no_machine_policy / name).parent.mkdir(parents=True, exist_ok=True)
        (no_machine_policy / name).write_text(text, encoding="utf-8")
    assert KIMI.home_mode is not None
    looser = KIMI.home_mode.looser(_kimi_home(tmp_path, None), [])
    if found is None:
        assert looser is None
        return
    assert looser is not None and not looser.pinnable
    assert looser.path == no_machine_policy / found[0] and found[1] in looser.setting


def _refused(opener: str) -> str:
    return (
        f"Kimi Code takes a line that opens with {opener} as a command of its own, not a message, "
        "even with blanks or unseen characters before it, and rlx cannot see what such a command "
        f"opens (one of them sets its permission mode), so it types none into it — say it "
        f"without the {opener} first"
    )


@pytest.mark.parametrize(
    ("text", "refused"),
    [
        ("/auto", "/"),
        ("  /yolo", "/"),
        ("/permission", "/"),
        ("!rm -rf here", "!"),
        # What Kimi Code drops before it reads the line (2.9.0: `handlePaste` keeps nothing
        # below U+0020 but the line break, `submitValue` trims): the tester's round-4 lines,
        # and one of each category the rule names (Cc, Cf, Zs, Zl, Zp, and isspace's own).
        ("\ufeff/auto", "/"),
        ("\x01/auto", "/"),
        ("\x01!touch f", "!"),
        ("\ufeff\x01 \t!touch f", "!"),
        ("\x1b/auto", "/"),
        ("\x7f/auto", "/"),
        ("\x85/auto", "/"),
        ("\u200b/auto", "/"),
        ("\u2060!ls", "!"),
        ("\u00a0/auto", "/"),
        ("\u3000/auto", "/"),
        ("\u2028/auto", "/"),
        ("\u2029/auto", "/"),
        ("\n/auto", "/"),
        ("\r\n!ls", "!"),
        ("\x1c/auto", "/"),
        ("ok", None),
        ("\ufeffok", None),
        ("hello\n/auto", None),  # one bracketed paste: its later lines are the message's
        ("look at /etc/hosts", None),
        ("\u2215auto", None),  # a division slash is no slash
        ("\ufeff", None),
        ("", None),
    ],
)
def test_a_line_kimi_code_takes_as_its_own_command_is_not_typed(
    text: str, refused: str | None
) -> None:
    """``delivery.typed_command``: the one check of every message typed into a pane, read as
    Kimi Code reads the line (manager on the #110 round-4 reopen)."""
    said = delivery.typed_command("kimi", text)
    assert said == (_refused(refused) if refused is not None else None)
    assert delivery.typed_command("claude", text) is None  # no command_prefixes
    assert delivery.typed_command(None, text) is None  # no agent's pane


def test_the_one_paste_refuses_it_and_asks_tmux_nothing() -> None:
    """``delivery.paste``, the step every typed message takes, and the deliveries over it: a
    refused line raises before tmux is asked anything, and leaves no marker."""
    server = Mock()
    for line, opener in (("\ufeff/auto", "/"), ("\x01!touch f", "!")):
        with pytest.raises(delivery.TypedCommand) as refused:
            delivery.paste(server, "%1", line, agent="kimi")
        assert str(refused.value) == _refused(opener)
        with pytest.raises(delivery.TypedCommand):
            delivery.type_then_enter(
                server, "%1", line, "coder-1", press="", agent="kimi", origin=prompt_origin.TELL,
                dialog=lambda _lines, _typed: None,
            )  # fmt: skip
        with pytest.raises(delivery.TypedCommand):
            delivery.deliver_typed(
                server, "%1", line, "coder-1", press="", acked=None, reads_box=False,
                sleep=lambda _s: None, monotonic=lambda: 0.0, agent="kimi", guard=1.0,
                origin=prompt_origin.TELL,
            )  # fmt: skip
        assert prompt_origin.take_origin(line) is None, "no marker left"
    assert server.method_calls == [], "tmux asked nothing"
    delivery.paste(server, "%1", "\ufeff/auto", agent="claude")
    assert server.method_calls == [call.paste("%1", "\ufeff/auto")]


def test_no_prompt_the_fleet_types_opens_with_a_command_of_its(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The backstop under a restart's, a hand-off's and a spawn's typed prompt: not typed, and
    the note says why; nothing reaches the pane."""
    pane = Mock()
    notes: list[str] = []
    typed = fleet_service._type_prompt(
        _placed("kimi", pane), "\u3000/yolo", notes, project=Mock(), session_id="board-1",
        launched=datetime.now(UTC),
    )  # fmt: skip
    assert typed == ("no", None)
    assert notes == [f"the prompt was NOT typed: {_refused('/')}"]
    assert not pane.deliver_typed.called


SID = "session_845a786e-2003-4d49-9243-b3f2c307dd19"


def _wire(home: Path, *modes: str) -> Path:
    """A session's main wire as 2.9.0 wrote it (measured), with a ``set_mode`` per mode."""
    wire = home / "sessions" / "wd_w_b8968f35d574" / SID / "agents" / "main" / "wire.jsonl"
    wire.parent.mkdir(parents=True)
    records = [{"type": "turn.begin", "agentId": "main"}]
    records += [{"type": "permission.set_mode", "agentId": "main", "mode": m} for m in modes]
    records += [{"type": "permission.set_mode", "agentId": "sub-1", "mode": "auto"}]
    wire.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return wire


@pytest.mark.parametrize(
    ("modes", "named"),
    [
        (("manual", "auto"), "Never Ask (auto)"),
        (("manual",), "Always Ask (manual)"),
        (("auto", "yolo"), "Ask When Needed (yolo)"),
        ((), "which rlx could not read"),
    ],
)
def test_a_resume_with_no_mode_flag_says_the_mode_its_session_keeps(
    tmp_path: Path, modes: tuple[str, ...], named: str
) -> None:
    """2.9.0 applies ``--yolo``/``--auto`` to a resumed session; with neither, the session's
    own last ``permission.set_mode`` (its main agent's) comes back: the receipt names it."""
    home = _kimi_home(tmp_path, None)
    _wire(home, *modes)
    assert KIMI.home_mode is not None
    assert KIMI.home_mode.resume_note(home, ["--plan"], SID) == (
        f"Kimi Code resumes {SID} in the permission mode it last ran in, {named}: Kimi Code "
        "cannot be started asking on a resume, so the session keeps its own"
    )
    assert KIMI.home_mode.resume_note(home, ["--yolo"], SID) is None
    from aisquare.core.agent_adapters import kimi

    assert kimi.session_mode(home, "../../etc") is None


@pytest.mark.parametrize(
    ("typed", "runs", "said"),
    [
        (["--model", "kimi-code/k3"], ["--model", "kimi-code/k3.1-pro"], "kimi-code/k3"),
        (["-m", "k3"], ["-m", "k3.1-pro"], "k3"),
        (["--model=kimi-code/K3"], ["--model=kimi-code/k3.1-pro"], "kimi-code/K3"),
        (["-mk3", "--yolo"], ["-mk3.1-pro", "--yolo"], "k3"),
        (["--model", "kimi-code/k3-256k"], ["--model", "kimi-code/k3.1-pro"], "kimi-code/k3-256k"),
        (["--model", "kimi-code/k3.1-pro"], ["--model", "kimi-code/k3.1-pro"], None),
        (["--yolo", "--", "--model", "k3"], ["--yolo", "--", "--model", "k3"], None),
    ],
)
def test_a_retired_model_typed_for_a_native_agent_runs_the_one_in_its_place(
    typed: list[str], runs: list[str], said: str | None
) -> None:
    """K3 on a native Kimi Code agent's line runs the id Kimi names in its place, as a saved
    binding and a Kimi-backed Claude Code slot run it (the review of round 3), and the launch
    says so; a prompt after ``--`` is the prompt's."""
    from aisquare.core.agent_adapters import claude_kimi

    assert KIMI.native_args(typed) == runs
    assert KIMI.native_args(runs) == runs
    if "--" not in typed:
        assert KIMI.native_choice(typed).model == KIMI.native_choice(runs).model
    notes = KIMI.role_defaults("coder", binary="kimi", args=typed).notes
    if said is None:
        assert notes == []
    else:
        assert notes == [claude_kimi.retired_said(said)], notes
        assert "retired by Kimi" in notes[0] and "k3.1-pro runs in its place" in notes[0]
