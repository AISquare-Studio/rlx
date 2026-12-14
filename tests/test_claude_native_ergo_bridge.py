"""The real Claude Code on an Amazon Ergo slot: through rlx's bridge to a fake Bedrock.

Opt-in like every ``test_claude_native*`` module (``AISQUARE_TEST_CLAUDE=1``; CI's ``claude``
legs run it on the pinned CLI). The slot's config dir is set up as the Ergo provider sets one
up: :func:`bedrock_bridge.ensure_running` starts the slot's bridge and
:func:`bedrock_bridge.settings_for` points Claude Code at it, the key helper printing the
bridge's local token. The bridge's Bedrock is :class:`tests.bedrock_fake.FakeBedrock` on
loopback, answering in ConverseStream's binary frames, so what is measured is Claude Code's
own client against the bridge: the streamed events it reads, the tool calls it runs, the
signed reasoning it sends back, the errors it retries. No network, no AWS, no spend.

The Bedrock key is the fixture's; the tests also prove it reaches only the bridge's requests
to Bedrock, never Claude Code's env, argv, transcript or output, nor the bridge's log.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from aisquare.core import procs
from aisquare.services import bedrock_bridge
from aisquare.services.bedrock_bridge import lifecycle, server, slot_files, upstream
from tests import bedrock_fake
from tests.bedrock_fake import FAKE_KEY, FakeBedrock, Received, Reply, stream_reply
from tests.test_claude_native import QUIET_ENV, claude_json, installed_claude


@pytest.fixture(autouse=True)
def _threads_given_back() -> Iterator[None]:
    yield from bedrock_fake.threads_given_back()


pytestmark = pytest.mark.skipif(
    os.environ.get("AISQUARE_TEST_CLAUDE") != "1", reason="opt-in native Claude Code test"
)

PROFILE = "global.amazon.ergo-1.0"
SIGNATURE = "RXJnb05hdGl2ZVNpZ25hdHVyZS1maXh0dXJl"
BEFORE = 'print("hello from the fixture")\n'
AFTER = 'print("goodbye from the fixture")\n'
ANSWER = "Changed greeting.py so it says goodbye."
PROMPT = "Change greeting.py so it says goodbye instead of hello, then say what you did."


@dataclass
class Script:
    """Fake Bedrock's side of one Claude Code turn: Read the file, Edit it, answer.

    Claude Code's own side requests (a title, a topic check: no tools offered) get a short
    text; the conversation's requests (the ones offering Read and Edit) get the next step by
    how many tool results their history holds. ``throttle`` answers the conversation's first
    request with a ThrottlingException. ``look`` runs once, at the conversation's first
    request, while Claude Code waits on the answer."""

    target: Path
    throttle: bool = False
    look: Callable[[], None] | None = None
    turns: list[Received] = field(default_factory=list)
    throttled: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)

    def __call__(self, received: Received) -> Reply:
        tools = received.body.get("toolConfig", {}).get("tools", [])
        offered = {tool["toolSpec"]["name"] for tool in tools}
        if not {"Read", "Edit"} <= offered:
            return stream_reply(thinking=None, text="Side answer from the fake Bedrock.")
        with self.lock:
            if self.throttle and not self.throttled:
                self.throttled += 1
                return Reply(
                    status=429,
                    headers={"x-amzn-errortype": "ThrottlingException", "retry-after": "1"},
                    error={"message": "Too many requests, please wait before trying again."},
                )
            self.turns.append(received)
            look, self.look = self.look, None
        if look is not None:
            look()
        results = [
            block
            for turn in received.body["messages"]
            for block in turn["content"]
            if "toolResult" in block
        ]
        if not results:
            return stream_reply(
                thinking="Read the file before changing it.",
                signature=SIGNATURE,
                text="Reading greeting.py first.",
                tools=[("tooluse_native_read", "Read", {"file_path": str(self.target)})],
            )
        if len(results) == 1:
            edit = {"file_path": str(self.target), "old_string": "hello", "new_string": "goodbye"}
            return stream_reply(
                thinking="It prints hello; change that word.",
                signature=SIGNATURE,
                tools=[("tooluse_native_edit", "Edit", edit)],
            )
        return stream_reply(thinking="Done.", signature=SIGNATURE, text=ANSWER)


@dataclass
class ErgoSlot:
    config_dir: Path
    workspace: Path
    home: Path
    fake: FakeBedrock
    running: bedrock_bridge.Running

    def run_claude(self, prompt: str) -> subprocess.CompletedProcess[str]:
        """``claude -p`` in the workspace on the slot, as the slot's agents run: an env with no
        key in it, the slot's settings pointing at the bridge. The env carries the fake's
        switch and pytest's marker: a bridge the key helper starts from it goes to the fake,
        and with no fake named it sends nothing (never to AWS)."""
        env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(self.home),
            "CLAUDE_CONFIG_DIR": str(self.config_dir),
            "LANG": "C.UTF-8",
            "TERM": "dumb",
            **QUIET_ENV,
        }
        for name in ("AISQUARE_HOME", "RLX_HOME", "TMUX_TMPDIR"):
            if name in os.environ:
                env[name] = os.environ[name]
        env[upstream.TEST_ENDPOINT_ENV] = self.fake.url
        env["PYTEST_CURRENT_TEST"] = os.environ["PYTEST_CURRENT_TEST"]
        return subprocess.run(
            [installed_claude(), "-p", prompt, "--output-format", "json", "--max-turns", "8"],
            cwd=self.workspace,
            env=env,
            capture_output=True,
            text=True,
            timeout=240,
            check=False,
        )


@pytest.fixture
def ergo_slot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[ErgoSlot]:
    base = tmp_path.resolve()
    home = base / "home"
    home.mkdir()
    # The scratch-home rule: Claude Code and every rlx child here run under this test's own
    # folder, never the developer's home, rlx home or Keychain login.
    assert home.is_relative_to(base) and home != Path.home()
    for name in ("AISQUARE_HOME", "RLX_HOME"):
        if name in os.environ:
            assert Path(os.environ[name]).resolve() != (Path.home() / ".rlx").resolve()
    config_dir = base / "ergo-slot-7"
    config_dir.mkdir()
    workspace = base / "work"
    workspace.mkdir()
    target = workspace / "greeting.py"
    target.write_text(BEFORE, encoding="utf-8")
    key_path = config_dir / "ergo.key"
    key_path.write_text(FAKE_KEY + "\n", encoding="utf-8")
    os.chmod(key_path, 0o600)
    with FakeBedrock() as fake:
        monkeypatch.setenv(upstream.TEST_ENDPOINT_ENV, fake.url)
        slot = bedrock_bridge.BridgeSlot(config_dir, "us-east-1", PROFILE, key_path)
        running = bedrock_bridge.ensure_running(slot)
        settings = bedrock_bridge.settings_for(slot, running)
        settings["env"].update(QUIET_ENV)
        settings["permissions"] = {"allow": ["Read", "Edit"]}
        (config_dir / "settings.json").write_text(json.dumps(settings, indent=2), "utf-8")
        (config_dir / ".claude.json").write_text(json.dumps(claude_json(workspace)), "utf-8")
        try:
            yield ErgoSlot(config_dir, workspace, home, fake, running)
        finally:
            found = bedrock_bridge.status(config_dir)
            bedrock_bridge.stop(config_dir)
            for pid in {running.pid, found.pid or running.pid}:
                for _ in range(400):
                    if not lifecycle.alive(pid):
                        break
                    threading.Event().wait(0.025)
                assert not lifecycle.alive(pid), f"the bridge {pid} outlived its test"


def _result(done: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    assert done.returncode == 0, f"claude -p failed ({done.returncode}): {done.stderr[-2000:]}"
    found: Any = json.loads(done.stdout)
    assert isinstance(found, dict)
    return found


def _files(folder: Path, *, but: Path) -> Iterator[tuple[Path, str]]:
    for path in sorted(folder.rglob("*")):
        if path.is_file() and path != but:
            yield path, path.read_bytes().decode("utf-8", errors="replace")


def test_real_claude_code_reads_edits_and_answers_on_ergo_through_the_bridge(
    ergo_slot: ErgoSlot,
) -> None:
    target = ergo_slot.workspace / "greeting.py"
    script = Script(target)
    ergo_slot.fake.answer = script

    result = _result(ergo_slot.run_claude(PROMPT))

    assert result.get("is_error") is False, result
    assert result.get("result") == ANSWER
    assert target.read_text(encoding="utf-8") == AFTER
    assert len(script.turns) == 3  # Read, then Edit, then the answer
    for sent in ergo_slot.fake.received:
        assert sent.path == f"/model/{PROFILE}/converse-stream"
        assert sent.authorization == f"Bearer {FAKE_KEY}"
        assert "temperature" not in sent.body.get("inferenceConfig", {})
        assert sent.body["inferenceConfig"]["maxTokens"] >= 8192
    # Claude Code carried Ergo's signed reasoning back unchanged, as Bedrock requires.
    replayed = [
        block["reasoningContent"]["reasoningText"]
        for turn in script.turns[-1].body["messages"]
        if turn["role"] == "assistant"
        for block in turn["content"]
        if "reasoningContent" in block
    ]
    assert replayed[:2] == [
        {"text": "Read the file before changing it.", "signature": SIGNATURE},
        {"text": "It prints hello; change that word.", "signature": SIGNATURE},
    ]
    # Each tool result came back to Bedrock as its toolResult, ids unchanged.
    results = [
        block["toolResult"]
        for turn in script.turns[-1].body["messages"]
        for block in turn["content"]
        if "toolResult" in block
    ]
    assert [r["toolUseId"] for r in results] == ["tooluse_native_read", "tooluse_native_edit"]
    assert "hello from the fixture" in json.dumps(results[0]["content"])

    # The key: only in the bridge's requests to Bedrock (above), nowhere Claude Code is.
    key_file = ergo_slot.config_dir / "ergo.key"
    token = ergo_slot.running.token_path.read_text(encoding="ascii").strip()
    settings = (ergo_slot.config_dir / "settings.json").read_text(encoding="utf-8")
    assert FAKE_KEY not in settings and token not in settings
    for path, text in _files(ergo_slot.config_dir, but=key_file):
        assert FAKE_KEY not in text, f"the Bedrock key is in {path}"
    transcripts = list((ergo_slot.config_dir / "projects").rglob("*.jsonl"))
    assert transcripts, "Claude Code wrote no transcript"
    for transcript in transcripts:
        assert token not in transcript.read_text(encoding="utf-8")
    log = (slot_files.folder(ergo_slot.config_dir) / slot_files.LOG).read_text(encoding="utf-8")
    assert "200 stop=tool_use" in log and "200 stop=end_turn" in log
    found = bedrock_bridge.status(ergo_slot.config_dir)
    assert found.state == "running" and found.pid is not None
    started = procs.invocation(found.pid)
    assert started is not None, "the bridge's argv and env cannot be read"
    argv = " ".join(started.argv)
    assert "aisquare.services.bedrock_bridge" in argv
    assert FAKE_KEY not in argv and token not in argv
    held = json.dumps(started.env)
    assert FAKE_KEY not in held and token not in held
    assert not [name for name in started.env if name.startswith("ANTHROPIC_")]


def test_real_claude_code_retries_a_bedrock_throttle_and_finishes_the_turn(
    ergo_slot: ErgoSlot,
) -> None:
    target = ergo_slot.workspace / "greeting.py"
    script = Script(target, throttle=True)
    ergo_slot.fake.answer = script

    result = _result(ergo_slot.run_claude(PROMPT))

    assert script.throttled == 1
    assert result.get("result") == ANSWER
    assert target.read_text(encoding="utf-8") == AFTER
    log = (slot_files.folder(ergo_slot.config_dir) / slot_files.LOG).read_text(encoding="utf-8")
    assert "429 upstream=429" in log
    found = bedrock_bridge.status(ergo_slot.config_dir)
    assert found.last_ok_at is not None and found.last_error_at is not None
    assert found.last_ok_at >= found.last_error_at  # the doctor sees it answered well since


def test_a_bridge_the_key_helper_starts_again_sends_only_to_the_fake(ergo_slot: ErgoSlot) -> None:
    target = ergo_slot.workspace / "greeting.py"
    script = Script(target)
    ergo_slot.fake.answer = script
    assert bedrock_bridge.stop(ergo_slot.config_dir) is True  # none runs as Claude Code starts

    result = _result(ergo_slot.run_claude(PROMPT))

    assert result.get("result") == ANSWER
    assert len(script.turns) == 3  # every request of the turn reached the fake
    found = bedrock_bridge.status(ergo_slot.config_dir)
    assert found.state == "running" and found.pid not in (None, ergo_slot.running.pid)
    started = procs.invocation(found.pid)
    assert started is not None, "the bridge's argv and env cannot be read"
    assert started.env.get(upstream.TEST_ENDPOINT_ENV) == ergo_slot.fake.url
    assert started.env.get("PYTEST_CURRENT_TEST")


def test_the_running_claude_codes_session_file_holds_the_slots_port(
    ergo_slot: ErgoSlot, capsys: pytest.CaptureFixture[str]
) -> None:
    """Claude Code's own ``sessions/<pid>.json``, read while it runs: the bridge counts it (the
    port is held under a live session), and its start fields are printed beside rlx's start
    token, so each CI leg shows the form Claude Code writes there. The ``.key`` files beside
    it are never read."""
    seen: dict[str, Any] = {}

    def look() -> None:
        for entry in sorted((ergo_slot.config_dir / server.SESSIONS).glob("*.json")):
            if not (entry.stem.isascii() and entry.stem.isdigit()):
                continue
            said = json.loads(entry.read_text(encoding="utf-8"))
            now = procs.inspect(int(entry.stem))
            seen.update(
                pid=int(entry.stem),
                procStart=said.get("procStart"),
                startedAt=said.get("startedAt"),
                version=said.get("version"),
                token=now.started if now is not None else None,
                counted=server.sessions_running(ergo_slot.config_dir),
            )

    target = ergo_slot.workspace / "greeting.py"
    ergo_slot.fake.answer = Script(target, look=look)

    result = _result(ergo_slot.run_claude(PROMPT))

    token = slot_files.read_token(ergo_slot.config_dir) or ""
    health = lifecycle._get(ergo_slot.running.port, server.HEALTH, token) or {}
    with capsys.disabled():
        print(
            f"\nclaude-native session file on {sys.platform}: version={seen.get('version')!r} "
            f"procStart={seen.get('procStart')!r} startedAt={seen.get('startedAt')!r}; "
            f"core.procs start token={seen.get('token')!r}; counted={seen.get('counted')!r}; "
            f"most connections at once={health.get('most_connections')!r}"
        )
    assert result.get("result") == ANSWER
    assert seen, "Claude Code wrote no session file while its turn ran"
    assert seen["counted"] == [seen["pid"]], "the bridge did not count the live session"


@pytest.mark.parametrize(
    ("own", "sent"),
    [({}, "medium"), ({"effortLevel": "low"}, "low")],
    ids=["rlxs-medium", "a-persons-own"],
)
def test_real_claude_code_on_an_ergo_slot_thinks_at_medium_unless_a_person_set_another(
    ergo_slot: ErgoSlot, own: dict[str, str], sent: str
) -> None:
    """The tester's T1 on #146 (round 2): with nothing naming an effort, Claude Code asks for
    ``high`` on every turn (``CLAUDE_CODE_ALWAYS_ENABLE_EFFORT``, which an Ergo slot sets), so
    the slot thought, and billed its thinking, at high. Its settings as rlx writes them
    (``claude_provider.apply_settings`` over the bridge's) start at medium and keep an effort a
    person set; nothing in the env pins one. What the fake Bedrock is asked for is what runs."""
    from aisquare.core.agent_adapters import claude_provider

    path = ergo_slot.config_dir / "settings.json"
    found = claude_provider.SlotProvider(
        name=claude_provider.ERGO,
        region="us-east-1",
        base_url=claude_provider.bedrock_url("us-east-1") or "",
        model=PROFILE,
        key_path=ergo_slot.config_dir / "ergo.key",
    )
    slot = bedrock_bridge.BridgeSlot(ergo_slot.config_dir, "us-east-1", PROFILE, found.key_path)
    bridge = bedrock_bridge.settings_for(slot, ergo_slot.running)
    held = {**json.loads(path.read_text(encoding="utf-8")), **own}
    written = claude_provider.apply_settings(held, found, bridge=bridge)
    path.write_text(json.dumps(written, indent=2), "utf-8")
    script = Script(ergo_slot.workspace / "greeting.py")
    ergo_slot.fake.answer = script

    result = _result(ergo_slot.run_claude(PROMPT))

    assert result.get("result") == ANSWER
    assert len(script.turns) == 3
    asked = [turn.body.get("additionalModelRequestFields") for turn in script.turns]
    assert asked == [{"reasoning_config": sent}] * 3
    assert written["effortLevel"] == sent
    assert claude_provider.EFFORT_VAR not in written["env"]
    assert written["env"][claude_provider.ALWAYS_EFFORT_VAR] == "1"
