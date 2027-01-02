"""When Kimi won't serve a Kimi Code account, rlx says what Kimi said and the fix that fits it.

Measured 2026-12-13 on the owner's Kimi Business workspace (global region): two fresh Console keys
got Kimi's 401 "The API Key appears to be invalid or may have expired" from every endpoint, and
rlx answered with "a Kimi Open Platform key does not work here", which they were not. The same
account, signed in through Kimi's own client, got ``/models`` 200, ``/usages`` ``{}``, ``/me``
naming its plan ``Free`` and a 403 ``permission_error`` "Your current subscription does not have
access to Kimi Code" on every prompt. So these cases, each said as itself:

- **a key Kimi refuses** (401): Kimi's words, and the fix those words call for. "Invalid or may
  have expired" is a new Console key, then Kimi's support if a brand-new key is refused too
  (Business keys got it from every client, Claude Code's own included: board seq 16733); never
  an Open Platform hint, which is "Invalid Authentication"'s, the case Kimi's error reference
  gives it for, nor the plan, which is the 403's;
- **a plan without Kimi Code** (Kimi's 403 that says the subscription "does not have access to
  Kimi Code", typed either way): its own reading, never "refused the key", at the add, in
  ``accounts usage`` and in ``doctor --live``, with the plan's fix;
- **Kimi's other permission 403s** (membership it could not verify just then, a model or a
  context length not on the plan): the key taken and nothing answered (``turned_away``), in
  Kimi's words, never a refused key nor "no Kimi Code", recording nothing against the slot.

The add never asks ``/me`` and never refuses on the tier it names (A4, withdrawn by the manager
on 2026-12-13): the owner's premium seats were assigned while ``/me`` said ``Free``, so that tier
is not proven to reflect a Kimi Business seat, and refusing on it could lock real members out.

Whatever of Kimi's text rlx relays is capped, stripped of control characters and never holds the
key. Every key here is a fake; every request goes to a scripted Kimi.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.cli.ui.views import accounts as accounts_view
from aisquare.core import claude_accounts as core
from aisquare.core.agent_adapters import claude_kimi
from aisquare.core.agent_adapters import claude_provider as provider
from aisquare.models import UsageCause
from aisquare.services import claude_accounts as service
from aisquare.services import diagnostics, kimi_slots
from tests.test_kimi_accounts_usage import (
    EDGE_403,
    KIMI_AUTH_403,
    KIMI_PLAN_403,
    KIMI_PLAN_403_OPENAI,
    PLAN_WORDS,
    _kimi_slot,
    _usages,
)
from tests.test_kimi_slots import _installed

KEY = "sk-kimi-test-2222-fake-key-QwErTy34"

#: Kimi's three 401s, as its error reference words them (2026-12-13); the first is what both
#: of the owner's Console keys got from every endpoint, in both regions.
EXPIRED = (
    "The API Key appears to be invalid or may have expired. Please verify your credentials and "
    "try again."
)
INVALID_AUTH = "Invalid Authentication"
INACTIVE = (
    "The account associated with these credentials was not found or is no longer active. "
    "Please re-login to refresh your credentials."
)

#: ``/me`` as it answered the Business seat probed (2026-12-13), its personal fields made up;
#: and a paid key's. Neither is asked at the add, nor decides anything there.
ME_FREE = {
    "id": "u-0000-made-up",
    "email": "person@example.com",
    "user_level": 10,
    "user_level_name": "Free",
    "workspace_name": "Made-up Workspace",
}
ME_ULTRA = {"id": "u-1111-made-up", "user_level": 30, "user_level_name": "Ultra"}
MODELS = {"data": [{"id": "k3.1-pro"}, {"id": "k3"}]}

#: Kimi's other permission 403s, as its error reference words them (2026-12-13): membership it
#: could not verify just then (its fix: wait and retry), and a model or context length the plan
#: lacks (the plan has Kimi Code).
UNVERIFIED = (
    "We're unable to verify your membership benefits at this time. Please ensure your membership "
    "is active."
)
NO_MODEL = "Your current subscription does not have access to k3.1-pro."
NO_CONTEXT = "Your current plan supports only k3.1-pro up to 256K context."

Answer = tuple[int, bytes] | BaseException


def _error(
    status: int, message: str, kind: str = "invalid_authentication_error"
) -> tuple[int, bytes]:
    return status, json.dumps({"error": {"message": message, "type": kind}}).encode()


def _ok(payload: Any) -> tuple[int, bytes]:
    return 200, json.dumps(payload).encode()


class Kimi:
    """A scripted Kimi: an answer per path (``models``, ``me``, ``usages``), the same in every
    region unless ``hosts`` names one for a host, and every request kept as (host, path, key)."""

    def __init__(
        self,
        answers: Mapping[str, Answer],
        hosts: Mapping[tuple[str, str], Answer] | None = None,
    ) -> None:
        self.answers = dict(answers)
        self.hosts = dict(hosts or {})
        self.asked: list[tuple[str, str, str]] = []

    def __call__(
        self, url: str, headers: Mapping[str, str], timeout: float
    ) -> tuple[int, bytes, Mapping[str, str]]:
        host = url.split("//", 1)[1].split("/", 1)[0]
        path = url.rsplit("/", 1)[-1]
        self.asked.append((host, path, headers["Authorization"].removeprefix("Bearer ")))
        answer = self.hosts.get((host, path), self.answers.get(path, (404, b"{}")))
        if isinstance(answer, BaseException):
            raise answer
        return answer[0], answer[1], {}

    def paths(self) -> list[str]:
        return [f"{host}/{path}" for host, path, _ in self.asked]


@pytest.fixture
def installed(fake_home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _installed(monkeypatch)
    return fake_home


def _serve(monkeypatch: pytest.MonkeyPatch, kimi: Kimi) -> Kimi:
    monkeypatch.setattr(service, "http_get", kimi)
    return kimi


def _nothing_added(home: Path, *keys: str) -> None:
    """No slot, and no file anywhere under the home holding any of ``keys``."""
    assert core.managed_accounts() == []
    root = core.accounts_root()
    assert not root.exists() or list(root.iterdir()) == []
    _no_file_holds(home, *keys)


def _no_file_holds(home: Path, *keys: str) -> None:
    for path in home.rglob("*"):
        if path.is_file() and not path.is_symlink():
            data = path.read_bytes()
            for key in keys:
                assert key.encode() not in data, path


def _key_said_nowhere(text: str, key: str = KEY) -> None:
    """Not the key, nor any piece of it long enough to be one (its tail, its middle)."""
    assert text
    for piece in (key, key[-8:], key[8:24], key[:20]):
        assert piece not in text, (piece, text)


# --------------------------------------------------------------- A1: invalid or expired key


def test_a_key_kimi_says_is_invalid_or_expired_quotes_kimi_and_never_blames_the_open_platform(
    installed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kimi = _serve(monkeypatch, Kimi({"models": _error(401, EXPIRED)}))

    with pytest.raises(kimi_slots.KeyRejected) as caught:
        kimi_slots.add(KEY)

    said = str(caught.value)
    assert said.startswith("Kimi refused the key (api.kimi.ai and api.kimi.com)"), said
    assert f'Kimi said "{EXPIRED}"' in said, "Kimi's words, once: both regions said the same"
    assert said.count(EXPIRED) == 1, said
    assert "make a new key in the Kimi Code Console" in said, said
    assert said.endswith(kimi_slots.KIMI_SIDE), said
    # It WAS a Console key: nothing says or implies it is an Open Platform one. Nor the plan
    # (round 2 of #958, board seq 16758): Business keys got this 401 from every client, so a
    # Business member sent to their admin for a seat would ask for one they have.
    for wrong in (
        "Open Platform",
        "platform.moonshot",
        "platform.kimi",
        "moonshot",
        "plan",
        "seat",
    ):
        assert wrong not in said, (wrong, said)
    _key_said_nowhere(said)
    _nothing_added(installed, KEY)
    # Each region asked once for the key's check, and the plan never asked of a refused key.
    assert kimi.paths() == ["api.kimi.ai/models", "api.kimi.com/models"]


def test_the_command_says_kimis_words_and_exits_having_changed_nothing(
    installed: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    account = _kimi_slot("there")
    before = (account.config_dir / provider.KEY_FILE).read_text()
    _serve(monkeypatch, Kimi({"models": _error(401, EXPIRED)}))
    key_file = tmp_path / "kimi.key"
    key_file.write_text(KEY + "\n")

    rekey = ["accounts", "add", "--kimi", "--slot", str(account.slot), "--key-file", str(key_file)]
    result = CliRunner().invoke(app, rekey)

    assert result.exit_code != 0
    text = " ".join(result.output.split())
    assert f'Kimi said "{EXPIRED}"' in text and "Nothing was changed." in text, text
    assert "Open Platform" not in text, text
    _key_said_nowhere(result.output)
    assert (account.config_dir / provider.KEY_FILE).read_text() == before


# --------------------------------------------------------------- A2: an Open Platform key


def test_invalid_authentication_keeps_the_open_platform_hint_beside_kimis_words(
    installed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve(monkeypatch, Kimi({"models": _error(401, INVALID_AUTH)}))

    with pytest.raises(kimi_slots.KeyRejected) as caught:
        kimi_slots.add(KEY)

    said = str(caught.value)
    assert f'Kimi said "{INVALID_AUTH}"' in said, said
    assert "a Kimi Open Platform key or base URL" in said and "does not work here" in said, said
    assert "use a key from the Kimi Code Console" in said, said
    _nothing_added(installed, KEY)


@pytest.mark.parametrize(
    ("words", "fix", "not_said"),
    [
        (EXPIRED, "make a new key in the Kimi Code Console", "Open Platform"),
        (INVALID_AUTH, "a Kimi Open Platform key or base URL", "Kimi support"),
        (INACTIVE, "check that the Kimi account is still active", "Open Platform"),
        ("Something Kimi has not said before", "make a new key", "Open Platform"),
        (None, "a Kimi Open Platform key does not work here", "still active"),
    ],
    ids=["expired", "invalid-authentication", "inactive", "unknown-words", "no-words"],
)
def test_each_of_kimis_401s_gets_the_fix_its_own_words_call_for(
    words: str | None, fix: str, not_said: str
) -> None:
    said = kimi_slots.refusal_fix(words)
    assert fix in said and not_said not in said, said
    # The plan is the 403's (NoKimiCode), never a refused key's, whatever Kimi's words.
    assert "plan" not in said and "seat" not in said, said
    if words is None or words in (EXPIRED, "Something Kimi has not said before"):
        assert said.endswith(kimi_slots.KIMI_SIDE), said


def test_two_regions_that_refuse_in_different_words_are_each_quoted() -> None:
    kimi = Kimi(
        {"models": _error(401, EXPIRED)},
        hosts={("api.kimi.com", "models"): _error(401, INVALID_AUTH)},
    )
    with pytest.raises(kimi_slots.KeyRejected) as caught:
        kimi_slots.check_key(KEY, fetch=kimi)
    said = str(caught.value)
    assert f'api.kimi.ai said "{EXPIRED}"' in said, said
    assert f'api.kimi.com said "{INVALID_AUTH}"' in said, said
    assert "make a new key in the Kimi Code Console" in said, "the first region's fix"


def test_a_refusal_beside_an_unreachable_region_still_says_kimis_words() -> None:
    kimi = Kimi(
        {"models": _error(401, EXPIRED)},
        hosts={("api.kimi.com", "models"): OSError("connection refused")},
    )
    with pytest.raises(kimi_slots.KimiUnreachable) as caught:
        kimi_slots.check_key(KEY, fetch=kimi)
    said = str(caught.value)
    assert f'api.kimi.ai: refused the key: Kimi said "{EXPIRED}"' in said, said
    assert "api.kimi.com: connection refused" in said, said


# --------------------------------------------------------------- A3: a plan without Kimi Code


def test_kimis_403_for_a_plan_without_kimi_code_is_its_own_reading_never_a_refused_key() -> None:
    # Typed permission_error on the Anthropic path, permission_denied_error on the OpenAI one:
    # the same words, the same reading (manager, board seq 16548).
    for plan in (KIMI_PLAN_403, KIMI_PLAN_403_OPENAI):
        assert claude_kimi.KimiAnswer("u", *plan).reading == "plan_refused", plan
        assert not claude_kimi.key_refused(*plan), plan
    # Kimi's words are the plan's whatever the type, or none.
    for kind in ("permission_error", "something_else"):
        assert claude_kimi.plan_refused(*_error(403, PLAN_WORDS, kind)), kind
    untyped = (403, json.dumps({"error": {"message": PLAN_WORDS}}).encode())
    assert claude_kimi.KimiAnswer("u", *untyped).reading == "plan_refused"
    # A 403 that is Kimi's own authentication error is still a refused key.
    assert claude_kimi.KimiAnswer("u", *KIMI_AUTH_403).reading == "refused"
    auth_403 = _error(403, "Invalid Authentication", "authentication_error")
    assert claude_kimi.KimiAnswer("u", *auth_403).reading == "refused"
    # The edge's 403 says nothing of the key or the plan, JSON or HTML.
    assert claude_kimi.KimiAnswer("u", *EDGE_403).reading == "unreadable"
    html = (403, b"<html><title>subscription plan</title></html>")
    assert claude_kimi.KimiAnswer("u", *html).reading == "unreadable"
    # And a 401 is a refused key, whatever words it carries.
    plan_401 = _error(401, PLAN_WORDS, "permission_error")
    assert claude_kimi.KimiAnswer("u", *plan_401).reading == "refused"


@pytest.mark.parametrize("kind", ["permission_error", "permission_denied_error"])
@pytest.mark.parametrize(
    "message",
    [UNVERIFIED, NO_MODEL, NO_CONTEXT, "您当前的订阅无权访问 Kimi Code", None],
    ids=["membership-unverified", "model", "context", "localised", "no-words"],
)
def test_kimis_other_permission_403s_took_the_key_and_answered_nothing_never_a_refused_key(
    kind: str, message: str | None
) -> None:
    """Reviewer's MAJOR 1 and 2 on #958: a permission 403 comes after Kimi took the key, so it is
    never a refused key, whichever path typed it; and only Kimi's words for "no Kimi Code" are the
    plan's. The rest took the key and answered nothing (round 2: never "key ✗"): Kimi asks to
    retry the first, and a plan short of a model or a context length has Kimi Code."""
    error = {"type": kind, **({"message": message} if message else {})}
    body = json.dumps({"error": error}).encode()

    assert claude_kimi.KimiAnswer("u", 403, body).reading == "turned_away"
    assert claude_kimi.turned_away(403, body)
    assert not claude_kimi.key_refused(403, body)
    assert not claude_kimi.plan_refused(403, body)
    # Never the edge's 403, a refused key's, the plan's, or another status.
    for other in (EDGE_403, KIMI_AUTH_403, KIMI_PLAN_403, (401, body), (500, body)):
        assert not claude_kimi.turned_away(*other), other


PROXY_403S: dict[str, dict[str, Any]] = {
    "message": {"message": "Forbidden"},
    "empty": {},
    "untyped": {"error": {"message": "nope"}},
    "words": {"error": "Forbidden"},
    "problem-json": {"type": "about:blank", "title": "Forbidden", "message": "Forbidden"},
    "their-auth": {"type": "authentication_error", "message": "Sign in to the proxy"},
}
"""403s with plain JSON that something between rlx and Kimi answers, a company's proxy say."""


@pytest.mark.parametrize("payload", PROXY_403S.values(), ids=PROXY_403S.keys())
def test_a_403_without_kimis_own_error_type_says_nothing_of_the_key(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, payload: dict[str, Any]
) -> None:
    """#1041: the doctor said "key ✓ accepted" and "Kimi took the key and would not answer" of a
    403 Kimi may never have seen. It is an edge's: HTTP 403, and no words called Kimi's."""
    answer = (403, json.dumps(payload).encode())
    assert claude_kimi.KimiAnswer("u", *answer).reading == "unreadable"

    slot = _kimi_slot("proxied", auto=True)
    kimi = _serve(monkeypatch, Kimi({"usages": answer, "models": answer}))
    reading = service.usage(slot, fetch=kimi)
    assert reading.cause is UsageCause.http_error
    assert reading.reason == "HTTP 403 from Kimi's usage endpoint"
    (row,) = diagnostics._provider_slot_checks(live=True)
    assert "nothing said of the key" in row.detail, row.detail
    with pytest.raises(kimi_slots.KimiUnreachable) as caught:
        kimi_slots.check_key(KEY, "global", fetch=kimi)
    for text in (row.detail, str(caught.value)):
        assert "HTTP 403" in text, text
        for wrong in ("accepted", "Kimi said", "took the key", "Forbidden", "proxy"):
            assert wrong not in text, (wrong, text)
    # Nothing is held against the slot: the next read asks again.
    assert [a.slot for a in service.auto_pickable([slot])] == [slot.slot]


@pytest.mark.parametrize("kind", ["permission_error", "permission_denied_error"])
@pytest.mark.parametrize(
    "message", [UNVERIFIED, NO_MODEL, NO_CONTEXT], ids=["membership-unverified", "model", "context"]
)
def test_kimis_other_403s_record_nothing_keep_the_slot_choosable_and_say_kimis_words(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kind: str, message: str
) -> None:
    slot = _kimi_slot("wait", auto=True)
    kimi = _serve(monkeypatch, Kimi({"usages": _error(403, message, kind)}))
    kimi.answers["models"] = kimi.answers["usages"]

    reading = service.usage(slot, fetch=kimi)
    service.read_usage([slot], fetch=kimi)
    (row,) = diagnostics._provider_slot_checks(live=True)
    status = service.describe(slot)
    cell = accounts_view.problem_words(status, reading).plain
    tooltip = accounts_view.problem_tooltip(status, reading) or ""

    said = f'{claude_kimi.TURNED_AWAY} (HTTP 403): Kimi said "{message}"'
    assert reading.cause is UsageCause.turned_away, reading
    assert reading.reason == said, reading.reason
    assert not service.key_refused(slot)
    assert [a.slot for a in service.auto_pickable([slot])] == [slot.slot]
    # The doctor (round 2, board seq 16758): the key taken, and what Kimi said; never "key ✗".
    assert "key ✓ accepted" in row.detail and f"account ✗ {said}" in row.detail, row.detail
    # The Accounts page's cell: never a "server error"; Kimi's words on hover.
    assert cell == f"! {accounts_view.PROBLEM_WORDS[UsageCause.turned_away]}", cell
    assert "server error" not in cell and said in tooltip, (cell, tooltip)
    for text in (reading.reason or "", row.detail, reading.fix or "", row.fix or "", tooltip):
        for wrong in (claude_kimi.PLAN_REFUSED, "plan ✗", "key ✗", "Kimi refused", "re-add"):
            assert wrong not in text, (wrong, text)


def test_every_problems_words_fit_the_narrowest_problem_cell_whole() -> None:
    """A row with no usage says why across its usage cells, ``!`` and its cause's words: 27 cells
    where no row has a month window (``problem_width``), as on a machine whose only Kimi account
    is refused. ``Kimi: plan lacks Kimi Code`` took 28 there and read ``…Kimi Co…``; the words are
    #968's, so main and rc/kimi-cli say the same (review of #968, seq 16867)."""
    from rich.cells import cell_len

    narrowest = accounts_view.problem_width(months=False)
    assert narrowest == 27
    assert accounts_view.PROBLEM_WORDS[UsageCause.plan_refused] == "Kimi plan lacks Kimi Code"
    too_wide = {
        cause.value: words
        for cause, words in accounts_view.PROBLEM_WORDS.items()
        if cell_len(f"{accounts_view.PROBLEM_MARK} {words}") > narrowest
    }
    assert not too_wide, too_wide


def test_the_doctor_says_kimis_words_for_a_5xx_and_none_for_the_edges_403(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neither says anything of the key (the next --live asks again); Kimi's own words, when it
    gave some, say why, and an edge's page says none."""
    _kimi_slot("five")
    kimi = _serve(monkeypatch, Kimi({"models": (503, b'{"error":"overloaded"}')}))

    (row,) = diagnostics._provider_slot_checks(live=True)
    url = "https://api.kimi.ai/coding/v1/models"
    said = f'key ✗ HTTP 503 from {url}, nothing said of the key: Kimi said "overloaded"'
    assert said in row.detail, row.detail

    kimi.answers["models"] = EDGE_403
    (row,) = diagnostics._provider_slot_checks(live=True)
    assert f"key ✗ HTTP 403 from {url}, nothing said of the key" in row.detail, row.detail
    assert "Kimi said" not in row.detail and "account ✗" not in row.detail, row.detail


def test_the_add_says_kimi_could_not_verify_the_membership_just_then_and_adds_nothing(
    installed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kimi's fix for it is to wait and retry: the add says the key could not be checked, in
    Kimi's words, as for any answer it could not read. Not a plan without Kimi Code, not a
    refused key."""
    _serve(monkeypatch, Kimi({"models": _error(403, UNVERIFIED, "permission_denied_error")}))

    with pytest.raises(kimi_slots.KimiUnreachable) as caught:
        kimi_slots.add(KEY)

    assert not isinstance(caught.value, kimi_slots.NoKimiCode | kimi_slots.KeyRejected)
    said = str(caught.value)
    assert f'api.kimi.ai: HTTP 403: Kimi said "{UNVERIFIED}"' in said, said
    assert said.endswith("nothing was added"), said
    assert claude_kimi.PLAN_REFUSED not in said and "refused the key" not in said, said
    _nothing_added(installed, KEY)


@pytest.mark.parametrize(
    "plan", [KIMI_PLAN_403, KIMI_PLAN_403_OPENAI], ids=["anthropic-path", "openai-path"]
)
def test_the_add_says_a_plan_without_kimi_code_and_never_asks_for_a_new_key(
    installed: Path, monkeypatch: pytest.MonkeyPatch, plan: tuple[int, bytes]
) -> None:
    kimi = _serve(monkeypatch, Kimi({"models": plan}))

    with pytest.raises(kimi_slots.NoKimiCode) as caught:
        kimi_slots.add(KEY)

    assert not isinstance(caught.value, kimi_slots.KeyRejected)
    # A refused plan is a Kimi error and an accounts error, as rc's NoKimiCode(KimiError) was:
    # a caller that catches either never misses it (tester-eg2, seq 11890, mutant K958d).
    assert issubclass(kimi_slots.NoKimiCode, kimi_slots.KimiError)
    assert issubclass(kimi_slots.NoKimiCode, service.AccountsError)
    said = str(caught.value)
    assert said.startswith(f"{claude_kimi.PLAN_REFUSED} (api.kimi.ai)"), said
    assert f'Kimi said "{PLAN_WORDS}"' in said, said
    assert claude_kimi.PLAN_FIX in said, said
    for wrong in ("refused the key", "re-add", "new key", "accounts add"):
        assert wrong not in said, (wrong, said)
    _nothing_added(installed, KEY)
    # The region that took the key answered for its plan: China is never asked.
    assert kimi.paths() == ["api.kimi.ai/models"]


@pytest.mark.parametrize(
    "plan", [KIMI_PLAN_403, KIMI_PLAN_403_OPENAI], ids=["anthropic-path", "openai-path"]
)
def test_accounts_usage_says_the_plan_has_no_kimi_code_with_its_fix_never_a_re_key(
    fake_home: Path, runner: CliRunner, monkeypatch: pytest.MonkeyPatch, plan: tuple[int, bytes]
) -> None:
    slot = _kimi_slot("plan")
    _serve(monkeypatch, Kimi({"usages": plan}))

    reading = service.usage(slot, fetch=service.http_get)
    assert reading.cause is UsageCause.plan_refused, reading
    assert reading.reason == (f'{claude_kimi.PLAN_REFUSED} (HTTP 403): Kimi said "{PLAN_WORDS}"'), (
        reading.reason
    )
    assert reading.fix is not None and "plan that includes Kimi Code" in reading.fix
    assert "re-add" not in reading.fix and "--kimi" not in reading.fix, reading.fix

    result = runner.invoke(app, ["accounts", "usage", "--refresh"], env={"COLUMNS": "250"})

    assert result.exit_code == 0, result.output
    text = " ".join(result.output.split())
    assert claude_kimi.PLAN_REFUSED in text and "Your current subscription" in text, text
    assert "move the Kimi account to a plan that includes Kimi Code" in text, text
    assert "re-add its key" not in text and "Kimi refused" not in text, text


@pytest.mark.parametrize(
    "plan", [KIMI_PLAN_403, KIMI_PLAN_403_OPENAI], ids=["anthropic-path", "openai-path"]
)
def test_doctor_live_says_the_key_is_taken_and_the_plan_has_no_kimi_code(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, plan: tuple[int, bytes]
) -> None:
    slot = _kimi_slot("plan")
    _serve(monkeypatch, Kimi({"models": plan}))

    (row,) = diagnostics._provider_slot_checks(live=True)

    assert row.name == f"kimi-slot-{slot.slot}" and row.status != "ok"
    assert "key ✓ accepted" in row.detail, row.detail
    assert f"plan ✗ {claude_kimi.PLAN_REFUSED} (HTTP 403)" in row.detail, row.detail
    assert "Your current subscription does not have access to Kimi Code" in row.detail
    assert row.fix == claude_kimi.PLAN_FIX
    assert "Kimi refused" not in row.detail and "re-add" not in (row.fix or "")


def test_a_slot_whose_plan_kimi_refuses_is_out_of_automatic_choice_until_kimi_answers_it(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It was "refused" before, and so out of every automatic choice; a reading of its own must
    not put it back in: every prompt on it fails 403. Kimi answering it again (the plan changed)
    brings it back, with the same key."""
    slot = _kimi_slot("plan", auto=True)
    kimi = _serve(monkeypatch, Kimi({"usages": KIMI_PLAN_403}))

    service.read_usage([slot], fetch=kimi)

    assert service.key_refused(slot)
    assert service.auto_pickable([slot]) == []
    kimi.answers["usages"] = _ok(_usages(0.1))
    service.read_usage([slot], fetch=kimi)
    assert not service.key_refused(slot)
    assert [a.slot for a in service.auto_pickable([slot])] == [slot.slot]


# --------------------------------------------------------------- A5: the add, as before


@pytest.mark.parametrize("me", [ME_FREE, ME_ULTRA], ids=["me-says-free", "me-says-ultra"])
def test_the_add_goes_on_as_before_whatever_me_would_say_and_asks_kimi_only_for_models(
    installed: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, me: dict[str, Any]
) -> None:
    """Whatever ``/me`` would name, ``Free`` included, the add is today's: one ``GET /models``
    per region asked, no refusal, no warning, nothing said of a plan. A paid account whose
    ``/usages`` is ``{}`` still reads the plain note, never a plan's refusal."""
    kimi = _serve(monkeypatch, Kimi({"models": _ok(MODELS), "me": _ok(me), "usages": _ok({})}))

    added = kimi_slots.add(KEY)

    assert not added.refreshed and added.notes == ()
    assert kimi.paths() == ["api.kimi.ai/models"], "never /me, nor anything that spends quota"
    account = added.status.account
    assert (account.config_dir / provider.KEY_FILE).read_text() == KEY + "\n"
    reading = claude_kimi.usage(
        provider.provider_of(account),  # type: ignore[arg-type]
        now=None,
        fetch=kimi,
    )
    assert reading.cause is UsageCause.not_reported and reading.reason == claude_kimi.NOT_REPORTED

    # The command says what it always said: no word of a plan, a tier or a workspace.
    key_file = tmp_path / "kimi.key"
    key_file.write_text(KEY + "\n")
    rekey = ["accounts", "add", "--kimi", "--slot", str(account.slot), "--key-file", str(key_file)]
    result = CliRunner().invoke(app, rekey)
    assert result.exit_code == 0, result.output
    assert f"{provider.KIMI_ROW.shown} account {account.slot}" in result.output, result.output
    for unsaid in ("Free", "Ultra", "Made-up Workspace", "Kimi Code access", "plan"):
        assert unsaid not in result.output, (unsaid, result.output)
    assert [a.slot for a in core.managed_accounts()] == [account.slot]


# --------------------------------------------------------------- A6: Kimi's words, made safe


def test_kimis_words_never_carry_the_key_even_when_kimi_echoes_it(
    installed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    echoed = f"The API Key {KEY} appears to be invalid or may have expired."
    _serve(monkeypatch, Kimi({"models": _error(401, echoed)}))

    with pytest.raises(kimi_slots.KeyRejected) as caught:
        kimi_slots.add(KEY)

    said = str(caught.value)
    assert f"The API Key {claude_kimi.REDACTED} appears to be invalid" in said, said
    _key_said_nowhere(said)
    _nothing_added(installed, KEY)


def test_the_usage_reason_and_the_doctor_never_carry_an_echoed_key(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot = _kimi_slot("echo")
    key = "sk-kimi-test-echo"
    body = _error(403, f"Your current subscription ({key}) has no Kimi Code.", "permission_error")
    _serve(monkeypatch, Kimi({"usages": body, "models": body}))

    reading = service.usage(slot, fetch=service.http_get)
    (row,) = diagnostics._provider_slot_checks(live=True)

    for text in (reading.reason or "", row.detail):
        assert claude_kimi.REDACTED in text and key not in text, text


@pytest.mark.parametrize(
    "where",
    [0, 150, 185, 190, 195, 199, 400],
    ids=lambda n: f"key-at-{n}",
)
def test_kimis_words_are_capped_after_the_key_is_redacted_so_no_cut_leaves_a_piece_of_it(
    where: int,
) -> None:
    message = "x" * where + KEY + " " + "y" * 600
    words = claude_kimi.kimi_words(json.dumps({"error": {"message": message}}), KEY)
    assert words is not None and len(words) <= claude_kimi.WORDS_CAP, len(words or "")
    for size in range(8, len(KEY) + 1):
        assert KEY[:size] not in words, size  # never a head of the key the cut left whole


def test_kimis_words_lose_their_control_characters_and_a_key_hidden_by_them() -> None:
    hidden = KEY[:10] + "\x00" + KEY[10:]
    message = f"\x1b[31mred\x1b[0m line\nbreak‮flip \x07bell {hidden} \x7fdel"
    words = claude_kimi.kimi_words(json.dumps({"error": {"message": message}}), KEY)
    assert words == f"[31mred[0m line breakflip bell {claude_kimi.REDACTED} del", words
    assert not any(ord(ch) < 32 or ord(ch) == 127 for ch in words), words


def test_a_token_spelled_like_a_key_is_redacted_even_when_it_is_not_the_key_sent() -> None:
    words = claude_kimi.kimi_words(
        json.dumps({"error": {"message": "key sk-kimi-somebody-elses-1234 refused"}}), KEY
    )
    assert words == f"key {claude_kimi.REDACTED} refused", words
    # With no key to hand, a key-shaped token is still redacted.
    alone = claude_kimi.kimi_words(json.dumps({"message": "bad sk-kimi-abcdef123456 here"}))
    assert alone == f"bad {claude_kimi.REDACTED} here", alone


@pytest.mark.parametrize(
    "echo",
    [
        KEY[:15] + "\n" + KEY[15:],
        KEY[:15] + " \t " + KEY[15:],
        KEY.upper(),
        KEY[4:],
        KEY[-12:],
    ],
    ids=["line-break", "spaces", "upper-case", "no-sk-head", "a-12-char-tail"],
)
def test_a_key_echoed_split_or_recased_leaves_nothing_of_kimis_words(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, echo: str
) -> None:
    """Reviewer's MINOR 4 on #958: neither redaction matches an echo with whitespace inside or in
    another case, so its tail survived. Now, with any piece of the key still there, nothing of
    Kimi's is said at all."""
    body = json.dumps({"error": {"message": f"bad key {echo} here"}})
    assert claude_kimi.kimi_words(body, KEY) is None

    slot, key = _kimi_slot("split"), "sk-kimi-test-split"  # the slot's own fake key
    message = f"key {key[:9]}\n{key[9:]} refused"
    _serve(monkeypatch, Kimi({"usages": _error(401, message)}))
    reading = service.usage(slot, fetch=service.http_get)
    assert reading.reason == claude_kimi.KEY_REFUSED + " (HTTP 401)", reading.reason
    _key_said_nowhere(reading.reason or "", key)


def test_words_sharing_less_than_a_key_piece_with_the_key_are_still_said() -> None:
    message = f"Console keys start with {KEY[:8]} and {KEY[-8:]} is not one"
    words = claude_kimi.kimi_words(json.dumps({"error": {"message": message}}), KEY)
    assert words == message, words


@pytest.mark.parametrize(
    "body",
    [
        b"<!DOCTYPE html><title>Attention Required! | Cloudflare</title>",
        EDGE_403[1],
        b'{"error":{"type":"permission_error"}}',
        b'{"error":{"message":"\\u0000\\u0007  "}}',
        b"",
    ],
    ids=["html", "cloudflare-json", "no-message", "only-control", "empty"],
)
def test_nothing_is_relayed_where_kimi_said_nothing_readable(body: bytes) -> None:
    assert claude_kimi.kimi_words(body, KEY) is None
    assert claude_kimi.quoted(None) == ""
