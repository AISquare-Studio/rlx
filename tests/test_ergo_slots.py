"""Adding an Amazon Ergo account (EG2): ``services.ergo_slots`` and ``accounts add --ergo``.

The key is checked with Bedrock before anything is made, through the bridge's own check
(``services.provider_bridge.check_key``), and a refused key makes no slot; a re-add re-keys the
one Ergo slot in place. The bridge (EG1) is a stand-in here that answers as Bedrock would, and
records what it was asked: no test starts a process or sends a key anywhere. Every slot is
made in a redirected home (``fake_home``), and every key is a fake.
"""

from __future__ import annotations

import json
import re
import shutil
import stat
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import claude_accounts as core
from aisquare.core import claude_sharing as sharing
from aisquare.core.agent_adapters import claude_ergo
from aisquare.core.agent_adapters import claude_provider as provider
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import ergo_slots, provider_bridge, provider_slots

ERGO_KEY = "ABSKZmFrZS1lcmdvLWtleS1mb3ItdGVzdHMtb25seQ=="
NEW_KEY = "ABSKYW5vdGhlci1mYWtlLWVyZ28ta2V5LWZvci10ZXN0cw=="
SHORT_TERM = "bedrock-api-key-ZmFrZS1zaG9ydC10ZXJtLWtleQ=="
GLOBAL_ID = "global.amazon.ergo-1.0"
US_ID = "us.amazon.ergo-1.0"

_REAL_WHICH = shutil.which


def _installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name, *a, **k: "/opt/bin/claude" if name == "claude" else _REAL_WHICH(name),
    )


class Bedrock:
    """A stand-in bridge whose key check answers as Bedrock would: ``answer`` is what
    ``check_key`` returns (``ok`` by default), ``None`` for no answer at all. Records each check
    as (region, profile id, whether a slot existed yet), never the key. As EG1 round 2 (#953 at
    48b1c938) has it: ``port`` is where the next ``ensure_running`` answers, and a new port
    is a new token its key helper hands out only to settings naming that port."""

    def __init__(self, answer: SimpleNamespace | None = None, *, fails: bool = False) -> None:
        self.answer = answer if answer is not None else SimpleNamespace(ok=True)
        self.fails = fails
        self.checked: list[tuple[str, str, int]] = []
        self.ensured: list[Any] = []
        self.forgotten: list[Path] = []
        self.port = 53211

    def check_key(self, key: str, region: str, profile: str) -> SimpleNamespace:
        assert key.startswith(("ABSK", "bedrock-api-key-")), "the key as typed, trimmed"
        self.checked.append((region, profile, len(core.managed_accounts())))
        if self.answer is None:
            raise OSError("bedrock-runtime could not be reached")
        return self.answer

    def BridgeSlot(self, **fields: Any) -> SimpleNamespace:
        return SimpleNamespace(**fields)

    def ensure_running(self, slot: Any) -> SimpleNamespace:
        if self.fails:
            raise OSError("no free port")
        self.ensured.append(slot)
        return SimpleNamespace(base_url=f"http://127.0.0.1:{self.port}", port=self.port, pid=4242)

    def settings_for(self, slot: Any, running: Any) -> dict[str, Any]:
        return {"apiKeyHelper": "rlx-token", "env": {"ANTHROPIC_BASE_URL": running.base_url}}

    def forget(self, config_dir: Path) -> None:
        self.forgotten.append(config_dir)


def _refusal(
    status: int, code: str, message: str, *, key_refused: bool | None = None
) -> SimpleNamespace:
    """A refusal as EG1's ``KeyCheck`` gives it (``key_refused``: its round-2 property, absent
    from an older bridge, as ``None`` stands for here)."""
    answer = SimpleNamespace(ok=False, status=status, aws_code=code, aws_message=message)
    if key_refused is not None:
        answer.key_refused = key_refused
    return answer


@pytest.fixture
def bedrock(monkeypatch: pytest.MonkeyPatch) -> Bedrock:
    found = Bedrock()
    monkeypatch.setattr(provider_bridge, "bridge", lambda: found)
    _installed(monkeypatch)
    return found


def _use(monkeypatch: pytest.MonkeyPatch, found: Bedrock) -> Bedrock:
    monkeypatch.setattr(provider_bridge, "bridge", lambda: found)
    _installed(monkeypatch)
    return found


@pytest.fixture
def key_file(tmp_path: Path) -> Path:
    path = tmp_path / "ergo.key"
    path.write_text(ERGO_KEY + "\n")
    return path


# --------------------------------------------------------------------- the add


def test_an_add_checks_the_key_first_then_makes_the_slot_on_the_bridge(
    fake_home: Path, bedrock: Bedrock
) -> None:
    added = ergo_slots.add(f"  {ERGO_KEY}\n", region="eu-central-1")
    assert bedrock.checked == [("eu-central-1", GLOBAL_ID, 0)], "checked before any slot"
    account = added.status.account
    assert not added.refreshed and core.managed_accounts() == [account]
    found = provider.provider_of(account)
    assert found is not None and found.name == provider.ERGO
    assert (found.region, found.model) == ("eu-central-1", GLOBAL_ID)
    key = account.config_dir / provider.ERGO_KEY_FILE
    assert key.read_text().strip() == ERGO_KEY
    if sys.platform != "win32":
        assert stat.S_IMODE(key.stat().st_mode) == 0o600
    settings = json.loads(sharing.settings_path(account).read_text())
    assert settings["env"]["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:53211"
    assert settings["apiKeyHelper"] == "rlx-token"
    assert ERGO_KEY not in sharing.settings_path(account).read_text()
    first = json.loads(core.claude_json_path(account).read_text())
    assert first["hasCompletedOnboarding"] is True
    assert not core.auto_selectable(account), "out of automatic selection until enabled"


def test_a_new_slot_that_fails_after_its_bridge_started_forgets_bridge_and_key(
    fake_home: Path, bedrock: Bedrock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review nit 13: a new slot taken away again lets go of its bridge and its key first, so
    a file the bridge held open on Windows never keeps the key behind in a half-deleted slot."""
    kept: list[Path] = []

    def refused(account: Any) -> Any:
        kept.append(account.config_dir / provider.ERGO_KEY_FILE)
        assert kept[0].is_file()  # the key was written, and the bridge started
        raise OSError("the sign-in could not be completed")

    monkeypatch.setattr(accounts_service, "complete_sign_in", refused)
    with pytest.raises(OSError, match="sign-in"):
        ergo_slots.add(ERGO_KEY)
    [key] = kept
    assert bedrock.forgotten == [key.parent] and bedrock.ensured
    assert not key.exists() and core.managed_accounts() == []


def test_a_failed_add_whose_bridge_forget_raises_still_drops_the_key_and_the_slot(
    fake_home: Path, bedrock: Bedrock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 2, nit 3: the clean-up is best effort whatever the bridge's forget raises. A
    ``RuntimeError`` there (not the ``OSError`` it was ready for) was raised in place of the
    add's own error, the slot was never discarded, and the new slot's key file stayed."""
    kept: list[Path] = []

    def refused(account: Any) -> Any:
        kept.append(account.config_dir / provider.ERGO_KEY_FILE)
        raise OSError("the sign-in could not be completed")

    def forget(config_dir: Path) -> None:
        bedrock.forgotten.append(config_dir)
        raise RuntimeError("the bridge's state could not be read")

    monkeypatch.setattr(accounts_service, "complete_sign_in", refused)
    monkeypatch.setattr(bedrock, "forget", forget)
    with pytest.raises(OSError, match="sign-in"):  # the add's own error, not forget's
        ergo_slots.add(ERGO_KEY)
    [key] = kept
    assert bedrock.forgotten == [key.parent]
    assert not key.exists() and not key.parent.exists()
    assert core.managed_accounts() == []


def test_a_failed_add_whose_key_file_cannot_be_deleted_still_drops_the_slot(
    fake_home: Path, bedrock: Bedrock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The twin of the bridge's forget raising: a key file that cannot be deleted (a
    ``PermissionError`` from ``forget_key``) costs nothing either. The add's own error is
    raised, never forget's, and the slot is still discarded, its key file with its folder
    (tester-eg2, seq 11890: mutant FG2, the suppress around ``forget_key`` dropped, passed)."""
    kept: list[Path] = []

    def refused(account: Any) -> Any:
        kept.append(account.config_dir / provider.ERGO_KEY_FILE)
        raise OSError("the sign-in could not be completed")

    def undeletable(account: Any) -> None:
        raise PermissionError("the key file could not be deleted")

    monkeypatch.setattr(accounts_service, "complete_sign_in", refused)
    monkeypatch.setattr(provider, "forget_key", undeletable)
    with pytest.raises(OSError, match="sign-in") as raised:  # the add's own error
        ergo_slots.add(ERGO_KEY)
    assert raised.type is OSError, raised.value
    [key] = kept
    assert bedrock.forgotten == [key.parent]
    assert not key.exists() and not key.parent.exists()
    assert core.managed_accounts() == []


@pytest.mark.parametrize(
    ("answer", "says", "never"),
    [
        (
            _refusal(403, "AccessDeniedException", "Authentication failed", key_refused=True),
            "make another long-term Bedrock API key",
            ("IAM",),
        ),
        (
            _refusal(
                403,
                "AccessDeniedException",
                "User is not authorized to perform: bedrock:InvokeModelWithResponseStream",
                key_refused=False,
            ),
            "its IAM user may not call",
            # The IAM fix alone, never the key-or-IAM words a bridge that cannot tell gets
            # (the tester's T4 on #146: mutant KR3 dropped this branch and every test passed).
            ("make another", "wrong, expired or revoked"),
        ),
        (  # Bedrock refuses a malformed or expired key under 400 too (the tester's EG1 list)
            _refusal(400, "ValidationException", "Invalid API Key format", key_refused=True),
            "make another long-term Bedrock API key",
            ("does not serve Ergo",),
        ),
    ],
    ids=["the-key-itself", "its-iam-user", "the-key-under-400"],
)
def test_the_bridge_telling_key_from_iam_says_the_one_fix(
    fake_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    answer: SimpleNamespace,
    says: str,
    never: tuple[str, ...],
) -> None:
    """EG1's ``KeyCheck.key_refused`` (review 8): a key Bedrock refused itself needs another
    key, whatever the status it came under (a 400 included: a :class:`KeyRejected`, never the
    Region or profile words); a 403 with the key taken is its IAM user's permissions. Either
    way nothing is made."""
    _use(monkeypatch, Bedrock(answer))
    with pytest.raises(ergo_slots.KeyRejected) as refused:
        ergo_slots.add(ERGO_KEY)
    said = str(refused.value)
    assert says in said and not [words for words in never if words in said], said
    assert core.managed_accounts() == []


@pytest.mark.parametrize(
    "key_refused", [False, None], ids=["the-bridge-read-iam", "a-bridge-that-cannot-tell"]
)
def test_the_usual_api_key_403_names_the_permissions_aws_named_and_the_call_needs(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, key_refused: bool | None
) -> None:
    """Round 2, MINOR 2: an API key whose IAM user lacks ``bedrock:CallWithBearerToken`` is the
    usual 403. The advice left out the permission AWS had just named. It says each one the
    bridge's calls need, as EG1's Doctor does, whether the bridge read the 403 as IAM or could
    not tell: the use of the key, the streamed call, and ``InvokeModel`` for a call without a
    stream (Claude Code asks for one when a stream fails)."""
    _use(
        monkeypatch,
        Bedrock(
            _refusal(
                403,
                "AccessDeniedException",
                "User is not authorized to perform: bedrock:CallWithBearerToken",
                key_refused=key_refused,
            )
        ),
    )
    with pytest.raises(ergo_slots.KeyRejected) as refused:
        ergo_slots.add(ERGO_KEY)
    said = str(refused.value)
    advice = said.split(" — ", 1)[1]  # what follows AWS's own words
    assert "bedrock:CallWithBearerToken" in advice
    assert "bedrock:InvokeModelWithResponseStream" in advice
    assert "bedrock:InvokeModel," in advice
    assert claude_ergo.IAM_ACTIONS in advice
    if key_refused is False:  # read as IAM: the key itself is not in doubt
        assert "wrong, expired or revoked" not in advice, advice
    assert core.managed_accounts() == []


def test_a_refused_key_makes_no_slot_and_says_awss_words_then_what_they_mean(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use(
        monkeypatch,
        Bedrock(
            _refusal(
                403,
                "AccessDeniedException",
                "User is not authorized to perform: bedrock:InvokeModelWithResponseStream",
            )
        ),
    )
    with pytest.raises(ergo_slots.KeyRejected) as refused:
        ergo_slots.add(ERGO_KEY)
    said = str(refused.value)
    assert "AccessDeniedException" in said and "IAM" in said and GLOBAL_ID in said
    assert ERGO_KEY not in said and ERGO_KEY[-8:] not in said
    assert core.managed_accounts() == []


@pytest.mark.parametrize(
    ("answer", "error", "words"),
    [
        (
            _refusal(
                403, "UnrecognizedClientException", "Credential should be scoped to a valid region."
            ),
            ergo_slots.KeyRejected,
            "this key is for another Region",
        ),
        (
            _refusal(404, "ResourceNotFoundException", "Model not found."),
            ergo_slots.ErgoError,
            "is not served there",
        ),
        (
            _refusal(400, "ValidationException", "The provided model identifier is invalid."),
            ergo_slots.ErgoError,
            "does not serve Ergo for this key",
        ),
        (None, ergo_slots.ErgoUnreachable, "could not be reached"),
    ],
)
def test_each_bedrock_refusal_is_said_in_its_own_words_and_adds_nothing(
    fake_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    answer: SimpleNamespace | None,
    error: type[Exception],
    words: str,
) -> None:
    found = _use(monkeypatch, Bedrock(answer))
    if answer is None:
        found.answer = None  # type: ignore[assignment]
    with pytest.raises(error, match=words):
        ergo_slots.add(ERGO_KEY, region="us-east-1")
    assert core.managed_accounts() == []


def test_a_throttled_check_still_proves_the_key_and_says_so(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use(monkeypatch, Bedrock(_refusal(429, "ThrottlingException", "Too many tokens")))
    added = ergo_slots.add(ERGO_KEY)
    assert claude_ergo.THROTTLED_AT_ADD in added.notes
    assert len(core.managed_accounts()) == 1


def test_a_throttle_the_bridge_reads_as_taken_is_said_too(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    taken = SimpleNamespace(ok=True, status=429, aws_code="ThrottlingException", aws_message="")
    _use(monkeypatch, Bedrock(taken))
    assert claude_ergo.THROTTLED_AT_ADD in ergo_slots.add(ERGO_KEY).notes


def test_a_check_the_bridge_will_not_send_adds_nothing_and_says_why(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Unsendable(Bedrock):
        def check_key(self, key: str, region: str, profile: str) -> SimpleNamespace:
            raise ValueError("not an AWS Region name: 'mars-1'")

    _use(monkeypatch, Unsendable())
    with pytest.raises(ergo_slots.ErgoError, match="nothing was sent"):
        ergo_slots.add(ERGO_KEY)
    assert core.managed_accounts() == []


def test_a_short_term_key_is_taken_and_said_to_end_soon(fake_home: Path, bedrock: Bedrock) -> None:
    added = ergo_slots.add(SHORT_TERM)
    assert claude_ergo.SHORT_TERM_NOTE in added.notes


def test_a_region_or_profile_that_cannot_serve_ergo_asks_bedrock_nothing(
    fake_home: Path, bedrock: Bedrock
) -> None:
    with pytest.raises(ergo_slots.ErgoError, match="eu-west-1"):
        ergo_slots.add(ERGO_KEY, region="eu-west-1", profile="us")
    with pytest.raises(ergo_slots.ErgoError):
        ergo_slots.add(ERGO_KEY, region="not a region")
    assert bedrock.checked == [] and core.managed_accounts() == []


def test_a_bridge_that_will_not_start_takes_the_new_slot_away(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use(monkeypatch, Bedrock(fails=True))
    with pytest.raises(provider_bridge.BridgeDown, match="did not start"):
        ergo_slots.add(ERGO_KEY)
    assert core.managed_accounts() == []


def test_a_build_whose_bridge_cannot_check_a_key_adds_nothing(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _installed(monkeypatch)
    monkeypatch.setattr(provider_bridge, "bridge", lambda: SimpleNamespace())
    with pytest.raises(provider_bridge.BridgeDown, match="cannot check a key"):
        ergo_slots.add(ERGO_KEY)
    assert core.managed_accounts() == []


def test_an_ergo_slot_starts_at_medium_effort_and_keeps_one_a_person_set(
    fake_home: Path, bedrock: Bedrock
) -> None:
    """The tester's T1 on #146 (round 2): with nothing naming an effort, Claude Code asks for
    high on every turn of an Ergo slot (``CLAUDE_CODE_ALWAYS_ENABLE_EFFORT``), so every turn
    thought, and billed its thinking, at high. The slot's settings.json starts at medium,
    written only where the file names none: one a person set there holds through a re-key and
    every launch. Nothing in its env pins one, so ``/effort`` and ``--effort`` still change it.
    A Kimi slot's settings get none: its effort is pinned in its env, as before."""
    account = ergo_slots.add(ERGO_KEY).status.account
    path = sharing.settings_path(account)
    settings = json.loads(path.read_text())
    assert settings[provider.EFFORT_SETTING] == provider.ERGO_EFFORT == "medium"
    assert provider.EFFORT_VAR not in settings["env"]
    settings[provider.EFFORT_SETTING] = "low"  # a person's own
    path.write_text(json.dumps(settings))

    ergo_slots.add(NEW_KEY)  # re-keyed in place
    found = provider.provider_of(account)
    assert found is not None
    bedrock.port = 53299  # the bridge came back on another port: a launch writes the file
    assert provider_bridge.ensure(account, found)
    settings = json.loads(path.read_text())
    assert settings[provider.EFFORT_SETTING] == "low"
    assert settings["env"]["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:53299"

    kimi = core.create_account(core.AGENT)
    provider_slots.write_slot(
        kimi,
        "sk-kimi-test-0000-fake",
        provider=provider.KIMI,
        region="global",
        model=provider.DEFAULT_MODEL,
    )
    assert provider.EFFORT_SETTING not in json.loads(sharing.settings_path(kimi).read_text())


# --------------------------------------------------------------------- the re-key


def test_a_re_add_re_keys_the_one_ergo_slot_in_place_keeping_its_route(
    fake_home: Path, bedrock: Bedrock
) -> None:
    first = ergo_slots.add(ERGO_KEY, region="us-east-1", profile="us").status.account
    again = ergo_slots.add(NEW_KEY)
    assert again.refreshed and again.status.account.slot == first.slot
    assert core.managed_accounts() == [first]
    assert (first.config_dir / provider.ERGO_KEY_FILE).read_text().strip() == NEW_KEY
    found = provider.provider_of(first)
    assert found is not None and (found.region, found.model) == ("us-east-1", US_ID)
    assert bedrock.checked[-1] == ("us-east-1", US_ID, 1), "checked on the slot's own route"

    bedrock.port = 53299  # the bridge came back on another port since: a new token there
    moved = ergo_slots.add(NEW_KEY, slot=str(first.slot), region="us-west-2", profile="global")
    found = provider.provider_of(moved.status.account)
    assert found is not None and (found.region, found.model) == ("us-west-2", GLOBAL_ID)
    settings = json.loads(sharing.settings_path(first).read_text())
    assert settings["env"]["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:53299"
    assert settings["env"]["ANTHROPIC_MODEL"] == GLOBAL_ID


def test_two_ergo_slots_need_one_named_and_a_kimi_slot_is_not_re_keyed_as_ergo(
    fake_home: Path, bedrock: Bedrock
) -> None:
    ergo_slots.add(ERGO_KEY)
    ergo_slots.add(ERGO_KEY, new=True)
    with pytest.raises(ergo_slots.ErgoError, match="several Ergo accounts"):
        ergo_slots.add(NEW_KEY)
    kimi = core.create_account(core.AGENT)
    provider_slots.write_slot(
        kimi,
        "sk-kimi-test-0000-fake",
        provider=provider.KIMI,
        region="global",
        model=provider.DEFAULT_MODEL,
    )
    with pytest.raises(ergo_slots.ErgoError, match="is not an Ergo account"):
        ergo_slots.add(NEW_KEY, slot=str(kimi.slot))


# --------------------------------------------------------------------- the command


def test_accounts_add_ergo_names_the_new_slot_and_never_the_key(
    fake_home: Path, bedrock: Bedrock, key_file: Path
) -> None:
    result = CliRunner().invoke(
        app,
        [
            "accounts",
            "add",
            "--ergo",
            "--key-file",
            str(key_file),
            "--region",
            "us-east-2",
            "--model",
            "us",
        ],
    )
    assert result.exit_code == 0, result.output
    (account,) = core.managed_accounts()
    # the kind as the add menu names it, its beta mark on it (reviewer-fu2, round 1, NIT 6)
    assert f"Added Amazon Ergo (beta) account {account.slot}" in result.output, result.output
    assert ERGO_KEY not in result.output and ERGO_KEY[-8:] not in result.output
    assert bedrock.checked == [("us-east-2", US_ID, 0)]

    result = CliRunner().invoke(
        app, ["--json", "accounts", "add", "--ergo", "--key-file", str(key_file)]
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["refreshed"] == account.slot and payload["added"] is None
    assert payload["provider"]["name"] == "ergo"


def test_accounts_add_ergo_with_a_refused_key_exits_non_zero_and_adds_nothing(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, key_file: Path
) -> None:
    _use(monkeypatch, Bedrock(_refusal(403, "UnrecognizedClientException", "invalid token")))
    result = CliRunner().invoke(app, ["accounts", "add", "--ergo", "--key-file", str(key_file)])
    assert result.exit_code != 0
    assert (
        "Amazon Bedrock refused the key" in result.output and "Nothing was added" in result.output
    )
    assert ERGO_KEY[-8:] not in result.output
    assert core.managed_accounts() == []


def test_the_add_help_says_to_make_the_key_with_an_expiry_and_the_permissions_rlx_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``accounts add --help`` tells the person, in one sentence, to give the key an expiry
    and its IAM user only the actions rlx calls, each named, no wildcard; drawn as on a
    100-column terminal with no styles (CI forces one), its box and wrapping aside."""
    import typer.rich_utils
    from rich.console import Console

    monkeypatch.setattr(
        typer.rich_utils,
        "_get_rich_console",
        lambda stderr=False: Console(
            width=100,
            color_system=None,
            force_terminal=False,
            legacy_windows=False,
            highlight=False,
            stderr=stderr,
        ),
    )
    result = CliRunner().invoke(app, ["accounts", "add", "--help"])
    assert result.exit_code == 0, result.output
    words = result.output.translate(str.maketrans("", "", "─│╭╮╰╯")).split()
    advice = claude_ergo.KEY_ADVICE.split()
    assert any(words[at : at + len(advice)] == advice for at in range(len(words))), words
    assert "expiry" in claude_ergo.KEY_ADVICE and claude_ergo.IAM_ACTIONS in claude_ergo.KEY_ADVICE
    assert _named_actions(claude_ergo.KEY_ADVICE) == ERGO_ACTIONS


ERGO_ACTIONS = {
    "bedrock:InvokeModel",  # Converse: a call without a stream
    "bedrock:InvokeModelWithResponseStream",  # ConverseStream: every streamed turn
    "bedrock:CallWithBearerToken",  # the use of a Bedrock API key at all
}


def _named_actions(text: str) -> set[str]:
    """The ``bedrock:`` actions a text names, each as written (a wildcard would stay in)."""
    return set(re.findall(r"bedrock:[A-Za-z*]+", text))


def test_every_place_that_says_what_the_key_needs_names_the_same_three_actions() -> None:
    """The add's advice, its IAM words, the bridge's (and so the Doctor's), the page in docs
    and the Changelog's Amazon Ergo entry name the same actions, each one in full: a key made
    to the letter of any of them runs every call the bridge makes, a call without a stream
    too."""
    from aisquare.services.bedrock_bridge import converse

    assert _named_actions(claude_ergo.IAM_ACTIONS) == ERGO_ACTIONS
    assert _named_actions(converse.IAM) == ERGO_ACTIONS
    root = Path(__file__).resolve().parents[1]
    docs = (root / "docs" / "amazon-ergo.md").read_text(encoding="utf-8")
    lines = [line for line in docs.split("\n\n") if "bedrock:" in line]
    assert len(lines) == 2, lines  # the key's paragraph and the AccessDenied row
    for said in lines:
        assert _named_actions(said) == ERGO_ACTIONS, said
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    entries = [entry for entry in changelog.split("\n- ") if "bedrock:" in entry]
    assert any("Amazon Ergo" in entry for entry in entries), entries  # the entry that adds it
    for said in entries:
        assert _named_actions(said) == ERGO_ACTIONS, said


def test_the_key_flags_go_with_kimi_or_ergo_and_ergos_model_is_its_profile(
    fake_home: Path, bedrock: Bedrock, key_file: Path
) -> None:
    both = CliRunner().invoke(app, ["accounts", "add", "--kimi", "--ergo"])
    assert both.exit_code != 0 and "one or the other" in both.output
    stray = CliRunner().invoke(app, ["accounts", "add", "--region", "us-west-2"])
    assert stray.exit_code != 0 and "--ergo" in stray.output
    kimis = CliRunner().invoke(
        app, ["accounts", "add", "--ergo", "--key-file", str(key_file), "--model", "k3.1-pro"]
    )
    assert kimis.exit_code != 0 and "k3.1-pro" in kimis.output
    assert core.managed_accounts() == [] and bedrock.checked == []
    by_id = CliRunner().invoke(
        app, ["accounts", "add", "--ergo", "--key-file", str(key_file), "--model", US_ID]
    )
    assert by_id.exit_code == 0, by_id.output
    assert bedrock.checked == [("us-west-2", US_ID, 0)]
