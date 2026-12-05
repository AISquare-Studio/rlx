"""Opt-in: a Kimi Code CLI agent at its monthly limit is handed to another Kimi slot rlx made
and resumes its own session there (#119, KB4, decision 115).

Run with ``AISQUARE_TEST_KIMI=1`` (``tests/run_kimi_native.py`` runs every
``tests/test_kimi_native*.py``). The real ``kimi`` on the native suite's loopback Messages stub
(``tests/test_claude_native.Stub``), each slot its own provider in its own ``config.toml``: the
stub under its own path (``/s<slot>``) and a fake key of its own, so every request says which
slot sent it. No account, no login but fake tokens, no spend, and nothing leaves the machine:
each slot's ``managed:kimi-code`` provider names the stub, no Kimi host, so rlx's usage read
sends nothing (``kimi_accounts.usage``). The homes, the user's home and the workspace are the
kit's ``mkdtemp`` under ``/var/tmp`` (``tests/test_kimi_native.kimi_kit``), removed after.

The round trip: an agent on slot A runs a turn with a tool; its next turn meets the monthly
quota (a 429 Kimi Code 2.9.0 reads as ``APIProviderQuotaExhaustedError``, as Kimi's API
answers it); its Stop marks it limited and the hook's own worker hands it over to slot B,
which the owner enabled (decision 100). The session is copied into B's home and resumed with
``-S <id>``: the hand-over's line runs a turn there whose request carries A's conversation, on
B's key. That turn's Stop retires A's copy (``.rlx-handed-over/<id>/``), out of Kimi's sight.
"""

from __future__ import annotations

import io
import json
import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from aisquare.core import claude_accounts as slots
from aisquare.core.agent_adapters import kimi_carry
from aisquare.models import ClaudeAccount, FleetAgent
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import fleet
from tests.test_claude_native import DIRECTIVE, Stub, _Messages, _turn
from tests.test_kimi_cli_accounts import QUOTA
from tests.test_kimi_native import AGENT, TOOL_WORD, Kit, kimi_kit

pytestmark = [
    pytest.mark.skipif(
        os.environ.get("AISQUARE_TEST_KIMI") != "1", reason="opt-in native Kimi Code test"
    ),
    # The real `kimi` on PATH: every other test runs without it (decision 107).
    pytest.mark.usefixtures("real_kimi"),
]

WORD = "PELICAN-7"
"""Said on slot A, before the limit: what the resumed turn on slot B must still carry."""
QUOTA_BODY = {"type": "error", "error": {"type": "exceeded_current_quota_error", "message": QUOTA}}
"""Kimi's monthly-quota answer, as 2.9.0's Anthropic provider classifies it (``type``)."""


def _key(slot: int) -> str:
    """A fake key per slot, in the shape of Kimi's: never a real one."""
    return f"sk-kimi-test-carry-slot-{slot}-not-a-real-key"


class _Quota(_Messages):
    """The stub's answers, and the quota: ``[[quota <slot>]]`` spends that slot (its path,
    ``/s<slot>``), whose every turn from then on is the 429; another slot's are answered as
    the stub answers them. Named, not the slot it is said on: a prompt after a failed turn
    rides in one user message with the failed one's, so the resumed slot's first request
    carries the directive too."""

    server: QuotaStub

    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers.get("content-length") or 0))
        body = json.loads(raw or b"{}")
        path = self.path.split("?", 1)[0]
        prefix = path.removesuffix("/v1/messages")
        if path.endswith("/v1/messages") and body.get("tools"):
            turn = _turn(body, path)
            sent = self.headers.get("x-api-key") or ""
            with self.server.lock:
                self.server.keyed.append(
                    (prefix, next((n for n, key in self.server.keys.items() if key == sent), None))
                )
                found = DIRECTIVE.findall(turn.said)
                if found and found[-1][0] == "quota":
                    self.server.spent.add(f"/s{found[-1][1].strip()}")
                if prefix in self.server.spent:
                    self.server.turns.append(turn)
                    self._send(429, json.dumps(QUOTA_BODY).encode())
                    return
        self.rfile = io.BytesIO(raw)
        super().do_POST()


class QuotaStub(Stub):
    def __init__(self) -> None:
        super().__init__()
        self.RequestHandlerClass = _Quota
        self.spent: set[str] = set()
        self.keys: dict[int, str] = {}
        """The slots' fake keys, by slot."""
        self.keyed: list[tuple[str, int | None]] = []
        """Each main-loop request: its path's prefix, and whose key it carried."""


@pytest.fixture
def stub() -> Iterator[QuotaStub]:
    running = QuotaStub()
    with running:
        yield running


def _slot(stub: QuotaStub) -> ClaudeAccount:
    """A Kimi slot rlx made, signed in with fake tokens, its model the stub under ``/s<slot>``
    on its own fake key, and enabled by the owner (decision 100)."""
    account = slots.create_account(AGENT)
    home = account.config_dir
    stub.keys[account.slot] = _key(account.slot)
    (home / "config.toml").write_text(
        'default_model = "fixture"\n\n'
        '[providers."managed:kimi-code"]\n'
        'type = "kimi"\n'
        f'base_url = "{stub.url}/coding/v1"\n'
        'api_key = ""\n'
        'oauth = { storage = "file", key = "oauth/kimi-code" }\n\n'
        "[providers.loop]\n"
        'type = "anthropic"\n'
        f'base_url = "{stub.url}/s{account.slot}"\n'
        f'api_key = "{_key(account.slot)}"\n\n'
        "[models.fixture]\n"
        'provider = "loop"\n'
        'model = "native-fixture"\n'
        "max_context_size = 131072\n",
        encoding="utf-8",
    )
    login = {
        "access_token": f"kimi-test-access-carry-{account.slot}",
        "refresh_token": f"kimi-test-refresh-carry-{account.slot}",
        "expires_at": (datetime.now(UTC) + timedelta(days=1)).timestamp(),
        "scope": "kimi-code",
        "token_type": "Bearer",
        "expires_in": 86400,
    }
    (home / "credentials").mkdir(mode=0o700, exist_ok=True)
    (home / "credentials" / "kimi-code.json").write_text(json.dumps(login), encoding="utf-8")
    accounts_service.set_disabled(accounts_service.ref_for(account), False)
    return account


def _turns_on(kit: Kit, slot: int) -> list[Any]:
    return [turn for turn in kit.turns() if turn.path.startswith(f"/s{slot}/")]


def test_a_kimi_agent_at_its_monthly_limit_resumes_its_session_in_the_other_kimi_slot(
    stub: QuotaStub, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with kimi_kit(stub, monkeypatch) as kit:
        # Each slot's model is its own config's, never the kit's one model of its variables.
        for name in [name for name in os.environ if name.startswith("KIMI_MODEL_")]:
            monkeypatch.delenv(name)
        first, second = _slot(stub), _slot(stub)
        row = fleet.spawn(kit.project, "coder", agent=AGENT, account=str(first.slot)).agent
        pane = row.pane_id
        assert row.account_slot == first.slot

        # A turn on slot A with a tool, so the conversation is more than a prompt.
        fleet.tell(kit.project, row.label, f"remember {WORD} [[bash echo {TOOL_WORD}]]")
        kit.until(
            lambda: any(TOOL_WORD in "".join(t.tool_results) for t in _turns_on(kit, first.slot)),
            120,
            "the Bash call's result on slot A",
            pane,
        )
        sid = kit.until(lambda: kit.row(row.label).session_id, 120, "its session id", pane)
        kit.until(lambda: kit.state(sid) == "waiting", 120, "idle on slot A", pane)
        kit.no_dialog(pane)
        session = kit.session(sid)
        assert session is not None and session.native_session_id is not None
        native = session.native_session_id
        [source] = kimi_carry.session_dirs(first.config_dir, native)
        before_quota = len(kit.turns())

        # Its next turn meets slot A's monthly quota: the hook's worker hands it over.
        fleet.tell(kit.project, row.label, f"[[quota {first.slot}]]")

        def handed_over() -> FleetAgent | None:
            now = kit.row(row.label)
            return now if now.account_slot == second.slot and now.pane_id != pane else None

        moved = kit.until(handed_over, 240, "the hand-over to slot B", pane)
        assert len(kit.turns()) > before_quota, "the quota turn reached the stub"

        # Resumed, not fresh: the same board session, its folder copied into B's home, and
        # the hand-over's line answered on B's key with A's conversation in the request.
        assert moved.session_id == sid
        [copy] = kimi_carry.session_dirs(second.config_dir, native)
        resumed = kit.until(
            lambda: next((t for t in _turns_on(kit, second.slot) if WORD in t.everything), None),
            180,
            "a turn on slot B carrying slot A's conversation",
            moved.pane_id,
        )
        assert TOOL_WORD in resumed.everything, "the tool's result moved with it"
        assert {whose for prefix, whose in stub.keyed if prefix == f"/s{second.slot}"} == {
            second.slot
        }, stub.keyed
        kit.no_dialog(moved.pane_id)

        # B's turn ended on the copy: A's folder is moved out of Kimi's sight, whole.
        kept = first.config_dir / kimi_carry.HANDED_OVER / native
        kit.until(lambda: kept.is_dir(), 120, "slot A's copy retired", moved.pane_id)
        assert not source.exists() and kimi_carry.session_dirs(first.config_dir, native) == []
        assert (
            (copy / kimi_carry.MAIN_JOURNAL)
            .read_bytes()
            .startswith((kept / kimi_carry.MAIN_JOURNAL).read_bytes())
        )
        note = json.loads((kept / kimi_carry.HANDED_OVER_NOTE).read_text(encoding="utf-8"))
        assert note["to"] == str(second.config_dir)
        # Nothing of A's login reached B's home.
        everything = b"".join(p.read_bytes() for p in second.config_dir.rglob("*") if p.is_file())
        assert _key(first.slot).encode() not in everything
        assert f"kimi-test-access-carry-{first.slot}".encode() not in everything

        fleet.stop(kit.project, moved.label)
        kit.until(
            lambda: (s := kit.session(sid)) is not None and s.ended_at is not None,
            60,
            "its SessionEnd on slot B",
            moved.pane_id,
        )
