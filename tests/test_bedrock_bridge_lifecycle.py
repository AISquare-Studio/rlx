"""A slot's bridge as a real detached process: started once, found again, back when it died.

The interface the Amazon Ergo provider calls (``ensure_running``, ``stop``, ``status``,
``forget``, ``settings_for``), run for real: each test starts the bridge process on a scratch
slot, pointed at the fake Bedrock, and confirms at its end that every bridge it started has
exited.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from aisquare.core import procs
from aisquare.services import bedrock_bridge
from aisquare.services.bedrock_bridge import doctor, lifecycle, slot_files
from tests.bedrock_fake import FAKE_KEY, FakeBedrock


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeBedrock]:
    with FakeBedrock() as running:
        monkeypatch.setattr(lifecycle, "endpoint_for", lambda region: running.url)
        yield running


@pytest.fixture
def slot(tmp_path: Path, fake: FakeBedrock) -> Iterator[bedrock_bridge.BridgeSlot]:
    directory = tmp_path / "slot-9"
    directory.mkdir()
    key = directory / "ergo.key"
    key.write_text(FAKE_KEY + "\n", encoding="utf-8")
    os.chmod(key, 0o600)
    made = bedrock_bridge.BridgeSlot(directory, "us-east-1", "global.amazon.ergo-1.0", key)
    started: list[int] = []
    original = lifecycle._spawn

    def tracked(config_dir: Path) -> subprocess.Popen[bytes]:
        process = original(config_dir)
        started.append(process.pid)
        return process

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(lifecycle, "_spawn", tracked)
        try:
            yield made
        finally:
            bedrock_bridge.stop(directory)
            for pid in started:
                _until(lambda pid=pid: not lifecycle.alive(pid), f"bridge {pid} to exit")


def _until(check: object, what: str, tries: int = 400) -> None:
    import threading

    for _ in range(tries):
        if callable(check) and check():
            return
        threading.Event().wait(0.025)
    raise AssertionError(f"waited for {what}")


def test_ensure_running_starts_one_bridge_that_answers_and_a_second_call_finds_it(
    slot: bedrock_bridge.BridgeSlot,
) -> None:
    first = bedrock_bridge.ensure_running(slot)
    again = bedrock_bridge.ensure_running(slot)
    assert again == first
    assert first.base_url == f"http://127.0.0.1:{first.port}"
    assert lifecycle.alive(first.pid)
    assert first.token_path == lifecycle.real(slot.config_dir) / "bedrock-bridge" / "token"
    if os.name != "nt":
        assert first.token_path.stat().st_mode & 0o777 == 0o600
        assert slot_files.folder(slot.config_dir).stat().st_mode & 0o777 == 0o700
    assert bedrock_bridge.status(slot.config_dir).state == "running"


def test_a_stopped_bridge_comes_back_on_the_same_port_with_the_same_token(
    slot: bedrock_bridge.BridgeSlot,
) -> None:
    first = bedrock_bridge.ensure_running(slot)
    token = first.token_path.read_text(encoding="ascii")
    assert bedrock_bridge.stop(slot.config_dir) is True
    assert not lifecycle.alive(first.pid)
    assert bedrock_bridge.status(slot.config_dir).state == "stopped"
    second = bedrock_bridge.ensure_running(slot)
    assert second.pid != first.pid
    assert second.port == first.port
    assert second.token_path.read_text(encoding="ascii") == token


def test_the_key_helper_brings_a_dead_bridge_back_and_prints_the_token(
    slot: bedrock_bridge.BridgeSlot,
) -> None:
    first = bedrock_bridge.ensure_running(slot)
    bedrock_bridge.stop(slot.config_dir)
    status, out, err = lifecycle.helper_token(slot.config_dir)
    assert (status, err) == (0, "")
    assert out.strip() == first.token_path.read_text(encoding="ascii").strip()
    back = bedrock_bridge.status(slot.config_dir)
    assert back.state == "running"
    assert back.port == first.port


@pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("sh") is None, reason="runs the helper through sh"
)
def test_the_key_helper_as_claude_code_runs_it_in_a_shell_prints_only_the_token(
    slot: bedrock_bridge.BridgeSlot,
) -> None:
    running = bedrock_bridge.ensure_running(slot)
    helper = bedrock_bridge.key_helper(slot.config_dir)
    done = subprocess.run(
        ["sh", "-c", helper], capture_output=True, text=True, timeout=60, check=False
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout == running.token_path.read_text(encoding="ascii")


def test_a_slot_with_no_bridge_yet_gets_no_token_from_the_helper(tmp_path: Path) -> None:
    status, out, err = lifecycle.helper_token(tmp_path)
    assert (status, out) == (1, "")
    assert "no bridge yet" in err


def test_the_bridge_process_holds_the_key_in_neither_its_argv_nor_its_environment(
    slot: bedrock_bridge.BridgeSlot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", FAKE_KEY)  # a shell that has one set
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-not-a-key")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "not-a-token")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "not-a-token")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:9")
    running = bedrock_bridge.ensure_running(slot)
    assert all(FAKE_KEY not in word for word in lifecycle.serve_argv(slot.config_dir))
    env = lifecycle.bridge_env()
    for name in (
        "AWS_BEARER_TOKEN_BEDROCK",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "ANTHROPIC_BASE_URL",
    ):
        assert name not in env
    seen = procs.invocation(running.pid)
    if seen is None:
        pytest.skip("this platform does not show a process's argv and environment")
    assert all(FAKE_KEY not in word for word in seen.argv)
    assert all(FAKE_KEY not in value for value in seen.env.values())
    assert "AWS_BEARER_TOKEN_BEDROCK" not in seen.env


def test_the_settings_name_the_bridge_and_its_helper_and_never_the_key(
    slot: bedrock_bridge.BridgeSlot,
) -> None:
    running = bedrock_bridge.ensure_running(slot)
    settings = bedrock_bridge.settings_for(slot, running)
    assert settings["env"] == {"ANTHROPIC_BASE_URL": running.base_url}
    assert lifecycle.HELPER_TTL_MS == 60_000  # the provider sets the helper's interval with it
    assert "aisquare.services.bedrock_bridge token" in settings["apiKeyHelper"]
    assert FAKE_KEY not in json.dumps(settings)


def test_forget_stops_the_bridge_and_deletes_its_files_but_not_the_key(
    slot: bedrock_bridge.BridgeSlot,
) -> None:
    running = bedrock_bridge.ensure_running(slot)
    bedrock_bridge.forget(slot.config_dir)
    assert not lifecycle.alive(running.pid)
    assert not slot_files.folder(slot.config_dir).exists()
    assert slot.key_path.exists()
    assert bedrock_bridge.status(slot.config_dir).state == "never"


@pytest.mark.parametrize(
    ("region", "profile", "words"),
    [
        ("not a region", "global.amazon.ergo-1.0", "not an AWS region"),
        ("us-east-1", "amazon.ergo-1.0", "not an Amazon Ergo inference profile"),
    ],
)
def test_a_slot_the_bridge_cannot_serve_is_refused_in_words(
    slot: bedrock_bridge.BridgeSlot, region: str, profile: str, words: str
) -> None:
    with pytest.raises(bedrock_bridge.BridgeError, match=words):
        bedrock_bridge.ensure_running(replace(slot, region=region, profile=profile))


def test_a_key_file_outside_the_slot_is_refused(
    slot: bedrock_bridge.BridgeSlot, tmp_path: Path
) -> None:
    import dataclasses

    outside = tmp_path / "elsewhere.key"
    outside.write_text(FAKE_KEY, encoding="utf-8")
    with pytest.raises(bedrock_bridge.BridgeError, match="in the slot's own directory"):
        bedrock_bridge.ensure_running(dataclasses.replace(slot, key_path=outside))


def test_the_doctor_row_says_running_then_stopped_and_never_holds_the_key(
    slot: bedrock_bridge.BridgeSlot,
) -> None:
    assert doctor.row(slot.config_dir, 9) is None
    running = bedrock_bridge.ensure_running(slot)
    row = doctor.row(slot.config_dir, 9)
    assert row is not None and row.ok
    assert row.name == "ergo-bridge-slot-9"
    assert f"running on 127.0.0.1:{running.port}" in row.detail
    assert "global.amazon.ergo-1.0 in us-east-1" in row.detail
    bedrock_bridge.stop(slot.config_dir)
    stopped = doctor.row(slot.config_dir, 9)
    assert stopped is not None and stopped.ok
    assert "stopped; it starts on port" in stopped.detail
    token = running.token_path.read_text(encoding="ascii").strip()
    for text in (row.detail, stopped.detail):
        assert FAKE_KEY not in text and token not in text


@pytest.mark.parametrize(
    ("last_error", "fix"),
    [
        ("401: UnrecognizedClientException: rejected", "re-key the Amazon Ergo slot"),
        ("403: AccessDeniedException: refused", "bedrock:InvokeModelWithResponseStream"),
    ],
)
def test_the_doctor_row_fails_with_the_fix_after_bedrock_refused_the_key_or_its_permissions(
    tmp_path: Path, last_error: str, fix: str
) -> None:
    directory = tmp_path / "slot-3"
    directory.mkdir()
    slot_files.write_config(
        directory,
        slot_files.Config(
            "us-east-1", "us.amazon.ergo-1.0", directory / "ergo.key", "http://127.0.0.1:9", 60.0
        ),
    )
    refused = slot_files.State(
        pid=0, port=24000, started_at=0.0, version="t", last_error=last_error, last_error_at=100.0
    )
    slot_files.write_state(directory, refused)
    row = doctor.row(directory, 3)
    assert row is not None and not row.ok
    assert row.fix is not None and fix in row.fix
    slot_files.write_state(directory, replace(refused, last_ok_at=200.0))
    healed = doctor.row(directory, 3)
    assert healed is not None and healed.ok
    assert "answered well since" in healed.detail


def test_a_throttle_is_said_in_the_doctor_row_but_does_not_fail_it(tmp_path: Path) -> None:
    directory = tmp_path / "slot-4"
    directory.mkdir()
    slot_files.write_config(
        directory,
        slot_files.Config(
            "us-east-1", "us.amazon.ergo-1.0", directory / "ergo.key", "http://127.0.0.1:9", 60.0
        ),
    )
    said = "429: ThrottlingException: Amazon Bedrock is throttling the slot's requests"
    slot_files.write_state(
        directory,
        slot_files.State(
            pid=0, port=24000, started_at=0.0, version="t", last_error=said, last_error_at=100.0
        ),
    )
    row = doctor.row(directory, 4)
    assert row is not None and row.ok
    assert "ThrottlingException" in row.detail
