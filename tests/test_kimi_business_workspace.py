"""A Kimi Code CLI login on a Kimi Business seat: its workspace and plan (#5).

Kimi refuses Kimi Business console keys for every client (board seq 16733), so a Business seat
reaches Kimi Code through Kimi Code CLI's own sign-in, ``kimi login``. That sign-in is scoped to
one workspace: the account's personal one, or a Business one it is a member of. A login on the
wrong one reads plan Free from ``/me``, ``{}`` from ``/usages`` and gets a 403 "does not have
access to Kimi Code" on its prompts (board seq 16523): it looks like a Business seat without
Kimi Code. So rlx says which workspace and plan every Kimi Code CLI login is on, reads a login
with no Kimi Code as that (never as an agent that failed), with the fix, keeps it out of every
automatic choice, and opens Kimi Code CLI for its own ``/workspace`` switch.

Off recorded answers alone (``tests/fixtures/kimi_business/answers.json``: made-up names, fake
tokens), for a login with a personal and a Business workspace and one with a personal one alone:
no real ``kimi``, no network, no live account.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli import accounts as accounts_cli
from aisquare.cli.app import app
from aisquare.core import claude_accounts as core
from aisquare.core import kimi_accounts as kimi
from aisquare.core.store import store_session
from aisquare.models import ClaudeAccount, ProjectInfo, UsageCause
from aisquare.services import claude_accounts as service
from aisquare.services import diagnostics, needs
from aisquare.services import hooks as hooks_service
from tests import fakebin
from tests.test_kimi_accounts_usage import _usages
from tests.test_kimi_cli_accounts import (  # noqa: F401 - board is a fixture, by name
    _running,
    _sign_in,
    _wire,
    board,
)

ANSWERS: dict[str, Any] = json.loads(
    (Path(__file__).parent / "fixtures" / "kimi_business" / "answers.json").read_text("utf-8")
)
API = "https://api.kimi.ai/coding/v1"
REFUSED_WORDS: str = ANSWERS["prompt_refused"]["body"]["error"]["message"]
#: The token a login in a test signs in with, by its name (``_sign_in``'s fake tokens).
ACCESS = "kimi-test-access-{}"


class KimiApi:
    """Kimi's API base by bearer and path: each login's recorded answers (``/me``,
    ``/workspaces``, ``/usages``), a 404 for anything else; every request kept whole, its URL
    and its headers, so a test can say what rlx sent and where."""

    def __init__(self, logins: Mapping[str, Mapping[str, Any]]) -> None:
        self.logins = {ACCESS.format(name): dict(paths) for name, paths in logins.items()}
        self.calls: list[tuple[str, dict[str, str]]] = []

    def __call__(self, url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
        self.calls.append((url, dict(headers)))
        token = headers.get("Authorization", "").removeprefix("Bearer ")
        path = "/" + url.rsplit("/", 1)[-1]
        found = self.logins.get(token, {}).get(path)
        if found is None:
            return 404, b'{"error":{"type":"not_found_error"}}'
        return 200, json.dumps(found).encode()

    def paths(self) -> list[str]:
        return [url.removeprefix(API) for url, _headers in self.calls]


def _login(me: str, workspaces: str, *, usages: dict[str, Any] | None = None) -> dict[str, Any]:
    """One login's answers, from the recorded ones: its plan's ``/me``, its ``/workspaces``, and
    an empty ``/usages`` unless told (what the Business owner's sign-in read, seq 16523)."""
    return {
        "/me": ANSWERS["me"][me],
        "/workspaces": ANSWERS["workspaces"][workspaces],
        "/usages": ANSWERS["usages_empty"] if usages is None else usages,
    }


def _slot(name: str) -> ClaudeAccount:
    account = core.create_account("kimi")
    _sign_in(account.config_dir, name, expires_at=datetime.now(UTC) + timedelta(days=3))
    return account


def _read(account: ClaudeAccount, api: KimiApi) -> None:
    """A usage read, as every listing makes one: ``/usages``, then ``/me`` and ``/workspaces``
    when the profile is due."""
    service.usage(account, fetch=api)


def _enabled(account: ClaudeAccount) -> ClaudeAccount:
    """The owner's opt-in (decision 100): a Kimi Code CLI slot is held out of automatic choice
    until it is given."""
    service.set_disabled(str(account.slot), False)
    return next(a for a in service.list_accounts() if (a.agent, a.slot) == ("kimi", account.slot))


# --- the workspace and the plan: what /workspaces and /me say --------------------------------


def test_workspaces_are_read_by_kimi_codes_own_rules_and_keep_no_id() -> None:
    """``/workspaces`` read as Kimi Code's ``parseManagedWorkspacesPayload`` reads it: a business
    entry by its ``type`` or its ``business`` object, a blank name ``Not set``, a disabled one
    marked; an answer it would refuse (two current, two personal, a business with no id) is
    nothing. What is kept is each one's kind, name and state: never an id or a role."""
    both = kimi.workspaces_from(json.dumps(ANSWERS["workspaces"]["personal_and_business"]).encode())
    assert both == (
        kimi.Workspace("personal", "Personal", current=True),
        kimi.Workspace("business", "Acme Studio", current=False),
    )
    alone = kimi.workspaces_from(json.dumps(ANSWERS["workspaces"]["personal_only"]).encode())
    assert alone == (kimi.Workspace("personal", "Personal", current=True),)

    def listed(*entries: dict[str, Any]) -> tuple[kimi.Workspace, ...] | None:
        return kimi.workspaces_from(json.dumps({"workspaces": list(entries)}).encode())

    blank = {"business": {"id": "b1", "name": "  ", "status": "STATUS_ACTIVE"}, "current": True}
    shut = {
        "type": "business",
        "business": {"id": "b2", "name": "Old", "status": "STATUS_DISABLED"},
    }
    assert listed(blank, shut) == (
        kimi.Workspace("business", kimi.UNNAMED_WORKSPACE, current=True),
        kimi.Workspace("business", "Old", current=False, disabled=True),
    )
    personal = {"type": "personal", "current": True}
    assert listed(personal, {**personal, "current": False}) is None  # two personal
    assert listed(blank, {**shut, "current": True}) is None  # two current
    assert listed({"type": "business", "business": {"name": "No id"}}) is None
    assert kimi.workspaces_from(b'{"workspaces": "none"}') is None
    assert kimi.workspaces_from(b"<html>") is None


def test_a_login_on_its_personal_workspace_says_so_and_names_the_switch(
    fake_home: Path,
) -> None:
    """A Business member's login that landed on its personal workspace (``/me`` Free,
    ``/usages`` ``{}``): ``accounts list`` says ``Free · Personal``, and that the login has no
    Kimi Code there, with the switch to the Business workspace it lists as the fix; its usage
    reads that (``plan_refused``), never a provider that keeps its figures, and the profile
    keeps no id, role or token."""
    account = _slot("dev")
    api = KimiApi({"dev": _login("free", "personal_and_business")})

    reading = service.usage(account, fetch=api)

    assert api.paths() == ["/usages", "/me", "/workspaces"]
    assert (reading.available, reading.cause) == (False, UsageCause.plan_refused)
    ref = str(account.slot)
    assert reading.reason == "no Kimi Code: it is on your personal workspace, whose plan is Free"
    assert reading.fix == (
        f"switch the login to your Business workspace Acme Studio: `rlx accounts workspace {ref}` "
        "opens Kimi Code on it; type /workspace, pick Acme Studio, then leave it with /exit"
    )
    kept = (account.config_dir / kimi.PROFILE_FILE).read_text("utf-8")
    for secret in ("kimi-test-biz-0005", "kimi-test-user-0005", "ROLE_", "kimi-test-access"):
        assert secret not in kept

    listed = CliRunner().invoke(app, ["accounts", "list"], env={"COLUMNS": "250"})
    assert listed.exit_code == 0, listed.output
    said = " ".join(listed.output.split())
    assert "Free · Personal" in said
    assert (
        f"account {ref}: no Kimi Code — it is on your personal workspace, whose plan is Free. "
        f"fix: switch the login to your Business workspace Acme Studio: `rlx accounts workspace "
        f"{ref}`"
    ) in said


def test_a_personal_only_login_on_free_is_told_the_plan_and_has_nothing_to_switch_to(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A login whose account is in no Business workspace: no switch can help, so the fix is
    the plan; ``accounts workspace`` says there is nothing to switch to, and opens nothing."""
    account = _slot("dev")
    api = KimiApi({"dev": _login("free", "personal_only")})
    monkeypatch.setattr(service, "http_get", api)

    reading = service.usage(account, fetch=api)

    assert reading.cause is UsageCause.plan_refused
    assert reading.fix == "move the Kimi account to a plan that includes Kimi Code"
    result = CliRunner().invoke(app, ["accounts", "workspace", str(account.slot)])
    assert result.exit_code == 0, result.output
    said = " ".join(result.stderr.split())
    assert f"account {account.slot} (dev@example.test) is on Personal · plan Free" in said
    assert "● Personal · personal workspace" in said
    assert "No Kimi Business workspace is listed for this login" in said
    assert "Kimi Code opens now" not in said


def test_a_login_on_its_business_workspace_shows_it_and_its_tier_decides_nothing(
    fake_home: Path,
) -> None:
    """On the Business workspace, the plan and the workspace are shown, ``Ultra · Acme Studio``,
    and its usage reads as Kimi answers it. A Business workspace whose ``/me`` says Free is not
    read as one without Kimi Code: that tier is not proven to name the seat (board seq 16546);
    only Kimi's refusal of a session says so."""
    paid, free = _slot("paid"), _slot("free")
    api = KimiApi(
        {
            "paid": _login("ultra", "on_business", usages=_usages(0.2)),
            "free": _login("free", "on_business"),
        }
    )
    assert service.usage(paid, fetch=api).available
    service.usage(free, fetch=api)

    rows = {status.account.slot: status for status in service.describe_all([paid, free])}
    assert (rows[paid.slot].subscription, rows[paid.slot].workspace) == ("Ultra", "Acme Studio")
    assert (rows[free.slot].subscription, rows[free.slot].workspace) == ("Free", "Acme Studio")
    assert rows[paid.slot].refused is None and rows[free.slot].refused is None
    assert service.usage(free, fetch=api).cause is UsageCause.not_reported
    listed = CliRunner().invoke(app, ["--json", "accounts", "list"])
    by_slot = {
        row["account"]["slot"]: row
        for row in json.loads(listed.output)["accounts"]
        if row["account"]["agent"] == "kimi"
    }
    assert by_slot[paid.slot]["workspace"] == "Acme Studio" and "refused" not in by_slot[paid.slot]


def test_a_login_with_no_kimi_code_is_out_of_automatic_choice_and_the_doctor_warns(
    fake_home: Path,
) -> None:
    """Both logins opted in: the one on its personal Free workspace is never an automatic pick,
    the one on its Business workspace is; ``doctor`` warns about the first, with the fix, and
    lists the other's plan and workspace."""
    wrong, right = _slot("wrong"), _slot("right")
    api = KimiApi(
        {
            "wrong": _login("free", "personal_and_business"),
            "right": _login("ultra", "on_business", usages=_usages(0.2)),
        }
    )
    for account in (wrong, right):
        _read(account, api)
    wrong, right = _enabled(wrong), _enabled(right)

    assert service.auto_pickable([wrong, right]) == [right]

    checks = diagnostics._agent_accounts_checks("kimi")
    [warning] = [c for c in checks if c.name == f"kimi-account-{wrong.slot}-plan"]
    assert warning.status.value == "warn"
    assert warning.detail == (
        f"account {wrong.slot} (dev@example.test) (Free · Personal): no Kimi Code — it is on "
        "your personal workspace, whose plan is Free; no automatic choice takes it"
    )
    assert warning.fix is not None and warning.fix.startswith(
        f"switch the login to your Business workspace Acme Studio: `rlx accounts workspace "
        f"{wrong.slot}`"
    )
    [listing] = [c for c in checks if c.name == "kimi-accounts"]
    assert f"{right.slot} dev@example.test (Ultra · Acme Studio)" in listing.detail


# --- a session Kimi refused: never an agent that failed to start ----------------------------


def test_a_session_kimi_refused_kimi_code_marks_its_login_until_kimi_serves_it(
    board: ProjectInfo,  # noqa: F811 - pytest resolves fixtures by NAME
    tmp_path: Path,
) -> None:
    """A native Kimi agent's turn fails on Kimi's 403 "does not have access to Kimi Code"
    (Kimi Code's StopFailure, its words as Kimi said them): the lane says the login has no Kimi
    Code, never that a turn failed and a retry mends it; the slot reads as that, on the Business
    workspace it is on, with the plan's fix (no other Business workspace is listed), and is out
    of automatic choice. A usage read whose windows Kimi answers clears it."""
    account = _slot("seat")
    api = KimiApi({"seat": _login("ultra", "on_business")})
    _read(account, api)
    account = _enabled(account)
    assert service.auto_pickable([account]) == [account]
    wire = _wire(tmp_path / "wire.jsonl", {"type": "turn.prompt"})
    _running(board, account, "sess-seat", wire)

    hooks_service.turn_failed(
        session_id="sess-seat",
        error="APIStatusError",
        message=REFUSED_WORDS,
        transcript_path=str(wire),
        cwd=board.root,
        agent="kimi",
    )

    with store_session() as store:
        session = store.get_session("sess-seat")
    assert session is not None and session.state == "waiting"  # parked, not crashed or limited
    assert needs.failed_turn_said("coder-1", f"APIStatusError: {REFUSED_WORDS}") == (
        "coder-1 has no Kimi Code: open it to see why"
    )
    [status] = service.describe_all([account])
    assert status.refused is not None
    assert status.refused.why == (
        'Kimi said its plan "does not have access to Kimi Code" on the Business workspace '
        "Acme Studio"
    )
    assert status.refused.fix == (
        "ask the admin of the Business workspace Acme Studio for a seat that includes Kimi Code"
    )
    assert service.auto_pickable([account]) == []
    assert service.usage(account, fetch=api).cause is UsageCause.plan_refused
    # Read again (`accounts workspace --list`, or a day on), the same login keeps its refusal.
    service.refresh_profile(account, fetch=api, force=True)
    assert api.paths()[-2:] == ["/me", "/workspaces"]
    assert service.describe_all([account])[0].refused is not None

    api.logins[ACCESS.format("seat")]["/usages"] = _usages(0.1)  # the seat now has Kimi Code
    assert service.usage(account, fetch=api).available
    assert service.describe_all([account])[0].refused is None
    assert service.auto_pickable([account]) == [account]


def test_another_failed_turn_marks_nothing_and_reads_as_before(
    board: ProjectInfo,  # noqa: F811 - pytest resolves fixtures by NAME
    tmp_path: Path,
) -> None:
    account = _slot("seat")
    _read(account, KimiApi({"seat": _login("ultra", "on_business")}))
    wire = _wire(tmp_path / "wire.jsonl", {"type": "turn.prompt"})
    _running(board, account, "sess-seat", wire)

    hooks_service.turn_failed(
        session_id="sess-seat",
        error="APIStatusError",
        message="unable to verify your membership benefits at this time",
        transcript_path=str(wire),
        cwd=board.root,
        agent="kimi",
    )

    assert service.describe_all([account])[0].refused is None
    assert needs.failed_turn_said("coder-1", "APIStatusError: overloaded") == (
        "coder-1's turn failed: open it to retry"
    )


# --- the switch: Kimi Code CLI's own /workspace ----------------------------------------------


@pytest.fixture
def switching_kimi(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A ``kimi`` on PATH standing in for a person's session: started bare in
    ``$KIMI_CODE_HOME``, it does what Kimi Code's ``/workspace`` does there, a new login for the
    chosen workspace written over the credential file (fake tokens), and keeps its argv and
    home in ``kimi-ran.json``."""
    helper = tmp_path / "switching-kimi.py"
    helper.write_text(
        "import json, os, sys\n"
        "home = os.environ.get('KIMI_CODE_HOME') or os.path.expanduser('~/.kimi-code')\n"
        f"with open({str(tmp_path / 'kimi-ran.json')!r}, 'w') as f:\n"
        "    json.dump({'argv': sys.argv[1:], 'home': home}, f)\n"
        "login = {'access_token': 'kimi-test-access-business',\n"
        "         'refresh_token': 'kimi-test-refresh-business',\n"
        "         'expires_at': 4102444800.0, 'expires_in': 900}\n"
        "with open(os.path.join(home, 'credentials', 'kimi-code.json'), 'w') as f:\n"
        "    json.dump(login, f)\n",
        encoding="utf-8",
    )
    script = fakebin.executable_fake(
        tmp_path / "kimi-bin",
        "kimi",
        posix=f'"{sys.executable}" "{helper}" "$@"',
        windows=f'"{sys.executable}" "{helper}" %*',
    )
    fakebin.prepend_to_path(script.parent, monkeypatch)
    return tmp_path / "kimi-ran.json"


def _workspace_api() -> KimiApi:
    return KimiApi(
        {
            "dev": _login("free", "personal_and_business"),
            "business": _login("ultra", "on_business", usages=_usages(0.2)),
        }
    )


def test_accounts_workspace_opens_kimi_code_and_reads_where_the_login_landed(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, switching_kimi: Path
) -> None:
    """``accounts workspace N``: says where the login is and the exact step, opens Kimi Code in
    the slot's home with nothing after it (its ``/workspace`` is the switch: rlx never trades a
    token itself), then reads the workspace again and says it. Every request rlx made went to
    Kimi's API base, for ``/me`` and ``/workspaces`` alone, with rlx's own User-Agent and none of
    Kimi Code CLI's identity headers."""
    account = _slot("dev")
    api = _workspace_api()
    monkeypatch.setattr(service, "http_get", api)
    monkeypatch.setattr(accounts_cli, "not_interactive_reason", lambda: None)

    result = CliRunner().invoke(app, ["accounts", "workspace", str(account.slot)])

    assert result.exit_code == 0, result.output
    said = " ".join(result.stderr.split())
    assert f"account {account.slot} (dev@example.test) is on Personal · plan Free" in said
    assert (
        f"Kimi Code opens now on account {account.slot}: type /workspace, pick Acme Studio, "
        "then leave it with /exit"
    ) in said
    assert f"account {account.slot} (dev@example.test) is on Acme Studio · plan Ultra" in said
    ran = json.loads(switching_kimi.read_text("utf-8"))
    assert ran == {"argv": [], "home": str(account.config_dir)}
    assert service.describe_all([account])[0].workspace == "Acme Studio"
    assert set(api.paths()) == {"/me", "/workspaces"}
    for _url, headers in api.calls:
        assert headers["User-Agent"].startswith("aisquare-cli/")
        assert not [name for name in headers if name.lower().startswith("x-msh")]


def test_accounts_workspace_lists_without_opening_and_refuses_what_has_no_workspace(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, switching_kimi: Path
) -> None:
    account = _slot("dev")
    monkeypatch.setattr(service, "http_get", _workspace_api())
    runner = CliRunner()

    listed = runner.invoke(app, ["accounts", "workspace", str(account.slot), "--list"])
    assert listed.exit_code == 0, listed.output
    assert "○ Acme Studio · Business workspace" in listed.stderr
    assert not switching_kimi.exists()  # nothing was opened

    as_json = runner.invoke(app, ["--json", "accounts", "workspace", str(account.slot)])
    assert as_json.exit_code == 0, as_json.output
    body = json.loads(as_json.output)
    assert body["plan"] == "Free" and body["workspaces"] == [
        {"kind": "personal", "name": "Personal", "current": True, "disabled": False},
        {"kind": "business", "name": "Acme Studio", "current": False, "disabled": False},
    ]
    assert body["no_kimi_code"]["why"] == "it is on your personal workspace, whose plan is Free"
    assert "kimi-test-biz-0005" not in as_json.output

    claude = core.create_account()
    refused = runner.invoke(app, ["accounts", "workspace", str(claude.slot)])
    assert refused.exit_code != 0
    assert "only a Kimi Code CLI login is on a workspace" in " ".join(refused.output.split())


def test_accounts_workspace_needs_a_terminal_and_names_the_step_without_one(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, switching_kimi: Path
) -> None:
    account = _slot("dev")
    monkeypatch.setattr(service, "http_get", _workspace_api())
    monkeypatch.setattr(accounts_cli, "not_interactive_reason", lambda: "stdin is not a terminal")

    result = CliRunner().invoke(app, ["accounts", "workspace", str(account.slot)])

    assert result.exit_code != 0
    said = " ".join(result.output.split())
    assert f"rlx accounts run {account.slot}, then type /workspace" in said
    assert not switching_kimi.exists()


def test_the_plain_kimi_home_is_put_on_a_workspace_too(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, switching_kimi: Path
) -> None:
    """The person's own ``~/.kimi-code`` (Kimi Code CLI's home with no variable set), once rlx
    lists it: the same reading and the same switch, in that home."""
    _slot("other")  # an added slot: the plain home counts beside it
    home = fake_home / kimi.HOME_DIR
    _sign_in(home, "dev", expires_at=datetime.now(UTC) + timedelta(days=3))
    plain = next(a for a in core.list_accounts() if a.agent == "kimi" and not a.managed)
    monkeypatch.setenv("HOME", str(fake_home))  # the home Kimi Code reads with no variable set
    monkeypatch.setattr(service, "http_get", _workspace_api())
    monkeypatch.setattr(accounts_cli, "not_interactive_reason", lambda: None)

    result = CliRunner().invoke(app, ["accounts", "workspace", str(plain.slot)])

    assert result.exit_code == 0, result.output
    assert json.loads(switching_kimi.read_text("utf-8"))["home"] == str(home)
    assert "is on Acme Studio · plan Ultra" in " ".join(result.stderr.split())
