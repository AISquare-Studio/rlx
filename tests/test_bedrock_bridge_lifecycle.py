"""A slot's bridge as a real detached process: started once, found again, back when it died.

The interface the Amazon Ergo provider calls (``ensure_running``, ``stop``, ``status``,
``forget``, ``settings_for``), run for real: each test starts the bridge process on a scratch
slot, pointed at the fake Bedrock, and confirms at its end that every bridge it started has
exited.
"""

from __future__ import annotations

import contextlib
import errno
import http.client
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from aisquare.core import procs
from aisquare.core.agent_adapters.claude_provider import BASE_URL_VAR
from aisquare.services import bedrock_bridge
from aisquare.services.bedrock_bridge import doctor, lifecycle, slot_files, upstream
from tests import bedrock_fake
from tests.bedrock_fake import FAKE_KEY, FakeBedrock
from tests.fsperms import can_symlink


@pytest.fixture(autouse=True)
def _threads_given_back() -> Iterator[None]:
    yield from bedrock_fake.threads_given_back()


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeBedrock]:
    with FakeBedrock() as running:
        monkeypatch.setenv(upstream.TEST_ENDPOINT_ENV, running.url)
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


def test_a_stopped_bridge_comes_back_on_the_same_port_with_a_new_token(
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
    # a new token at every start: one another program saw while none ran is the slot's no more
    renewed = second.token_path.read_text(encoding="ascii")
    assert renewed != token
    assert bedrock_bridge.ensure_running(slot) == second  # found again: the token stays
    assert second.token_path.read_text(encoding="ascii") == renewed


@pytest.fixture(autouse=True)
def _no_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """The helper reads Claude Code's base URL from its environment first: a test sets it as
    Claude Code would, or leaves the slot's settings.json to say."""
    monkeypatch.delenv(BASE_URL_VAR, raising=False)


def _settings_written(slot: bedrock_bridge.BridgeSlot, running: lifecycle.Running) -> None:
    """The slot's settings.json naming the bridge, as the provider writes it."""
    settings = bedrock_bridge.settings_for(slot, running)
    (slot.config_dir / "settings.json").write_text(json.dumps(settings), encoding="utf-8")


def test_the_key_helper_brings_a_dead_bridge_back_and_prints_the_token(
    slot: bedrock_bridge.BridgeSlot,
) -> None:
    first = bedrock_bridge.ensure_running(slot)
    _settings_written(slot, first)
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
    as_claude_code = {**os.environ, BASE_URL_VAR: running.base_url}  # its settings' env
    done = subprocess.run(
        ["sh", "-c", helper],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env=as_claude_code,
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
        ("us-east-1\n", "global.amazon.ergo-1.0", "not an AWS region"),
        (" us-east-1", "global.amazon.ergo-1.0", "not an AWS region"),
        ("us.east-1", "global.amazon.ergo-1.0", "not an AWS region"),
        ("us-east-1.evil", "global.amazon.ergo-1.0", "not an AWS region"),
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
        slot_files.Config("us-east-1", "us.amazon.ergo-1.0", directory / "ergo.key", 60.0),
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
        slot_files.Config("us-east-1", "us.amazon.ergo-1.0", directory / "ergo.key", 60.0),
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


# --- review round 2: each test below failed before its fix ---------------------------------------


class Recorder(ThreadingHTTPServer):
    """Another program on loopback: answers every request with 200 and keeps what it was sent.
    At most :data:`MAX_HANDLERS` requests are answered at once; one more is closed unanswered
    and counted in ``turned_away``, so no test listener can pile up threads."""

    daemon_threads = True
    MAX_HANDLERS = 16

    def __init__(self, port: int = 0, handler: type[BaseHTTPRequestHandler] | None = None) -> None:
        self.seen: list[tuple[str, str, dict[str, str]]] = []
        self.turned_away = 0
        self._handlers = threading.BoundedSemaphore(self.MAX_HANDLERS)
        super().__init__(("127.0.0.1", port), handler or _Recording)
        self.thread = threading.Thread(target=self.serve_forever, args=(0.05,), daemon=True)

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self._handlers.acquire(blocking=False):
            self.turned_away += 1
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._handlers.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._handlers.release()

    def __enter__(self) -> Recorder:
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.shutdown()
        self.thread.join(timeout=5)
        self.server_close()

    @property
    def port(self) -> int:
        return int(self.server_address[1])

    def carried(self, *secrets: str) -> bool:
        return any(secret in json.dumps(seen) for seen in self.seen for secret in secrets)


class _Recording(BaseHTTPRequestHandler):
    server: Recorder
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:
        pass

    def _answer(self) -> None:
        self.server.seen.append((self.command, self.path, dict(self.headers.items())))
        body = json.dumps({"ok": True, "proof": "0" * 64}).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = _answer


def _sleeper(*argv: str) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)", *argv], stdout=subprocess.DEVNULL
    )


def _ended(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is None:
        process.kill()
    process.wait(timeout=10)
    assert process.poll() is not None


# 5a: the helper fails closed, and a new port means a new token


def test_a_program_on_the_slots_port_gets_no_token_and_the_helper_fails_closed(
    slot: bedrock_bridge.BridgeSlot,
) -> None:
    first = bedrock_bridge.ensure_running(slot)
    _settings_written(slot, first)
    token = first.token_path.read_text(encoding="ascii").strip()
    assert bedrock_bridge.stop(slot.config_dir) is True
    with Recorder(first.port) as squatter:  # another program took the port while none ran
        status, out, err = lifecycle.helper_token(slot.config_dir)
        assert (status, out) == (1, "")
        assert "start its agent again through rlx" in err
        renewed = first.token_path.read_text(encoding="ascii").strip()
        assert renewed != token
        moved = bedrock_bridge.status(slot.config_dir)
        assert moved.state == "running" and moved.port != first.port
        assert not squatter.carried(token, renewed)


def test_the_helper_prints_no_token_when_the_bridge_will_not_start(
    slot: bedrock_bridge.BridgeSlot, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = bedrock_bridge.ensure_running(slot)
    _settings_written(slot, first)
    bedrock_bridge.stop(slot.config_dir)

    def refused(*args: object) -> lifecycle.Running:
        raise lifecycle.BridgeError("it would not start")

    monkeypatch.setattr(lifecycle, "_started", refused)
    status, out, err = lifecycle.helper_token(slot.config_dir)
    assert (status, out) == (1, "")
    assert "would not start" in err


def test_the_helper_gives_the_token_only_for_the_port_claude_code_sends_to(
    slot: bedrock_bridge.BridgeSlot, monkeypatch: pytest.MonkeyPatch
) -> None:
    running = bedrock_bridge.ensure_running(slot)
    token = running.token_path.read_text(encoding="ascii")
    for elsewhere in (f"http://127.0.0.1:{running.port + 1}", "https://example.com", ""):
        monkeypatch.setenv(BASE_URL_VAR, elsewhere)  # what Claude Code hands its helper
        assert lifecycle.helper_token(slot.config_dir)[:2] == (1, ""), elsewhere
    monkeypatch.setenv(BASE_URL_VAR, running.base_url)
    assert lifecycle.helper_token(slot.config_dir) == (0, token, "")


# 5b: the token goes to a port only after its listener proved it is the slot's bridge


def test_status_the_doctor_stop_and_a_start_send_no_token_to_a_listener_that_cannot_prove_itself(
    slot: bedrock_bridge.BridgeSlot, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_dir = lifecycle.real(slot.config_dir)
    lifecycle._ensure(config_dir, lifecycle._config(slot), wait_s=lifecycle.START_WAIT_S)
    bedrock_bridge.stop(config_dir)
    token = slot_files.read_token(config_dir)
    assert token is not None
    monkeypatch.setattr(lifecycle, "_ours", lambda pid, where: True)  # a pid that looks the part
    monkeypatch.setattr(lifecycle, "HEALTH_RETRY_S", 0.05, raising=False)
    stand_in = _sleeper()
    monkeypatch.setitem(lifecycle._CHILDREN, stand_in.pid, stand_in)  # reaped once it ends
    try:
        with Recorder() as squatter:
            slot_files.write_state(
                config_dir,
                slot_files.State(pid=stand_in.pid, port=squatter.port, started_at=0.0, version="t"),
            )
            assert bedrock_bridge.status(config_dir).state == "unresponsive"
            row = doctor.row(config_dir, 9)
            assert row is not None and not row.ok
            assert row.fix == doctor.UNRESPONSIVE_FIX
            running = bedrock_bridge.ensure_running(slot)  # ends the stand-in, starts a bridge
            assert running.port != squatter.port
            assert not lifecycle.alive(stand_in.pid)
            assert squatter.seen, "the listener was never asked to prove itself"
            assert all(path.startswith("/_bridge/proof?nonce=") for _, path, _ in squatter.seen)
            assert not squatter.carried(token, slot_files.read_token(config_dir) or token)
    finally:
        _ended(stand_in)


# 6: an unresponsive bridge of ours is ended and replaced on the same port


@pytest.mark.skipif(sys.platform == "win32", reason="SIGSTOP holds a process without ending it")
def test_a_bridge_that_stopped_answering_is_ended_and_replaced_on_the_same_port(
    slot: bedrock_bridge.BridgeSlot, monkeypatch: pytest.MonkeyPatch
) -> None:
    import signal

    monkeypatch.setattr(lifecycle, "STOP_WAIT_S", 1.0)
    monkeypatch.setattr(lifecycle, "HEALTH_TIMEOUT_S", 0.5)
    # SIGSTOP and SIGCONT by name, which mypy's win32 stubs lack: the test is POSIX-only.
    hold, go_on = getattr(signal, "SIGSTOP"), getattr(signal, "SIGCONT")  # noqa: B009
    first = bedrock_bridge.ensure_running(slot)
    os.kill(first.pid, hold)  # alive, holding its port, answering nothing
    try:
        second = bedrock_bridge.ensure_running(slot)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(first.pid, go_on)
    assert second.pid != first.pid
    assert second.port == first.port
    assert not lifecycle.alive(first.pid)


# 14: a bridge of an older rlx is replaced once idle


def test_a_bridge_of_another_rlx_version_is_replaced_on_the_same_port_when_idle(
    slot: bedrock_bridge.BridgeSlot, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = bedrock_bridge.ensure_running(slot)
    monkeypatch.setattr(lifecycle, "__version__", "999.0.0", raising=False)  # rlx was updated
    second = bedrock_bridge.ensure_running(slot)
    assert second.pid != first.pid
    assert second.port == first.port
    assert not lifecycle.alive(first.pid)


def test_a_busy_bridge_of_another_version_is_kept_until_idle() -> None:
    assert lifecycle._busy({"inflight": 2})
    assert not lifecycle._busy({"inflight": 0})
    assert not lifecycle._busy({})


# 4: a bridge that never answers is ended, and its log's tail is in the error


class _MovedClock:
    """``lifecycle``'s ``time``: its monotonic clock moved on by :attr:`moved` seconds."""

    moved = 0.0
    sleep = staticmethod(time.sleep)

    def monotonic(self) -> float:
        return time.monotonic() + self.moved


def test_a_bridge_that_never_answers_is_ended_and_its_log_tail_is_said(
    slot: bedrock_bridge.BridgeSlot, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The wait runs out once the bridge has said it listens: a stand-in health check that
    never answers moves the start's clock past its wait then. A fixed 3 s wait counted the
    bridge's own start in it, and a runner that took longer to start Python had nothing in
    the log yet (windows-py3.12 2/10, run 50291381465: "its log is empty"). The wait is a
    bound here, never what the test waits on."""
    wait = 60.0
    clock = _MovedClock()
    monkeypatch.setattr(lifecycle, "time", clock)

    def never_answers(config_dir: Path, *args: object) -> None:
        if any("listening on 127.0.0.1:" in line for line in slot_files.log_tail(config_dir, 3)):
            clock.moved = wait  # it listens, and never answers: the rest of the wait, gone

    monkeypatch.setattr(lifecycle, "_health", never_answers)
    with pytest.raises(bedrock_bridge.BridgeError) as raised:
        bedrock_bridge.ensure_running(slot, wait_s=wait)
    said = str(raised.value)
    assert clock.moved == wait, "the bridge said it listens before the wait ran out"
    assert f"did not answer within {wait:.0f}s; its log ends:" in said
    assert "listening on 127.0.0.1:" in said
    state = slot_files.read_state(lifecycle.real(slot.config_dir))
    assert state is None or state.pid == 0 or not lifecycle.alive(state.pid)


# 17: stop says True only once the bridge is gone


@pytest.mark.skipif(sys.platform == "win32", reason="a process that ignores SIGTERM")
def test_stop_ends_a_bridge_that_ignores_sigterm_and_says_true_only_once_it_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lifecycle, "STOP_WAIT_S", 0.5)
    directory = lifecycle.real(tmp_path)
    slot_files.ensure_token(directory)
    stubborn = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import signal, sys, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            "print('ready', flush=True); time.sleep(60)",
            lifecycle.MODULE,
            "serve",
            str(directory),
        ],
        stdout=subprocess.PIPE,
    )
    try:
        assert stubborn.stdout is not None and stubborn.stdout.readline() == b"ready\n"
        monkeypatch.setitem(lifecycle._CHILDREN, stubborn.pid, stubborn)
        slot_files.write_state(
            directory, slot_files.State(pid=stubborn.pid, port=9, started_at=0.0, version="t")
        )
        assert lifecycle.stop(directory) is True
        assert stubborn.poll() is not None
    finally:
        _ended(stubborn)


# --- tester-eg1's surviving mutants and repros (seq 11509): each test below failed on them ---


def _free_port() -> int:
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@pytest.mark.skipif(sys.platform == "win32", reason="Windows does not tell rlx a process's argv")
def test_a_pid_that_is_another_programs_now_is_never_signalled_or_taken_for_the_bridge(
    slot: bedrock_bridge.BridgeSlot,
) -> None:
    config_dir = lifecycle.real(slot.config_dir)
    lifecycle._ensure(config_dir, lifecycle._config(slot), wait_s=lifecycle.START_WAIT_S)
    bedrock_bridge.stop(config_dir)
    other = _sleeper()  # the bridge's old pid, taken by another program since
    try:
        slot_files.write_state(
            config_dir,
            slot_files.State(pid=other.pid, port=_free_port(), started_at=0.0, version="t"),
        )
        assert bedrock_bridge.status(config_dir).state == "stopped"
        assert bedrock_bridge.stop(config_dir) is True
        running = bedrock_bridge.ensure_running(slot)
        assert running.pid != other.pid
        assert other.poll() is None, "another program's process was signalled"
    finally:
        _ended(other)


@pytest.fixture
def served(tmp_path: Path) -> Iterator[tuple[Path, int, str]]:
    """A bridge of slot A served in this process: its config dir, port and token."""
    from aisquare.services.bedrock_bridge import server

    directory = lifecycle.real(tmp_path) / "slot-a"
    directory.mkdir()
    key = directory / "ergo.key"
    key.write_text(FAKE_KEY + "\n", encoding="utf-8")
    slot_files.write_config(
        directory, slot_files.Config("us-east-1", "global.amazon.ergo-1.0", key, 600.0)
    )
    token = slot_files.ensure_token(directory)
    srv = server.bind_slot(directory)
    thread = threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    try:
        yield directory, srv.port, token
    finally:
        srv.shutdown()
        thread.join(timeout=5)
        srv.server_close()


def test_health_is_taken_only_from_the_slots_own_bridge_with_the_pid_its_state_names(
    served: tuple[Path, int, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory, port, token = served
    monkeypatch.setattr(lifecycle, "_ours", lambda pid, where: True)  # the command line aside
    found = lifecycle._health(directory, port, os.getpid(), token)
    assert found is not None and found["slot"] == str(directory)
    assert lifecycle._health(directory, port, os.getpid() + 1, token) is None
    other = lifecycle.real(tmp_path) / "slot-b"  # another slot that holds the same token
    other.mkdir()
    slot_files.made_folder(other)
    slot_files.token_file(other).write_text(token, encoding="ascii")
    assert lifecycle._health(other, port, os.getpid(), token) is None


def test_a_start_waits_for_the_slots_lock_and_starts_nothing_while_another_holds_it(
    slot: bedrock_bridge.BridgeSlot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.core import locking

    monkeypatch.setattr(lifecycle, "LOCK_WAIT_S", 0.3)
    config_dir = lifecycle.real(slot.config_dir)
    place = slot_files.made_folder(config_dir)
    with locking.holding(place / slot_files.LOCK, wait_s=1.0, mode=0o600):
        with pytest.raises(bedrock_bridge.BridgeError, match="did not finish in time"):
            bedrock_bridge.ensure_running(slot)
        assert slot_files.read_state(config_dir) is None
    assert lifecycle.alive(bedrock_bridge.ensure_running(slot).pid)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits; Windows reads the DACL")
def test_every_file_of_the_slots_bridge_is_the_owners_alone(
    slot: bedrock_bridge.BridgeSlot,
) -> None:
    running = bedrock_bridge.ensure_running(slot)
    folder = slot_files.folder(slot.config_dir)
    _until(lambda: (folder / slot_files.LOG).exists(), "the bridge's log")
    for name in (slot_files.CONFIG, slot_files.STATE, slot_files.LOG, slot_files.LOCK):
        assert (folder / name).stat().st_mode & 0o777 == 0o600, name
    assert running.token_path.stat().st_mode & 0o777 == 0o600
    assert folder.stat().st_mode & 0o777 == 0o700


def test_rlxs_doctor_shows_the_slots_bridge_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.cli.ui.views.doctor import names_a_command
    from aisquare.core import claude_accounts
    from aisquare.core.agent_adapters import claude_kimi
    from aisquare.models import ClaudeAccount
    from aisquare.services import diagnostics

    directory = tmp_path / "slot-7"
    directory.mkdir()
    slot_files.write_config(
        directory, slot_files.Config("us-east-1", "us.amazon.ergo-1.0", directory / "k", 60.0)
    )
    slot_files.write_state(
        directory,
        slot_files.State(
            pid=0,
            port=24000,
            started_at=0.0,
            version="t",
            last_error="401: UnrecognizedClientException: rejected",
            last_error_at=100.0,
        ),
    )
    account = ClaudeAccount(slot=7, config_dir=directory, managed=True)
    monkeypatch.setattr(claude_accounts, "all_managed_accounts", lambda: [account])
    monkeypatch.setattr(claude_kimi, "doctor_row", lambda *args, **kwargs: None)
    [row] = [each for each in diagnostics._provider_slot_checks(live=False)]
    assert row.name == "ergo-bridge-slot-7"
    assert row.status != "ok"
    assert row.fix is not None and "re-key the Amazon Ergo slot" in row.fix
    assert row.ui_fix is not None and not names_a_command(row.ui_fix)


# --- review round 3 (seq 11553): each test below failed on 48b1c9382 ------------------------


def _state_naming(config_dir: Path, pid: int, port: int, proc_start: str) -> None:
    """state.json as a bridge left it, naming ``pid``: written whole, so an rlx that does not
    know ``proc_start`` reads the rest."""
    record = {"pid": pid, "port": port, "started_at": 0.0, "version": "t"}
    record["proc_start"] = proc_start
    path = slot_files.made_folder(config_dir) / slot_files.STATE
    path.write_text(json.dumps(record), encoding="utf-8")


# 2: a pid another program has now never locks the slot, where argv cannot be read too


@pytest.mark.parametrize("written", ["Thu Jan  1 00:00:00 2026", ""])
def test_a_pid_another_program_got_never_locks_the_slot_where_the_system_cannot_tell(
    slot: bedrock_bridge.BridgeSlot, monkeypatch: pytest.MonkeyPatch, written: str
) -> None:
    monkeypatch.setattr(lifecycle, "_ours", lambda pid, where: None)  # as on Windows
    config_dir = lifecycle.real(slot.config_dir)
    other = _sleeper()  # the old bridge's pid, a reboot later: another program's
    try:
        _state_naming(config_dir, other.pid, _free_port(), written)
        assert bedrock_bridge.status(config_dir).state == "stopped"
        assert bedrock_bridge.stop(config_dir) is True
        running = bedrock_bridge.ensure_running(slot)
        assert running.pid != other.pid
        assert other.poll() is None, "another program's process was ended"
    finally:
        _ended(other)


def test_a_port_held_by_what_rlx_cannot_tell_is_said_without_asking_anyone_to_end_a_program(
    slot: bedrock_bridge.BridgeSlot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lifecycle, "_ours", lambda pid, where: None)  # as on Windows
    monkeypatch.setattr(lifecycle, "HEALTH_RETRY_S", 0.05, raising=False)
    config_dir = lifecycle.real(slot.config_dir)
    other = _sleeper()
    try:
        with Recorder() as holder:
            _state_naming(config_dir, other.pid, holder.port, "")
            with pytest.raises(bedrock_bridge.BridgeError) as raised:
                bedrock_bridge.ensure_running(slot)
        said = str(raised.value)
        assert "end it" not in said and str(other.pid) not in said
        assert other.poll() is None
    finally:
        _ended(other)


# 6: a busy bridge of another version is kept, and not even asked to stop


def test_a_busy_bridge_of_another_version_is_kept_and_not_asked_to_stop(
    slot: bedrock_bridge.BridgeSlot, fake: FakeBedrock, monkeypatch: pytest.MonkeyPatch
) -> None:
    import http.client

    from tests.bedrock_fake import stream_reply

    first = bedrock_bridge.ensure_running(slot)
    token = first.token_path.read_text(encoding="ascii").strip()
    held = threading.Event()
    reply = stream_reply(text="a turn in flight")
    reply.hold = held
    fake.queue.append(reply)
    answers: list[bytes] = []

    def turn() -> None:
        connection = http.client.HTTPConnection("127.0.0.1", first.port, timeout=30)
        asked = {
            "model": "m",
            "max_tokens": 64,
            "stream": True,
            "messages": [{"role": "user", "content": "hi"}],
        }
        connection.request(
            "POST",
            "/v1/messages",
            body=json.dumps(asked),
            headers={"x-api-key": token, "content-type": "application/json"},
        )
        answers.append(connection.getresponse().read())

    worker = threading.Thread(target=turn, daemon=True)
    worker.start()
    _until(lambda: bool(fake.received), "the turn to reach Bedrock")
    monkeypatch.setattr(lifecycle, "__version__", "0.0.0-older", raising=False)
    try:
        assert bedrock_bridge.ensure_running(slot).pid == first.pid
    finally:
        held.set()
        worker.join(timeout=10)
    assert answers and b"message_stop" in answers[0]
    log = (slot_files.folder(slot.config_dir) / slot_files.LOG).read_text(encoding="utf-8")
    assert "stop asked" not in log and "stop refused" not in log


# 12: tests that hold what they claim


def test_a_bridge_that_misses_one_health_answer_is_asked_again_before_it_is_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[object] = []

    def health(*args: object) -> dict[str, object] | None:
        calls.append(args)
        return None if len(calls) == 1 else {"ok": True}

    monkeypatch.setattr(lifecycle, "_health", health)
    monkeypatch.setattr(lifecycle, "_ours", lambda pid, where: True)
    monkeypatch.setattr(lifecycle, "_bridge_of", lambda state, where: True, raising=False)
    monkeypatch.setattr(lifecycle, "alive", lambda pid: True)
    monkeypatch.setattr(lifecycle, "HEALTH_RETRY_S", 0.01, raising=False)
    state = slot_files.State(pid=4242, port=24000, started_at=0.0, version="t")
    assert lifecycle._answering(tmp_path, state, "t" * 43) == {"ok": True}
    assert len(calls) == 2


def test_each_proof_is_asked_with_a_fresh_nonce() -> None:
    with Recorder() as listener:
        for _ in range(2):
            assert not lifecycle._proven(listener.port, 4242, "t" * 43)
    nonces = [path.split("nonce=", 1)[1] for _, path, _ in listener.seen]
    assert len(nonces) == 2 and nonces[0] != nonces[1]
    assert all(len(nonce) >= 32 for nonce in nonces)


# 13: the proof check: bytes compared, the answer capped, one deadline


class _Answers:
    """A listener that answers every request with ``payload``, ``drip`` seconds a byte."""

    def __init__(self, payload: bytes, drip: float = 0.0) -> None:
        import socket

        self.payload, self.drip = payload, drip
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = int(self.sock.getsockname()[1])
        self.done = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True)

    def __enter__(self) -> _Answers:
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.done.set()
        self.sock.close()
        self.thread.join(timeout=10)

    def _serve(self) -> None:
        while not self.done.is_set():
            try:
                client, _ = self.sock.accept()
            except OSError:
                return
            with client:
                client.settimeout(5)
                with contextlib.suppress(OSError):
                    client.recv(65536)
                    if not self.drip:
                        client.sendall(self.payload)
                        continue
                    for at in range(len(self.payload)):
                        if self.done.wait(self.drip):
                            return
                        client.sendall(self.payload[at : at + 1])


def _http(body: bytes) -> bytes:
    head = f"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\ncontent-length: {len(body)}"
    return head.encode() + b"\r\n\r\n" + body


def test_a_proof_that_is_no_ascii_is_refused_and_raises_nothing() -> None:
    with _Answers(_http(json.dumps({"proof": "é" * 64}).encode())) as listener:
        assert lifecycle._proven(listener.port, 4242, "t" * 43) is False


def test_an_answer_dripped_a_byte_at_a_time_is_cut_off_at_one_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time

    monkeypatch.setattr(lifecycle, "HEALTH_TIMEOUT_S", 0.5)
    with _Answers(_http(json.dumps({"ok": True, "pad": "x" * 200}).encode()), drip=0.1) as slow:
        began = time.monotonic()
        assert lifecycle._get(slow.port, "/_bridge/health") is None
        assert time.monotonic() - began < 3


def test_an_answer_larger_than_a_bridge_gives_is_refused() -> None:
    with _Answers(_http(json.dumps({"ok": True, "pad": "x" * 100_000}).encode())) as big:
        assert lifecycle._get(big.port, "/_bridge/health") is None


# --- tester round 2 (seq 11562), folded into round 3 ----------------------------------------


# T7: no forged proof gets the token, from status, stop, a start or the helper


class Forger(Recorder):
    """A program on the port the slot's state names that answers the proof as ``how`` says:
    ``echo`` (the nonce back), ``relay`` (the real bridge's own answer, from its own port),
    ``other_pid`` (the right HMAC for this port but another pid), ``old_nonce`` (the right
    HMAC for this port and pid, of a nonce asked once before) or ``anything`` (64 hex
    digits). The last two stand for a proof seen once; they are made with the slot's token,
    which no real listener has, so that only the binding under test refuses them. ``full``
    answers every request with the 503 a full bridge writes, the proof included. It keeps
    every request it was sent."""

    RELAYED = "x-test-relayed"
    """Marks the relay's own request: one that comes back to the forger is never relayed."""
    MAX_RELAYS = 50
    RELAY_DEADLINE_S = 120.0

    def __init__(self, how: str, config_dir: Path) -> None:
        import time

        self.how, self.config_dir = how, config_dir
        self.relay_to = 0
        self.relayed: list[int] = []
        self.not_relayed = 0
        self.began = time.monotonic()
        super().__init__(handler=_Forging)

    def may_relay(self, target: int, relayed_here: bool) -> bool:
        """Never to its own port or the port 0, never a request it relayed itself, and no
        more than :data:`MAX_RELAYS` relays nor past :data:`RELAY_DEADLINE_S`."""
        import time

        return (
            target not in (0, self.port)
            and not relayed_here
            and len(self.relayed) < self.MAX_RELAYS
            and time.monotonic() - self.began < self.RELAY_DEADLINE_S
        )


class _Forging(_Recording):
    server: Forger

    def _proof_for(self, nonce: str) -> str:
        if self.server.how == "echo":
            return nonce
        if self.server.how == "relay":
            import http.client

            target = self.server.relay_to
            if not self.server.may_relay(target, bool(self.headers.get(Forger.RELAYED))):
                self.server.not_relayed += 1  # never to itself: that would never end
                return ""
            self.server.relayed.append(target)
            asked = http.client.HTTPConnection("127.0.0.1", target, timeout=5)
            try:  # Host 127.0.0.1, as rlx itself asks
                asked.request("GET", self.path, headers={Forger.RELAYED: "1"})
                return str(json.loads(asked.getresponse().read()).get("proof", ""))
            except (OSError, ValueError):
                return ""
            finally:
                asked.close()
        if self.server.how in ("other_pid", "old_nonce"):
            from aisquare.services.bedrock_bridge import server

            token = slot_files.read_token(self.server.config_dir) or ""
            state = slot_files.read_state(self.server.config_dir)
            pid = state.pid if state is not None else 0
            if self.server.how == "other_pid":
                return server.proof(token, nonce, self.server.port, pid + 1)
            return server.proof(token, "0" * 32, self.server.port, pid)
        return "a" * 64

    def _answer(self) -> None:
        self.server.seen.append((self.command, self.path, dict(self.headers.items())))
        if self.server.how == "full":
            from aisquare.services.bedrock_bridge import server

            self.close_connection = True
            self.wfile.write(server._full_answer())
            return
        nonce = self.path.partition("nonce=")[2]
        said = {"ok": True, "pid": 1, "slot": "x", "version": "t", "inflight": 0}
        if nonce:
            said["proof"] = self._proof_for(nonce)
        body = json.dumps(said).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = _answer


def _named_at(config_dir: Path, port: int) -> None:
    """Point the slot's state at ``port``, keeping the live bridge's pid and start token."""
    state = slot_files.read_state(config_dir)
    assert state is not None and state.proc_start
    slot_files.write_state(config_dir, replace(state, port=port))


@pytest.mark.parametrize("how", ["echo", "relay", "other_pid", "old_nonce", "anything"])
def test_no_forged_proof_gets_the_token_from_status_stop_a_start_or_the_helper(
    slot: bedrock_bridge.BridgeSlot, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    monkeypatch.setattr(lifecycle, "HEALTH_RETRY_S", 0.05, raising=False)
    config_dir = lifecycle.real(slot.config_dir)
    tokens: set[str] = set()

    def started() -> lifecycle.Running:
        running = bedrock_bridge.ensure_running(slot)
        tokens.add(slot_files.read_token(config_dir) or "")
        return running

    forger = Forger(how, config_dir)
    with forger:
        live = started()
        forger.relay_to = live.port  # the relay asks the real bridge, from the bridge's port
        assert forger.relay_to not in (0, forger.port)
        _named_at(config_dir, forger.port)
        assert bedrock_bridge.status(config_dir).state == "unresponsive"
        assert forger.relay_to not in (0, forger.port)
        assert bedrock_bridge.stop(config_dir) is True  # by its start token, not by the port

        live = started()
        forger.relay_to = live.port
        assert forger.relay_to not in (0, forger.port)
        _named_at(config_dir, forger.port)
        replaced = bedrock_bridge.ensure_running(slot)  # ends the live one, by its start token
        assert replaced.port != forger.port and replaced.pid != live.pid
        tokens.add(slot_files.read_token(config_dir) or "")

        forger.relay_to = replaced.port
        assert forger.relay_to not in (0, forger.port)
        _named_at(config_dir, forger.port)
        code, out, _ = lifecycle.helper_token(
            config_dir, {BASE_URL_VAR: f"http://127.0.0.1:{forger.port}"}
        )
        tokens.add(slot_files.read_token(config_dir) or "")
        assert (code, out) == (1, "")

        tokens.discard("")
        assert len(tokens) >= 3  # a new token at every start
        assert forger.seen, "the listener was never asked to prove itself"
        asked = sorted({(method, path.partition("?")[0]) for method, path, _ in forger.seen})
        assert asked == [("GET", "/_bridge/proof")], asked
        assert not forger.carried(*tokens)
        assert forger.turned_away == 0 and forger.not_relayed == 0
        if how == "relay":  # each of status, stop, the start and the helper got a relayed proof
            assert len(forger.relayed) >= 4 and forger.port not in forger.relayed


def test_the_forgers_relay_never_asks_itself(tmp_path: Path) -> None:
    import http.client

    forger = Forger("relay", tmp_path)
    with forger:
        forger.relay_to = forger.port  # what an earlier version of the test above did
        asked = http.client.HTTPConnection("127.0.0.1", forger.port, timeout=5)
        try:
            asked.request("GET", "/_bridge/proof?nonce=" + "ab" * 16)
            said = json.loads(asked.getresponse().read())
        finally:
            asked.close()
    assert said["proof"] == "" and forger.relayed == [] and forger.not_relayed == 1
    assert len(forger.seen) == 1


def test_the_forger_relays_at_most_its_cap_and_before_its_deadline(tmp_path: Path) -> None:
    forger = Forger("relay", tmp_path)
    assert forger.may_relay(forger.port + 1, False)
    assert not forger.may_relay(forger.port + 1, True)  # a request it relayed itself
    forger.relayed = [1] * Forger.MAX_RELAYS
    assert not forger.may_relay(forger.port + 1, False)
    forger.relayed, forger.began = [], forger.began - Forger.RELAY_DEADLINE_S - 1
    assert not forger.may_relay(forger.port + 1, False)
    forger.server_close()


def test_each_answer_asked_leaves_no_timer_behind(monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    class Lingering(threading.Timer):  # a timer slow to end once cancelled
        def run(self) -> None:
            super().run()
            time.sleep(0.3)

    monkeypatch.setattr(threading, "Timer", Lingering)
    with _Answers(_http(json.dumps({"ok": True}).encode())) as listener:
        for _ in range(5):
            assert lifecycle._get(listener.port, "/_bridge/health") == {"ok": True}
            assert not [each for each in threading.enumerate() if isinstance(each, Lingering)]


def test_the_test_thread_guard_refuses_a_thread_past_its_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests import bedrock_fake

    monkeypatch.setattr(bedrock_fake, "THREAD_LIMIT", threading.active_count() + 2)
    guard = bedrock_fake.threads_given_back(wait_s=1.0)
    next(guard)
    release = threading.Event()
    started: list[threading.Thread] = []
    try:
        for _ in range(2):
            thread = threading.Thread(target=release.wait, args=(10,), daemon=True)
            thread.start()
            started.append(thread)
        with pytest.raises(RuntimeError, match="thread guard"):
            threading.Thread(target=release.wait, args=(10,), daemon=True).start()
    finally:
        release.set()
        for thread in started:
            thread.join(5)
    with pytest.raises(AssertionError, match="went past"):
        next(guard)


def test_a_test_listener_answers_a_bounded_number_of_requests_at_once() -> None:
    import socket

    held = threading.Event()

    class _Held(_Recording):
        def _answer(self) -> None:
            held.wait(10)
            super()._answer()

        do_GET = do_POST = _answer

    with Recorder(handler=_Held) as listener:
        clients = []
        try:
            for _ in range(Recorder.MAX_HANDLERS + 4):
                client = socket.create_connection(("127.0.0.1", listener.port), timeout=5)
                client.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
                clients.append(client)
            _until(lambda: listener.turned_away == 4, "the listener to turn 4 away")
            assert threading.active_count() < 100
        finally:
            held.set()
            for client in clients:
                client.close()


# N29: a state naming another slot's bridge never ends it


def test_a_state_that_names_another_slots_bridge_never_ends_it(
    slot: bedrock_bridge.BridgeSlot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if sys.platform == "win32":
        pytest.skip("Windows tells no command line: the start token alone decides there")
    monkeypatch.setattr(lifecycle, "HEALTH_RETRY_S", 0.05, raising=False)
    other_dir = tmp_path / "slot-10"
    other_dir.mkdir()
    shutil.copy2(slot.key_path, other_dir / "ergo.key")
    other = replace(slot, config_dir=other_dir, key_path=other_dir / "ergo.key")
    try:
        theirs = bedrock_bridge.ensure_running(other)
        their_state = slot_files.read_state(lifecycle.real(other_dir))
        assert their_state is not None and their_state.proc_start
        config_dir = lifecycle.real(slot.config_dir)
        for copied in (their_state, replace(their_state, proc_start="")):
            slot_files.made_folder(config_dir)
            slot_files.write_state(config_dir, copied)  # a slot folder copied from the other
            assert bedrock_bridge.status(config_dir).state != "running"
            assert bedrock_bridge.stop(config_dir) is True
            assert lifecycle.alive(theirs.pid), "another slot's bridge was ended"
        ours = bedrock_bridge.ensure_running(slot)
        assert ours.pid != theirs.pid and lifecycle.alive(theirs.pid)
    finally:
        bedrock_bridge.stop(other_dir)


# N30: a process whose command line cannot be read is not taken for the bridge


@pytest.mark.skipif(sys.platform == "win32", reason="Windows tells no command line")
def test_a_process_whose_command_line_cannot_be_read_is_not_the_bridge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(procs, "invocation", lambda pid: None)
    assert lifecycle._ours(os.getpid(), tmp_path) is False


# N16: the helper takes the port of a loopback http base URL alone


@pytest.mark.parametrize(
    ("url", "port"),
    [
        ("http://127.0.0.1:24001", 24001),
        ("http://localhost:24001", 24001),
        ("http://evil.example:24001", None),
        ("http://127.0.0.1.nip.io:24001", None),
        ("https://127.0.0.1:24001", None),
        ("http://127.0.0.1", None),
        ("http://127.0.0.1:99999", None),
        ("http://10.0.0.7:24001", None),
    ],
)
def test_the_helper_takes_a_port_from_a_loopback_http_base_url_alone(
    tmp_path: Path, url: str, port: int | None
) -> None:
    assert lifecycle.settings_port(tmp_path, {BASE_URL_VAR: url}) == port


# round 5: a full bridge is busy, never gone


def test_a_full_bridge_with_a_turn_on_it_is_kept_by_the_helper_a_start_and_status(
    slot: bedrock_bridge.BridgeSlot, fake: FakeBedrock
) -> None:
    import http.client
    import socket

    from aisquare.services.bedrock_bridge import server
    from tests.bedrock_fake import stream_reply

    first = bedrock_bridge.ensure_running(slot)
    _settings_written(slot, first)
    token = first.token_path.read_text(encoding="ascii").strip()
    held = threading.Event()
    reply = stream_reply(text="the turn's answer")
    reply.hold = held
    fake.queue.append(reply)
    answers: list[bytes] = []

    def turn() -> None:
        connection = http.client.HTTPConnection("127.0.0.1", first.port, timeout=60)
        asked = {
            "model": "m",
            "max_tokens": 64,
            "stream": True,
            "messages": [{"role": "user", "content": "hi"}],
        }
        connection.request(
            "POST",
            "/v1/messages",
            body=json.dumps(asked),
            headers={"x-api-key": token, "content-type": "application/json"},
        )
        answers.append(connection.getresponse().read())

    _room_for(server.MAX_CONNECTIONS + 64)
    worker = threading.Thread(target=turn, daemon=True)
    worker.start()
    others: list[socket.socket] = []
    try:
        _until(lambda: bool(fake.received), "the turn to reach Bedrock")
        for _ in range(server.MAX_CONNECTIONS - 1):  # every other place a turn can have
            others.append(socket.create_connection(("127.0.0.1", first.port), timeout=5))
        probe = http.client.HTTPConnection("127.0.0.1", first.port, timeout=10)
        probe.request("POST", "/v1/messages", body=b"{}", headers={"x-api-key": token})
        full = probe.getresponse()
        assert full.status == 503  # the bridge is full: a turn now is told to retry
        full.read()
        probe.close()

        status, out, err = lifecycle.helper_token(slot.config_dir)  # Claude Code's, each minute
        assert (status, err) == (0, "") and out.strip() == token
        assert bedrock_bridge.ensure_running(slot).pid == first.pid  # a new agent on the slot
        found = bedrock_bridge.status(slot.config_dir)  # the doctor
        assert (found.state, found.pid) == ("running", first.pid)
        assert lifecycle.alive(first.pid)
    finally:
        for sock in others:
            sock.close()
        held.set()
        worker.join(timeout=30)
    assert answers and b"message_stop" in answers[0]  # the turn finished
    log = (slot_files.folder(slot.config_dir) / slot_files.LOG).read_text(encoding="utf-8")
    assert "ended" not in log


def test_a_listener_that_answers_full_is_never_taken_for_a_bridge_that_is_gone(
    slot: bedrock_bridge.BridgeSlot, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = bedrock_bridge.ensure_running(slot)
    _settings_written(slot, first)
    monkeypatch.setattr(lifecycle, "_get", lambda *args, **kwargs: {"full": True})
    assert bedrock_bridge.ensure_running(slot).pid == first.pid
    status, out, _ = lifecycle.helper_token(slot.config_dir)
    assert status == 0 and out.strip() == first.token_path.read_text(encoding="ascii").strip()
    found = bedrock_bridge.status(slot.config_dir)
    assert (found.state, found.pid) == ("running", first.pid)
    assert lifecycle.alive(first.pid)


def test_a_full_answer_from_a_process_rlx_cannot_tell_ends_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ended: list[int] = []
    monkeypatch.setattr(lifecycle, "_get", lambda *args, **kwargs: {"full": True})
    monkeypatch.setattr(lifecycle, "_bridge_of", lambda state, where: None)
    monkeypatch.setattr(lifecycle, "_ours", lambda pid, where: None)
    monkeypatch.setattr(lifecycle, "alive", lambda pid: True)
    monkeypatch.setattr(lifecycle, "_listening", lambda port: True)

    def terminated(pid: int, where: Path) -> bool:
        ended.append(pid)
        return True

    monkeypatch.setattr(lifecycle, "_terminated", terminated)
    monkeypatch.setattr(lifecycle, "HEALTH_RETRY_S", 0.01, raising=False)
    state = slot_files.State(pid=4242, port=24000, started_at=0.0, version="t")
    assert lifecycle._answering(tmp_path, state, "t" * 43) == {"full": True}
    with pytest.raises(lifecycle.BridgeError):
        lifecycle._end(tmp_path, state)
    assert ended == []


def test_the_doctor_row_says_when_the_bridge_was_full(tmp_path: Path) -> None:
    directory = tmp_path / "slot-5"
    directory.mkdir()
    slot_files.write_config(
        directory,
        slot_files.Config("us-east-1", "us.amazon.ergo-1.0", directory / "ergo.key", 60.0),
    )
    slot_files.write_state(
        directory,
        slot_files.State(pid=0, port=24000, started_at=0.0, version="t", full_at=100.0),
    )
    assert slot_files.read_state(directory) == slot_files.State(
        pid=0, port=24000, started_at=0.0, version="t", full_at=100.0
    )
    row = doctor.row(directory, 5)
    assert row is not None and row.ok
    assert "full 1970-01-01 00:01 UTC" in row.detail and "503" in row.detail
    # Claude Code retries a turned-away turn for a few seconds only, then stops it ("The API
    # is at capacity", reviewer-eg1 round 6): the row says so, never that it is simply retried.
    assert row.detail.endswith(
        "; it was full 1970-01-01 00:01 UTC and turned connections away with a 503, which "
        "Claude Code retries only for a few seconds: a turn sent then may have stopped with a "
        "capacity error, and sending it again goes on"
    ), row.detail
    assert "503 Claude Code retries" not in row.detail


def test_a_listeners_answer_nested_past_pythons_depth_is_no_answer() -> None:
    nested = b"[" * 10_000  # under the answer's size cap, past Python's depth
    assert len(nested) <= lifecycle.ANSWER_CAP
    with _Answers(_http(nested)) as listener:
        assert lifecycle._get(listener.port, "/_bridge/health") is None


def test_a_503_is_read_as_a_full_bridge_not_as_no_answer() -> None:
    full = (
        b"HTTP/1.1 503 Service Unavailable\r\ncontent-type: application/json\r\n"
        b"content-length: 2\r\nconnection: close\r\n\r\n{}"
    )
    with _Answers(full) as listener:
        assert lifecycle._get(listener.port, "/_bridge/health") == {"full": True}
        assert lifecycle._proven(listener.port, 4242, "t" * 43) is None


def _room_for(files: int) -> None:
    """This test process's own open-file limit raised to ``files`` where it is lower (POSIX),
    or the test skipped when the system will not."""
    if sys.platform == "win32":
        return
    import resource

    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft == resource.RLIM_INFINITY or soft >= files:
        return
    if hard != resource.RLIM_INFINITY and hard < files:
        pytest.skip(f"this process may open {hard} files, and the test needs {files}")
    resource.setrlimit(resource.RLIMIT_NOFILE, (files, hard))


STARTER = """
import sys, time
from pathlib import Path
from aisquare.services import bedrock_bridge
slot = bedrock_bridge.BridgeSlot(Path(sys.argv[1]), sys.argv[2], sys.argv[3], Path(sys.argv[4]))
running = bedrock_bridge.ensure_running(slot)
print(running.pid, running.port, flush=True)
time.sleep(120)  # runs on, never collecting the bridge it started (as the rlx app would)
"""


def test_a_frozen_bridge_another_process_started_is_replaced_by_the_helper(
    slot: bedrock_bridge.BridgeSlot, monkeypatch: pytest.MonkeyPatch
) -> None:
    if sys.platform == "win32":
        pytest.skip("freezes the bridge with SIGSTOP")
    import signal

    monkeypatch.setattr(lifecycle, "STOP_WAIT_S", 1.0)  # a frozen process sits SIGTERM out
    monkeypatch.setattr(lifecycle, "HEALTH_TIMEOUT_S", 1.0)

    starter = subprocess.Popen(
        [
            sys.executable,
            "-c",
            STARTER,
            str(slot.config_dir),
            slot.region,
            slot.profile,
            str(slot.key_path),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    frozen = 0
    try:
        assert starter.stdout is not None
        pid, port = (int(word) for word in starter.stdout.readline().split())
        frozen = pid
        _settings_written(slot, lifecycle._running(lifecycle.real(slot.config_dir), port, pid))
        os.kill(pid, signal.SIGSTOP)  # it answers nothing now, and its starter runs on

        status, out, err = lifecycle.helper_token(slot.config_dir)  # Claude Code's, its own

        assert (status, err) == (0, ""), err
        found = bedrock_bridge.status(slot.config_dir)
        assert found.state == "running" and found.pid not in (None, pid)
        assert found.port == port
        assert out.strip() == slot_files.read_token(slot.config_dir)
    finally:
        if frozen:
            with contextlib.suppress(OSError):
                os.kill(frozen, signal.SIGKILL)
        starter.kill()
        starter.wait(timeout=10)  # and with it the zombie it never collected


# --- follow-ups after round 6 (reviewer seq 11787): rlx's own failed call, the lines no test held


OWN_SIDE_ERRORS = [
    "EADDRNOTAVAIL",
    "EMFILE",
    "ENFILE",
    "ENOBUFS",
    "ENOMEM",
    "EPERM",
    "EACCES",
    "EAGAIN",
    "ENETDOWN",
    "ENETUNREACH",
    "EHOSTUNREACH",
]
"""Errors a call of rlx's fails with on rlx's own side: no free port, file, buffer or memory; a
connect the system does not allow (a firewall: EPERM, EACCES); no room to send now (EAGAIN); a
network the system calls down or unreachable, even to loopback (reviewer-eg1, seq 11943)."""

KEPT_THROUGH = ["EADDRNOTAVAIL", "EMFILE", "ENFILE", "ENOBUFS", "ENOMEM", "EACCES"]
"""Those a live bridge is shown kept through, end to end: each kind of want, one of each."""

WSA_OWN_SIDE = {
    "WSAEADDRNOTAVAIL": 10049,
    "WSAEMFILE": 10024,
    "WSAENOBUFS": 10055,
    "WSAEACCES": 10013,
    "WSAEWOULDBLOCK": 10035,
    "WSAENETDOWN": 10050,
    "WSAENETUNREACH": 10051,
    "WSAEHOSTUNREACH": 10065,
}
"""The same wants as Windows says them, by name, with the number Windows gives each where this
``errno`` has none: a number the bridge never answers with reads as rlx's own side anywhere."""

WSA_BRIDGE_SIDE = ["WSAECONNREFUSED", "WSAECONNRESET", "WSAECONNABORTED", "WSAETIMEDOUT"]
"""The listener's own answers as Windows says them: still no answer, never rlx's side."""


def _failing_with(error: OSError) -> Any:
    """A stand-in for ``socket.create_connection`` that fails every call with ``error``."""

    def connect(*args: object, **kwargs: object) -> Any:
        raise error

    return connect


def _own_side(name: str) -> OSError:
    code = getattr(errno, name)
    return OSError(code, os.strerror(code))


@pytest.mark.parametrize("name", OWN_SIDE_ERRORS)
def test_a_call_that_fails_on_rlxs_side_reads_as_a_full_bridge_never_a_gone_one(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    import socket

    monkeypatch.setattr(socket, "create_connection", _failing_with(_own_side(name)))
    assert lifecycle._get(24000, lifecycle.HEALTH_PATH) == lifecycle.FULL_ANSWER
    assert lifecycle._proven(24000, 4242, "t" * 43) is None  # busy: not proven, not gone
    assert lifecycle._post(24000, "t" * 43, lifecycle.STOP_PATH) == lifecycle.FULL


@pytest.mark.parametrize("name", WSA_OWN_SIDE)
def test_a_windows_error_on_rlxs_side_reads_as_a_full_bridge(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    import socket

    code = getattr(errno, name, WSA_OWN_SIDE[name])  # Windows' own; its number elsewhere
    error = OSError(code, "a Windows socket error")
    monkeypatch.setattr(socket, "create_connection", _failing_with(error))
    assert lifecycle._get(24000, lifecycle.HEALTH_PATH) == lifecycle.FULL_ANSWER
    assert lifecycle._proven(24000, 4242, "t" * 43) is None
    assert lifecycle._post(24000, "t" * 43, lifecycle.STOP_PATH) == lifecycle.FULL


@pytest.mark.parametrize("name", WSA_BRIDGE_SIDE)
def test_a_windows_refusal_reset_or_timeout_is_still_no_answer(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    import socket

    code = getattr(errno, name, None)
    if code is None:
        pytest.skip(f"{name}: Windows' socket errors, which this errno does not name")
    monkeypatch.setattr(socket, "create_connection", _failing_with(OSError(code, name)))
    assert lifecycle._get(24000, lifecycle.HEALTH_PATH) is None
    assert lifecycle._post(24000, "t" * 43, lifecycle.STOP_PATH) is None


@pytest.mark.parametrize(
    "error",
    [
        ConnectionRefusedError(errno.ECONNREFUSED, "refused"),
        TimeoutError("timed out"),
        TimeoutError(errno.ETIMEDOUT, "timed out"),
        ConnectionResetError(errno.ECONNRESET, "reset"),
        ConnectionAbortedError(errno.ECONNABORTED, "aborted"),
        BrokenPipeError(errno.EPIPE, "broken pipe"),
        OSError(errno.ESHUTDOWN, "cut off"),
        http.client.RemoteDisconnected("hung up"),
        # A reset as macOS says it, to a call on a socket the listener just reset
        # (reviewer-fu2, round 1, 1): read as rlx's side, a resetting bridge was kept.
        OSError(errno.EINVAL, "Invalid argument"),
        OSError(errno.EPROTOTYPE, "Protocol wrong type for socket"),
    ],
    ids=[
        "refused",
        "timeout",
        "etimedout",
        "reset",
        "aborted",
        "pipe",
        "shutdown",
        "hung-up",
        "einval",
        "eprototype",
    ],
)
def test_a_refused_or_timed_out_call_is_still_no_answer(
    monkeypatch: pytest.MonkeyPatch, error: OSError
) -> None:
    import socket

    monkeypatch.setattr(socket, "create_connection", _failing_with(error))
    assert lifecycle._get(24000, lifecycle.HEALTH_PATH) is None
    assert lifecycle._post(24000, "t" * 43, lifecycle.STOP_PATH) is None


def test_a_call_with_no_thread_for_its_deadline_reads_as_a_full_bridge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_thread(self: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    with _Answers(_http(json.dumps({"ok": True}).encode())) as listener:
        monkeypatch.setattr(threading.Timer, "start", no_thread)
        assert lifecycle._get(listener.port, lifecycle.HEALTH_PATH) == lifecycle.FULL_ANSWER


@pytest.mark.parametrize("name", KEPT_THROUGH)
def test_rlxs_own_failed_calls_end_no_bridge_and_renew_no_token(
    slot: bedrock_bridge.BridgeSlot, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    import socket

    first = bedrock_bridge.ensure_running(slot)
    _settings_written(slot, first)
    token = first.token_path.read_text(encoding="ascii").strip()
    monkeypatch.setattr(lifecycle, "START_WAIT_S", 2.0)  # a start that cannot be reached
    with pytest.MonkeyPatch.context() as patch:  # every call fails, longer than both tries
        patch.setattr(socket, "create_connection", _failing_with(_own_side(name)))
        status, out, err = lifecycle.helper_token(slot.config_dir)
        assert lifecycle.alive(first.pid), "a healthy bridge was ended for rlx's own failed call"
        kept = bedrock_bridge.ensure_running(slot, wait_s=2.0)
        found = bedrock_bridge.status(slot.config_dir)
    assert lifecycle.alive(first.pid)
    assert first.token_path.read_text(encoding="ascii").strip() == token
    # kept as a full bridge its start token proves is: the token it has, never a new one
    assert (status, out.strip(), err) == (0, token, "")
    assert kept.pid == first.pid
    assert (found.state, found.pid) == ("running", first.pid)
    assert bedrock_bridge.status(slot.config_dir).state == "running"  # and it answers as before


def _helper_ready(slot: bedrock_bridge.BridgeSlot, port: int) -> Path:
    """The slot as the provider leaves it, its settings naming ``port``; its real directory."""
    config_dir = lifecycle.real(slot.config_dir)
    slot_files.write_config(config_dir, lifecycle._config(slot))
    slot_files.ensure_token(config_dir)
    settings = {"env": {BASE_URL_VAR: f"http://127.0.0.1:{port}"}}
    (config_dir / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    return config_dir


FULL_HTTP = (
    b"HTTP/1.1 503 Service Unavailable\r\ncontent-type: application/json\r\n"
    b"content-length: 2\r\nconnection: close\r\n\r\n{}"
)


@pytest.mark.parametrize("how", ["full", "own_side"])
def test_a_process_rlx_cannot_tell_gets_no_token_from_the_helper_when_full_or_unreached(
    slot: bedrock_bridge.BridgeSlot, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    import socket

    monkeypatch.setattr(lifecycle, "_ours", lambda pid, where: None)  # as on Windows
    monkeypatch.setattr(lifecycle, "HEALTH_RETRY_S", 0.05, raising=False)
    other = _sleeper()
    try:
        with _Answers(FULL_HTTP) as listener:
            config_dir = _helper_ready(slot, listener.port)
            token = slot_files.read_token(config_dir)
            _state_naming(config_dir, other.pid, listener.port, "")  # no start token to tell by
            with pytest.MonkeyPatch.context() as patch:
                if how == "own_side":
                    patch.setattr(socket, "create_connection", _failing_with(_own_side("EMFILE")))
                status, out, err = lifecycle.helper_token(slot.config_dir)
        assert (status, out) == (1, ""), "the token went to a process rlx cannot tell"
        assert token is not None and token not in err
        assert other.poll() is None, "a process rlx cannot tell was ended"
    finally:
        _ended(other)


class _Proving(Recorder):
    """A listener that answers rlx as the slot's bridge, process ``pid``, would: the proof made
    with the slot's token; health with ``health`` (``None``: the 503 a full bridge gives), its
    first ``full_first`` asks with that 503 all the same; and a stop with ``stop_status`` (0:
    no answer at all, the connection closed). It keeps every request it was sent."""

    def __init__(
        self,
        config_dir: Path,
        pid: int,
        health: dict[str, Any] | None,
        stop_status: int = 200,
        full_first: int = 0,
    ) -> None:
        self.config_dir, self.pid = config_dir, pid
        self.health, self.stop_status = health, stop_status
        self.full_first = full_first
        super().__init__(handler=_Proves)


class _Proves(_Recording):
    server: _Proving

    def _said(self, status: int, said: dict[str, Any]) -> None:
        body = json.dumps(said).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _answer(self) -> None:
        from aisquare.services.bedrock_bridge import server

        self.server.seen.append((self.command, self.path, dict(self.headers.items())))
        self.rfile.read(int(self.headers.get("content-length") or 0))
        if self.command == "POST" and not self.server.stop_status:
            self.close_connection = True  # no answer: closed unanswered
        elif self.command == "POST":
            self._said(self.server.stop_status, {})
        elif self.path.startswith(server.PROOF):
            token = slot_files.read_token(self.server.config_dir) or ""
            nonce = self.path.partition("nonce=")[2]
            proof = server.proof(token, nonce, self.server.port, self.server.pid)
            self._said(200, {"proof": proof})
        elif self.server.health is None or self.server.full_first > 0:
            self.server.full_first -= 1
            self._said(503, {"type": "error"})
        else:
            self._said(200, self.server.health)

    do_GET = do_POST = _answer


class _Ended(Exception):
    """Raised by a test's stand-in for ``lifecycle._end``: the bridge would be ended here."""


def _never_ended(config_dir: Path, state: slot_files.State, *, asked: bool = False) -> None:
    raise _Ended(f"asked={asked}")


def _proven_bridge(monkeypatch: pytest.MonkeyPatch) -> None:
    """The process the slot's state names is its bridge by its start token and command line;
    ending it raises :class:`_Ended` instead."""
    monkeypatch.setattr(lifecycle, "_ours", lambda pid, where: True)
    monkeypatch.setattr(lifecycle, "_bridge_of", lambda state, where: True)
    monkeypatch.setattr(lifecycle, "HEALTH_RETRY_S", 0.05, raising=False)
    monkeypatch.setattr(lifecycle, "_end", _never_ended)


def test_a_bridge_that_proves_itself_then_answers_health_full_is_kept(
    slot: bedrock_bridge.BridgeSlot, monkeypatch: pytest.MonkeyPatch
) -> None:
    _proven_bridge(monkeypatch)
    other = _sleeper()
    try:
        with _Proving(lifecycle.real(slot.config_dir), other.pid, health=None) as full:
            config_dir = _helper_ready(slot, full.port)
            token = slot_files.read_token(config_dir)
            assert token is not None
            _state_naming(config_dir, other.pid, full.port, "")
            assert lifecycle._health(config_dir, full.port, other.pid, token) == {"full": True}
            found = bedrock_bridge.status(config_dir)
            assert (found.state, found.pid) == ("running", other.pid)
            assert bedrock_bridge.ensure_running(slot).pid == other.pid
            status, out, _ = lifecycle.helper_token(slot.config_dir)
            assert (status, out.strip()) == (0, token)
        assert other.poll() is None
    finally:
        _ended(other)


@pytest.mark.parametrize("said", [409, 503, 200, 404, 0])
def test_an_older_idle_bridge_is_asked_to_stop_only_if_still_idle_and_kept_when_it_refuses(
    slot: bedrock_bridge.BridgeSlot, monkeypatch: pytest.MonkeyPatch, said: int
) -> None:
    """A 200 is the older bridge agreeing to stop: waited for (``asked``) before it is
    signalled. Any other answer, or none (0), is no agreement: ended at once, never waited
    on for ``STOP_WAIT_S`` (tester-eg1, seq 11941)."""
    _proven_bridge(monkeypatch)
    config_dir = lifecycle.real(slot.config_dir)
    other = _sleeper()
    try:
        health = {"slot": str(config_dir), "pid": other.pid, "version": "0.0.0-older"}
        health["inflight"] = 0  # idle when asked: asked to stop, if it still is
        with _Proving(config_dir, other.pid, health=health, stop_status=said) as older:
            _helper_ready(slot, older.port)
            _state_naming(config_dir, other.pid, older.port, "")
            if said == 200:  # it agreed: ended as asked, then replaced
                with pytest.raises(_Ended, match="asked=True"):
                    bedrock_bridge.ensure_running(slot)
            elif said in (404, 0):  # it did not agree: ended unasked, then replaced
                with pytest.raises(_Ended, match="asked=False"):
                    bedrock_bridge.ensure_running(slot)
            else:  # 409: a request came in since; 503: it is full. Either way: busy, kept
                assert bedrock_bridge.ensure_running(slot).pid == other.pid
        stops = [path for method, path, _ in older.seen if method == "POST"]
        assert stops == [lifecycle.STOP_PATH + "?if_idle=1"]
        assert other.poll() is None
    finally:
        _ended(other)


def test_a_bridge_that_answers_full_once_is_asked_again_before_it_is_taken_for_gone(
    slot: bedrock_bridge.BridgeSlot, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Health answered full, by a bridge no start token proves (as on Windows), is asked once
    more before anything is decided: this rlx's bridge, answering the second time, is kept,
    never ended for a moment's 503 (reviewer-eg1, seq 11943, nit 4)."""
    from aisquare import __version__

    _proven_bridge(monkeypatch)
    monkeypatch.setattr(lifecycle, "_bridge_of", lambda state, where: None)  # cannot tell
    config_dir = lifecycle.real(slot.config_dir)
    other = _sleeper()
    try:
        health = {"slot": str(config_dir), "pid": other.pid, "version": __version__}
        with _Proving(config_dir, other.pid, health=health, full_first=1) as bridge:
            _helper_ready(slot, bridge.port)
            _state_naming(config_dir, other.pid, bridge.port, "")
            assert bedrock_bridge.ensure_running(slot).pid == other.pid
        asked = [path for method, path, _ in bridge.seen if path == lifecycle.HEALTH_PATH]
        assert len(asked) == 2, bridge.seen
        assert other.poll() is None
    finally:
        _ended(other)


def test_a_settings_file_nested_past_pythons_depth_names_no_bridge_and_raises_nothing(
    slot: bedrock_bridge.BridgeSlot,
) -> None:
    config_dir = _helper_ready(slot, 24000)
    (config_dir / "settings.json").write_text("[" * 10_000, encoding="utf-8")
    assert lifecycle.settings_port(config_dir) is None
    status, out, err = lifecycle.helper_token(slot.config_dir)
    assert (status, out) == (1, "")
    assert "settings name no bridge" in err


# --- follow-ups after tester round 5 (seq 11824): a 503 to the proof, R5-10 and R5-11 --------


@pytest.mark.parametrize("told", ["start_token", "cannot_tell"])
def test_a_listener_that_answers_full_to_everything_never_sees_the_token(
    slot: bedrock_bridge.BridgeSlot, monkeypatch: pytest.MonkeyPatch, told: str
) -> None:
    """A 503 to the proof is a full bridge's: busy, never proven, so health is never asked
    with the token. Kept, its token handed out, only where the start token proves the pid is
    the slot's bridge (here a live bridge whose port the forger holds, as when a bridge has
    closed its listener and not yet exited). Where rlx cannot tell the pid (Windows: no
    command line, no start token), status says it does not answer, a start ends nothing and
    the helper prints no token."""
    monkeypatch.setattr(lifecycle, "HEALTH_RETRY_S", 0.05, raising=False)
    config_dir = lifecycle.real(slot.config_dir)
    other: subprocess.Popen[bytes] | None = None
    try:
        with Forger("full", config_dir) as forger:
            if told == "start_token":
                pid = bedrock_bridge.ensure_running(slot).pid
                _helper_ready(slot, forger.port)
                _named_at(config_dir, forger.port)
            else:
                monkeypatch.setattr(lifecycle, "_ours", lambda pid, where: None)  # as on Windows
                other = _sleeper()
                pid = other.pid
                _helper_ready(slot, forger.port)
                _state_naming(config_dir, pid, forger.port, "")  # no start token to tell by
            token = slot_files.read_token(config_dir)
            assert token is not None

            found = bedrock_bridge.status(config_dir)  # the doctor
            row = doctor.row(config_dir, 9)
            assert row is not None
            if told == "start_token":
                assert (found.state, found.pid) == ("running", pid)  # full is running
                assert row.ok
                assert bedrock_bridge.ensure_running(slot).pid == pid  # kept, never ended
                status, out, err = lifecycle.helper_token(slot.config_dir)
                assert (status, out.strip(), err) == (0, token, "")  # the token it already has
                assert bedrock_bridge.stop(config_dir) is True  # by its start token
                assert not lifecycle.alive(pid)
            else:
                assert (found.state, found.pid) == ("unresponsive", pid)
                assert not row.ok and row.fix == doctor.UNRESPONSIVE_FIX
                assert "not answering" in row.detail
                with pytest.raises(bedrock_bridge.BridgeError) as raised:
                    bedrock_bridge.ensure_running(slot)
                assert str(pid) not in str(raised.value)
                status, out, err = lifecycle.helper_token(slot.config_dir)
                assert (status, out) == (1, "") and token not in err
                assert bedrock_bridge.stop(config_dir) is False  # cannot tell: nothing ended
                assert other is not None and other.poll() is None
            assert slot_files.read_token(config_dir) == token  # no start: no new token
        assert not forger.carried(token), "the token went to a listener that proved nothing"
        assert forger.seen, "the listener was never asked to prove itself"
        asked = sorted({(method, path.partition("?")[0]) for method, path, _ in forger.seen})
        assert asked == [("GET", "/_bridge/proof")], asked
        assert forger.turned_away == 0
    finally:
        if other is not None:
            _ended(other)


# --- the bridge is kept while the slot's Claude Code sessions run on it ---------------------


def _session_beside(config_dir: Path, pid: int) -> None:
    """``sessions/<pid>.json`` as a running Claude Code session of the slot keeps it."""
    from aisquare.services.bedrock_bridge import server

    sessions = config_dir / server.SESSIONS
    sessions.mkdir(exist_ok=True)
    said = {"pid": pid, "startedAt": int(time.time() * 1000)}
    (sessions / f"{pid}.json").write_text(json.dumps(said), encoding="utf-8")
    assert server.sessions_running(config_dir) == [pid]


@pytest.mark.parametrize("session", [True, False], ids=["a_session_runs", "no_session"])
def test_an_older_bridge_is_kept_and_never_asked_to_stop_while_a_session_runs_on_it(
    slot: bedrock_bridge.BridgeSlot, monkeypatch: pytest.MonkeyPatch, session: bool
) -> None:
    _proven_bridge(monkeypatch)
    config_dir = lifecycle.real(slot.config_dir)
    other, claude = _sleeper(), _sleeper()  # the older bridge; a Claude Code session
    try:
        health = {"slot": str(config_dir), "pid": other.pid, "version": "0.0.0-older"}
        health["inflight"] = 0  # idle between turns: no request in flight
        with _Proving(config_dir, other.pid, health=health, stop_status=200) as older:
            _helper_ready(slot, older.port)
            _state_naming(config_dir, other.pid, older.port, "")
            token = slot_files.read_token(config_dir)
            if session:
                _session_beside(config_dir, claude.pid)
                running = bedrock_bridge.ensure_running(slot)
                assert (running.pid, running.port) == (other.pid, older.port)
                status, out, _ = lifecycle.helper_token(slot.config_dir)
                assert (status, out.strip()) == (0, token)
                assert slot_files.read_token(config_dir) == token  # no start, no new token
            else:  # as before: asked to stop once idle, then replaced
                with pytest.raises(_Ended, match="asked=True"):
                    bedrock_bridge.ensure_running(slot)
        stops = [path for method, path, _ in older.seen if method == "POST"]
        assert stops == ([] if session else [lifecycle.STOP_PATH + "?if_idle=1"])
        assert other.poll() is None
    finally:
        _ended(other)
        _ended(claude)


@pytest.mark.parametrize("session", [True, False], ids=["a_session_runs", "no_session"])
def test_a_bridge_that_misses_its_checks_is_not_ended_while_a_session_runs_on_it(
    slot: bedrock_bridge.BridgeSlot, monkeypatch: pytest.MonkeyPatch, session: bool
) -> None:
    _proven_bridge(monkeypatch)
    checks: list[object] = []
    monkeypatch.setattr(lifecycle, "_health", lambda *args: checks.append(args))  # no answer
    config_dir = lifecycle.real(slot.config_dir)
    other, claude = _sleeper(), _sleeper()  # the slot's bridge; a Claude Code session
    try:
        port = _free_port()
        _helper_ready(slot, port)
        _state_naming(config_dir, other.pid, port, "")
        token = slot_files.read_token(config_dir)
        assert token is not None
        if session:
            _session_beside(config_dir, claude.pid)
            with pytest.raises(bedrock_bridge.BridgeError) as raised:
                bedrock_bridge.ensure_running(slot)
            said = str(raised.value)
            assert "sessions run on it" in said and str(other.pid) not in said
            # the way out, named: a bridge that stays so cannot heal while they run
            assert "(1 now)" in said and "end those sessions" in said, said
            assert said.endswith("then try again: rlx starts a new bridge then"), said
            assert raised.value.kept  # it runs: never worded as one that did not start
            status, out, err = lifecycle.helper_token(slot.config_dir)
            assert (status, out) == (1, "") and token not in err
            assert "end those sessions" in err
        else:  # as before: ended, then replaced
            with pytest.raises(_Ended, match="asked=False"):
                bedrock_bridge.ensure_running(slot)
        assert len(checks) >= 2  # asked twice before it is taken for one that does not answer
        assert slot_files.read_token(config_dir) == token  # no start, no new token
        assert slot_files.read_state(config_dir) is not None
        assert other.poll() is None
    finally:
        _ended(other)
        _ended(claude)


def test_the_removal_counts_the_slots_sessions_by_the_check_that_keeps_the_port(
    slot: bedrock_bridge.BridgeSlot, tmp_path: Path
) -> None:
    """``running_sessions``, which the slot's removal asks before it stops the bridge, is the
    check that keeps the bridge's port (``server.sessions_running``), at the slot's real place
    whichever spelling names it: a session gone is not counted."""
    config_dir = lifecycle.real(slot.config_dir)
    assert bedrock_bridge.running_sessions(slot.config_dir) == 0
    claude = _sleeper()
    try:
        _session_beside(config_dir, claude.pid)
        assert bedrock_bridge.running_sessions(slot.config_dir) == 1
        if can_symlink():
            link = tmp_path / "slot-link"
            link.symlink_to(config_dir, target_is_directory=True)
            assert bedrock_bridge.running_sessions(link) == 1
    finally:
        _ended(claude)
    assert bedrock_bridge.running_sessions(slot.config_dir) == 0


def test_a_bridge_of_another_rlx_version_keeps_its_sessions_and_its_port(
    slot: bedrock_bridge.BridgeSlot, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = bedrock_bridge.ensure_running(slot)
    claude = _sleeper()
    try:
        _session_beside(lifecycle.real(slot.config_dir), claude.pid)
        monkeypatch.setattr(lifecycle, "__version__", "999.0.0", raising=False)  # rlx was updated
        second = bedrock_bridge.ensure_running(slot)
        assert (second.pid, second.port) == (first.pid, first.port)
        assert lifecycle.alive(first.pid)
    finally:
        _ended(claude)
    log = (slot_files.folder(slot.config_dir) / slot_files.LOG).read_text(encoding="utf-8")
    assert "stop asked" not in log and "stop refused" not in log


@pytest.mark.skipif(sys.platform == "win32", reason="SIGSTOP holds a process without ending it")
def test_a_bridge_that_stopped_answering_keeps_its_port_while_a_session_runs_on_it(
    slot: bedrock_bridge.BridgeSlot, monkeypatch: pytest.MonkeyPatch
) -> None:
    import signal

    monkeypatch.setattr(lifecycle, "STOP_WAIT_S", 1.0)
    monkeypatch.setattr(lifecycle, "HEALTH_TIMEOUT_S", 0.5)
    hold, go_on = getattr(signal, "SIGSTOP"), getattr(signal, "SIGCONT")  # noqa: B009
    first = bedrock_bridge.ensure_running(slot)
    claude = _sleeper()
    try:
        _session_beside(lifecycle.real(slot.config_dir), claude.pid)
        os.kill(first.pid, hold)  # alive, holding its port, answering nothing
        try:
            with pytest.raises(bedrock_bridge.BridgeError):
                bedrock_bridge.ensure_running(slot)
            assert lifecycle.alive(first.pid)
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.kill(first.pid, go_on)
        again = bedrock_bridge.ensure_running(slot)  # it answers again: the same bridge
        assert (again.pid, again.port) == (first.pid, first.port)
    finally:
        _ended(claude)
