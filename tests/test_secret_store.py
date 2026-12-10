"""rlx's own secrets in the system's credential store (#52, hub #4532 and #4593):
``core.secret_store``'s four calls on each platform's store, and the brain's secret methods.

Every store here is a FAKE (the suite's guard keeps the machine's own unreachable): a
``security`` and a ``secret-tool`` that keep their items in a JSON file and log the command
lines they were given (POSIX only), and a Credential Manager of ctypes' three calls. Each
check also says what must never happen: a value on a command line, in a message, or in a
file of rlx's, and a store that is missing or locked falling back to plaintext.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from aisquare.core import secret_store
from aisquare.services import brain

VALUE = "sk-ant-api03-secret-canary-0a1b2c"

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="the fakes are POSIX scripts")

# The fake `security`: `-i` reads `add-generic-password -U -a "NAME" -s "SERVICE" -X "HEX"`
# lines from stdin, at most 4095 characters each, as securitytool's MAX_LINE_LEN keeps (a
# longer one is cut, and so fails); `find-generic-password -a NAME -s SERVICE -w` prints the
# item; `delete-generic-password -a NAME -s SERVICE` deletes it. Exit 44 for an item it lacks,
# as the real one does; 36 for every call when the store is locked.
FAKE_SECURITY = r"""
import json, os, shlex, sys
store = os.environ["FAKE_STORE"]
items = json.load(open(store)) if os.path.exists(store) else {}
with open(os.environ["FAKE_ARGV_LOG"], "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\n")
if os.path.exists(store + ".locked"):
    sys.exit(36)
def opt(args, flag):
    return args[args.index(flag) + 1]
args = sys.argv[1:]
if args == ["-i"]:
    for line in sys.stdin.read().splitlines():
        if len(line) > 4095:
            sys.exit(1)
        words = shlex.split(line)
        if words and words[0] == "add-generic-password":
            key = opt(words, "-s") + "/" + opt(words, "-a")
            items[key] = bytes.fromhex(opt(words, "-X")).decode()
    json.dump(items, open(store, "w"))
    sys.exit(0)
key = opt(args, "-s") + "/" + opt(args, "-a")
if args[0] == "find-generic-password":
    if key not in items:
        sys.exit(44)
    print(items[key])
elif args[0] == "delete-generic-password":
    if key not in items:
        sys.exit(44)
    del items[key]
    json.dump(items, open(store, "w"))
"""

# The fake `secret-tool`: `store`, `lookup` and `clear`, by `service` and `account`, the
# secret on stdin. Exit 1, silently, for an item it lacks; with no service running, exit 1
# and say so on stderr, as the real one does.
FAKE_SECRET_TOOL = r"""
import json, os, sys
store = os.environ["FAKE_STORE"]
items = json.load(open(store)) if os.path.exists(store) else {}
with open(os.environ["FAKE_ARGV_LOG"], "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\n")
if os.path.exists(store + ".locked"):
    sys.stderr.write("secret-tool: Cannot autolaunch D-Bus without X11 $DISPLAY\n")
    sys.exit(1)
args = sys.argv[1:]
attrs = [a for a in args[1:] if not a.startswith("--")]
key = "/".join(attrs)
if args[0] == "store":
    items[key] = sys.stdin.read()
    json.dump(items, open(store, "w"))
elif args[0] == "lookup":
    if key not in items:
        sys.exit(1)
    sys.stdout.write(items[key])
elif args[0] == "clear":
    if key not in items:
        sys.exit(1)
    del items[key]
    json.dump(items, open(store, "w"))
"""


class FakeCredentialManager:
    """advapi32's three calls, over a dict; every call fails ``error`` when it is set, and a
    blob over CRED_MAX_CREDENTIAL_BLOB_SIZE (2,560 bytes) fails ERROR_INVALID_PARAMETER."""

    def __init__(self) -> None:
        self.items: dict[str, bytes] = {}
        self.error = 0
        self.targets: list[str] = []

    def write(self, target: str, blob: bytes) -> int:
        self.targets.append(target)
        if self.error:
            return self.error
        if len(blob) > 2560:
            return 87
        self.items[target] = blob
        return 0

    def read(self, target: str) -> tuple[int, bytes]:
        self.targets.append(target)
        if self.error:
            return self.error, b""
        if target not in self.items:
            return 1168, b""
        return 0, self.items[target]

    def delete(self, target: str) -> int:
        self.targets.append(target)
        if self.error:
            return self.error
        return 0 if self.items.pop(target, None) is not None else 1168


def _script(path: Path, text: str) -> Path:
    """``text``, a Python script run by this interpreter (never one found on ``PATH``)."""
    path.write_text(f"#!{sys.executable}\n{text.lstrip()}")
    path.chmod(0o755)
    return path


@pytest.fixture
def fake_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A fake `security` and `secret-tool`, their store `tmp_path/store.json` (the fake's
    stand-in for the system's), and the argv log `tmp_path/argv.log`."""
    tools = tmp_path / "tools"
    tools.mkdir()
    security = _script(tools / "security", FAKE_SECURITY)
    _script(tools / "secret-tool", FAKE_SECRET_TOOL)
    monkeypatch.setenv("FAKE_STORE", str(tmp_path / "store.json"))
    monkeypatch.setenv("FAKE_ARGV_LOG", str(tmp_path / "argv.log"))
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(secret_store, "SECURITY_TOOL", str(security))
    monkeypatch.setattr(secret_store, "SECRET_TOOL", "secret-tool")
    yield tmp_path


BACKENDS = ["keychain", "secret_service"]


def _use(backend: str, monkeypatch: pytest.MonkeyPatch) -> None:
    made = {
        "keychain": secret_store._Keychain,
        "secret_service": secret_store._SecretService,
    }[backend]
    monkeypatch.setattr(secret_store, "_backend", made)


@posix_only
@pytest.mark.parametrize("backend", BACKENDS)
def test_put_get_has_and_delete_keep_a_value_in_the_store_alone(
    backend: str, fake_tools: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use(backend, monkeypatch)
    assert not secret_store.has("ANTHROPIC_API_KEY")
    secret_store.put("ANTHROPIC_API_KEY", VALUE)
    assert secret_store.has("ANTHROPIC_API_KEY")
    assert secret_store.get(["ANTHROPIC_API_KEY", "AWS_SESSION_TOKEN"]) == {
        "ANTHROPIC_API_KEY": VALUE
    }
    secret_store.put("ANTHROPIC_API_KEY", VALUE + "-2")
    assert secret_store.get(["ANTHROPIC_API_KEY"]) == {"ANTHROPIC_API_KEY": VALUE + "-2"}
    secret_store.delete("ANTHROPIC_API_KEY")
    secret_store.delete("ANTHROPIC_API_KEY")  # gone already is fine
    assert not secret_store.has("ANTHROPIC_API_KEY")
    # Never on a command line: the store's own file is the system store's stand-in.
    argv = (fake_tools / "argv.log").read_text()
    assert VALUE not in argv and VALUE.encode().hex() not in argv
    assert "ANTHROPIC_API_KEY" in argv


@posix_only
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_locked_or_missing_service_raises_naming_no_value_and_writes_no_file(
    backend: str, fake_tools: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use(backend, monkeypatch)
    (fake_tools / "store.json.locked").write_text("")
    home = fake_tools / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(home)
    for call in (
        lambda: secret_store.put("ANTHROPIC_API_KEY", VALUE),
        lambda: secret_store.get(["ANTHROPIC_API_KEY"]),
        lambda: secret_store.has("ANTHROPIC_API_KEY"),
    ):
        with pytest.raises(secret_store.SecretStoreError) as raised:
            call()
        assert VALUE not in str(raised.value) and "D-Bus" not in str(raised.value)
    # No plaintext fallback (hub #4593): nothing was written, anywhere.
    assert not (fake_tools / "store.json").exists()
    assert list(home.iterdir()) == []


@posix_only
def test_with_no_secret_tool_linux_keeps_nothing_and_says_why(
    fake_tools: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use("secret_service", monkeypatch)
    monkeypatch.setattr(secret_store, "SECRET_TOOL", "rlx-no-such-secret-tool")
    home = fake_tools / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    with pytest.raises(secret_store.SecretStoreError, match="secret-tool is not installed"):
        secret_store.put("ANTHROPIC_API_KEY", VALUE)
    assert list(home.iterdir()) == []
    for path in fake_tools.rglob("*"):
        if path.is_file():
            assert VALUE not in path.read_text(errors="replace"), path


def test_windows_keeps_a_value_in_credential_manager_and_says_why_it_cannot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeCredentialManager()
    monkeypatch.setattr(secret_store, "_windows_api", lambda: fake)
    monkeypatch.setattr(secret_store, "_backend", secret_store._CredentialManager)
    secret_store.put("ANTHROPIC_FOUNDRY_API_KEY", VALUE)
    (target,) = fake.items
    assert target == "rlx.claude-code/ANTHROPIC_FOUNDRY_API_KEY"
    assert fake.items[target].startswith(b"rlx:1:") and fake.items[target].endswith(VALUE.encode())
    assert secret_store.get(["ANTHROPIC_FOUNDRY_API_KEY", "ANTHROPIC_API_KEY"]) == {
        "ANTHROPIC_FOUNDRY_API_KEY": VALUE
    }
    secret_store.delete("ANTHROPIC_FOUNDRY_API_KEY")
    secret_store.delete("ANTHROPIC_FOUNDRY_API_KEY")
    assert not secret_store.has("ANTHROPIC_FOUNDRY_API_KEY")
    # Credential Manager unavailable (ERROR_NO_SUCH_LOGON_SESSION): no fallback.
    fake.error = 1312
    with pytest.raises(secret_store.SecretStoreError, match="error 1312") as raised:
        secret_store.put("ANTHROPIC_API_KEY", VALUE)
    assert VALUE not in str(raised.value)
    assert fake.items == {}


#: An AWS session token as long as STS gives: 4 KB, longer than one Keychain line or one
#: Windows credential holds.
LONG = "FQoGZXIvYXdzE" + "A1b2C3d4" * 510 + "end"


@posix_only
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_4_kb_value_round_trips_in_pieces_and_leaves_none_behind(
    backend: str, fake_tools: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use(backend, monkeypatch)
    assert len(LONG) >= 4096
    secret_store.put("AWS_SESSION_TOKEN", LONG)
    assert secret_store.get(["AWS_SESSION_TOKEN"]) == {"AWS_SESSION_TOKEN": LONG}
    stored = json.loads((fake_tools / "store.json").read_text())
    if backend == "keychain":
        assert len(stored) > 1, "more than one Keychain line's worth: in pieces"
    # A shorter value in its place: no piece of the longer one is left.
    secret_store.put("AWS_SESSION_TOKEN", "short")
    assert secret_store.get(["AWS_SESSION_TOKEN"]) == {"AWS_SESSION_TOKEN": "short"}
    assert len(json.loads((fake_tools / "store.json").read_text())) == 1
    secret_store.put("AWS_SESSION_TOKEN", LONG)
    secret_store.delete("AWS_SESSION_TOKEN")
    assert json.loads((fake_tools / "store.json").read_text()) == {}
    argv = (fake_tools / "argv.log").read_text()
    assert LONG[:200] not in argv and LONG.encode().hex()[:200] not in argv


def test_a_4_kb_value_round_trips_in_credential_manager(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeCredentialManager()
    monkeypatch.setattr(secret_store, "_windows_api", lambda: fake)
    monkeypatch.setattr(secret_store, "_backend", secret_store._CredentialManager)
    secret_store.put("AWS_SESSION_TOKEN", LONG)
    assert all(len(blob) <= 2560 for blob in fake.items.values())
    assert len(fake.items) == 2
    assert secret_store.get(["AWS_SESSION_TOKEN"]) == {"AWS_SESSION_TOKEN": LONG}
    secret_store.delete("AWS_SESSION_TOKEN")
    assert fake.items == {}


class PieceStore:
    """A backend over a dict, one item a piece, ``most`` characters each: it can fail the
    put of chosen accounts, and records the order of what it wrote."""

    def __init__(self, most: int = 100) -> None:
        self.items: dict[str, str] = {}
        self.written: list[str] = []
        self.fail_on: set[str] = set()
        self._most = most

    def most(self, account: str) -> int | None:
        return self._most

    def put(self, account: str, value: str) -> None:
        if account in self.fail_on:
            raise secret_store.SecretStoreError(f"{account} could not be written (fake)")
        assert len(value) <= self._most, (account, len(value))
        self.written.append(account)
        self.items[account] = value

    def get(self, account: str) -> str | None:
        return self.items.get(account)

    def delete(self, account: str) -> None:
        self.items.pop(account, None)


@pytest.fixture
def pieces(monkeypatch: pytest.MonkeyPatch) -> PieceStore:
    store = PieceStore()
    monkeypatch.setattr(secret_store, "_backend", lambda: store)
    return store


def test_a_value_in_pieces_is_had_whole_or_not_at_all(pieces: PieceStore) -> None:
    secret_store.put("AWS_SESSION_TOKEN", LONG)
    assert len(pieces.items) > 2
    # The first piece, which says what the rest make, is written last.
    assert pieces.written[-1] == "AWS_SESSION_TOKEN"
    assert secret_store.get(["AWS_SESSION_TOKEN"]) == {"AWS_SESSION_TOKEN": LONG}
    # A piece gone: never a truncated value, but an error (hub #4532).
    gone = pieces.items.pop("AWS_SESSION_TOKEN.1")
    with pytest.raises(secret_store.SecretStoreError, match="in part only") as raised:
        secret_store.get(["AWS_SESSION_TOKEN"])
    assert LONG[:50] not in str(raised.value)
    # A piece not its own (another value's): its digest says so.
    pieces.items["AWS_SESSION_TOKEN.1"] = "x" * len(gone)
    with pytest.raises(secret_store.SecretStoreError, match="do not make the value"):
        secret_store.get(["AWS_SESSION_TOKEN"])
    # A first piece not as rlx keeps it.
    pieces.items["AWS_SESSION_TOKEN"] = "plain"
    with pytest.raises(secret_store.SecretStoreError, match="not as rlx keeps it"):
        secret_store.get(["AWS_SESSION_TOKEN"])


def test_a_delete_clears_every_piece_past_a_gap(pieces: PieceStore) -> None:
    secret_store.put("AWS_SESSION_TOKEN", LONG)
    last = max(pieces.items, key=lambda account: len(account))
    del pieces.items["AWS_SESSION_TOKEN.1"]
    # And a stray piece far along, as a failed put of another time could leave.
    pieces.items["AWS_SESSION_TOKEN.30"] = "stray"
    secret_store.delete("AWS_SESSION_TOKEN")
    assert pieces.items == {}, f"left {sorted(pieces.items)} (last was {last})"


def test_a_put_that_fails_leaves_no_piece_and_never_half_a_value(pieces: PieceStore) -> None:
    # A new value whose third piece cannot be written: nothing of it stays.
    pieces.fail_on = {"AWS_SESSION_TOKEN.2"}
    with pytest.raises(secret_store.SecretStoreError):
        secret_store.put("AWS_SESSION_TOKEN", LONG)
    assert pieces.items == {}
    # Over an older value: the name is not held, never the old start with a new end.
    pieces.fail_on = set()
    secret_store.put("AWS_SESSION_TOKEN", "B" * 700)
    pieces.fail_on = {"AWS_SESSION_TOKEN"}
    with pytest.raises(secret_store.SecretStoreError):
        secret_store.put("AWS_SESSION_TOKEN", LONG)
    assert secret_store.get(["AWS_SESSION_TOKEN"]) == {}
    assert pieces.items == {}
    # A shorter value over a longer one leaves none of the longer one's pieces.
    pieces.fail_on = set()
    secret_store.put("AWS_SESSION_TOKEN", LONG)
    secret_store.put("AWS_SESSION_TOKEN", "short")
    assert list(pieces.items) == ["AWS_SESSION_TOKEN"]


@posix_only
def test_a_piece_gone_from_the_keychain_fails_the_brains_get_never_truncates(
    fake_tools: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#4991's repro: a 4,100-character token in the fake Keychain, one piece removed."""
    _use("keychain", monkeypatch)
    token = "T" * 4100
    assert brain.answer("secret.set", {"name": "AWS_SESSION_TOKEN", "value": token}, brain.METHODS)[
        "ok"
    ]
    store = fake_tools / "store.json"
    items = json.loads(store.read_text())
    assert len(items) >= 3
    del items["rlx.claude-code/AWS_SESSION_TOKEN.1"]
    store.write_text(json.dumps(items))
    failed = brain.answer("secret.get", {"names": ["AWS_SESSION_TOKEN"]}, brain.METHODS)
    assert failed["ok"] is False
    assert failed["error"]["code"] == "secret_unavailable"
    assert "TTTT" not in json.dumps(failed)
    # And a delete then clears what is left, past the gap.
    assert brain.answer("secret.delete", {"name": "AWS_SESSION_TOKEN"}, brain.METHODS)["ok"]
    assert json.loads(store.read_text()) == {}


def test_names_and_values_are_checked_before_any_store_is_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    class Spy:
        def put(self, name: str, value: str) -> None:
            asked.append(name)

        def get(self, name: str) -> str | None:
            asked.append(name)
            return None

        def delete(self, name: str) -> None:
            asked.append(name)

    monkeypatch.setattr(secret_store, "_backend", Spy)
    for name in ["", "lower", "A B", "A;rm -rf", "A" * 101, "-a"]:
        with pytest.raises(secret_store.SecretStoreError):
            secret_store.put(name, VALUE)
    for value in ["", "x" * (secret_store.MAX_VALUE + 1), "line\nbreak", "é"]:
        with pytest.raises(secret_store.SecretStoreError) as raised:
            secret_store.put("ANTHROPIC_API_KEY", value)
        assert value not in str(raised.value) or value == ""
    assert asked == []


def test_the_guard_keeps_every_test_off_the_machines_own_store() -> None:
    with pytest.raises(secret_store.SecretStoreError):
        secret_store.put("ANTHROPIC_API_KEY", VALUE)


# --- the brain's secret methods -------------------------------------------------------


@pytest.fixture
def kept(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """The store, as a dict the brain's methods reach through core.secret_store."""
    items: dict[str, str] = {}

    def put(name: str, value: str) -> None:
        items[name] = value

    def get(names: list[str]) -> dict[str, str]:
        return {n: items[n] for n in names if n in items}

    def delete(name: str) -> None:
        items.pop(name, None)

    monkeypatch.setattr(secret_store, "put", put)
    monkeypatch.setattr(secret_store, "get", get)
    monkeypatch.setattr(secret_store, "delete", delete)
    return items


def _ask(method: str, **params: Any) -> dict[str, Any]:
    return brain.answer(method, params, brain.METHODS)


def test_the_brain_sets_gets_and_deletes_a_secret(kept: dict[str, str]) -> None:
    assert _ask("secret.set", name="ANTHROPIC_API_KEY", value=VALUE) == {"ok": True, "result": {}}
    assert kept == {"ANTHROPIC_API_KEY": VALUE}
    assert _ask("secret.get", names=["ANTHROPIC_API_KEY", "AWS_SESSION_TOKEN"]) == {
        "ok": True,
        "result": {"values": {"ANTHROPIC_API_KEY": VALUE}},
    }
    assert _ask("secret.delete", name="ANTHROPIC_API_KEY") == {"ok": True, "result": {}}
    assert kept == {}


def test_a_store_that_fails_is_secret_unavailable_naming_no_value(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def locked(name: str, value: str) -> None:
        raise secret_store.SecretStoreError("the Keychain did not take it (is it locked?)")

    def leaky(names: list[str]) -> dict[str, str]:
        raise RuntimeError(f"something went wrong with {VALUE}")

    monkeypatch.setattr(secret_store, "put", locked)
    monkeypatch.setattr(secret_store, "get", leaky)
    refused = _ask("secret.set", name="ANTHROPIC_API_KEY", value=VALUE)
    assert refused["ok"] is False
    assert refused["error"]["code"] == "secret_unavailable"
    assert "ANTHROPIC_API_KEY" in refused["error"]["message"]
    assert "locked" in refused["error"]["message"]
    failed = _ask("secret.get", names=["ANTHROPIC_API_KEY"])
    assert failed["error"] == {
        "code": "secret_unavailable",
        "message": "ANTHROPIC_API_KEY: the store failed (RuntimeError)",
    }
    out = capsys.readouterr()
    assert VALUE not in json.dumps([refused, failed]) + out.out + out.err


def test_the_brain_refuses_a_malformed_secret_request() -> None:
    for method, params in [
        ("secret.set", {"name": "ANTHROPIC_API_KEY"}),
        ("secret.set", {"value": VALUE}),
        ("secret.delete", {}),
        ("secret.get", {"names": "ANTHROPIC_API_KEY"}),
    ]:
        refused = brain.answer(method, params, brain.METHODS)
        assert refused["error"]["code"] == "invalid_params", (method, params)
        assert VALUE not in json.dumps(refused)


def test_the_brain_speaks_protocol_2() -> None:
    assert brain.PROTOCOLS == (2,)
