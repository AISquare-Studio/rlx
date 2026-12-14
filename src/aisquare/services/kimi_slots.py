"""Kimi Code-backed Claude Code accounts: add one from a Kimi Code Console key, or refresh its key.

A Kimi slot is a managed Claude Code slot (``core.claude_accounts``) whose provider is Kimi
Code (``core.agent_adapters.claude_provider``, the seam every other module asks). Adding one
takes no sign-in session: the key is checked against Kimi first, and only a key Kimi takes
makes a slot. A refusal says Kimi's own words and the fix that fits them: a key Kimi refuses
(:class:`KeyRejected`), or a key it takes on a plan it says has no Kimi Code
(:class:`NoKimiCode`). Then, in the new slot alone:

- the marker records the provider (region, base URL, model, the key's file);
- the key goes into a 0600 file beside it, and nowhere else;
- ``settings.json`` carries Kimi's Claude Code configuration and an ``apiKeyHelper`` that
  reads the file, so the key is in no settings file;
- ``.claude.json`` answers Claude Code's first-run questions (its onboarding), so the first
  session starts at the prompt: with a key helper and no ``ANTHROPIC_API_KEY`` there is no
  "use this API key?" question to answer, and no login screen;
- the plain claude's permissions (``allow``, ``ask``, ``deny``, ``additionalDirectories``)
  are merged into its ``settings.json`` (``core.claude_sharing.merge_permissions``): its
  sessions run in acceptEdits, so a shell command no rule covers would wait for a person,
  and its settings can never link to the plain claude's as an Anthropic slot's can, since
  they decide its login. ``accounts settings --sync`` and ``[accounts] share_settings`` merge
  them again;
- rlx's hooks are installed, as in any slot (``complete_sign_in``).

Anything that fails after the slot was made takes the slot away again: a refused key, a plan
without Kimi Code, or a write that failed, leaves no slot behind, and a refreshed slot as it
was.

Re-adding (``accounts add --kimi`` while a Kimi slot exists) or naming a slot refreshes that
slot's key, and its region or model when given, in place: the same number, the same hooks,
the same transcripts. A region or model not given is the slot's own: its region is the one
asked first, and its model is kept.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from aisquare.core import atomic
from aisquare.core import claude_accounts as core
from aisquare.core import claude_sharing as sharing
from aisquare.core import program as prog
from aisquare.core.agent_adapters import claude_kimi
from aisquare.core.agent_adapters import claude_provider as provider_core
from aisquare.core.agent_adapters.types import UsageFetch
from aisquare.core.places import APP_SETTINGS
from aisquare.models import ClaudeAccount, ClaudeAccountStatus
from aisquare.services import claude_accounts as accounts_service

ONBOARDED: Mapping[str, Any] = {"hasCompletedOnboarding": True}
"""What a Kimi slot's first ``.claude.json`` says: onboarding done, so Claude Code opens at its
prompt. Measured with Claude Code 2.1.335 (2026-12-03) in a scratch config dir: without it the
first session opens on the theme picker; with it and the key helper, straight at the prompt
(no API-key or login question). Folder trust is asked as on any slot, and shared to it as to
any slot (``core.claude_sharing``)."""


class KimiError(accounts_service.AccountsError):
    """Why a Kimi account was not added or refreshed, in words for the terminal."""


class KeyRejected(KimiError):
    """Kimi answered that the key is not a Kimi Code key it takes."""


class NoKimiCode(KimiError):
    """Kimi took the key and will not serve Kimi Code to its account: the plan, or the account's
    seat in a Kimi Business workspace, has none. A new key on the same plan fails alike."""


class KimiUnreachable(KimiError):
    """Kimi could not be asked: the network, TLS or Kimi itself failed."""


@dataclass(frozen=True)
class KimiAdded:
    """What :func:`add` did: the slot's status, whether it was an existing slot refreshed, and
    what could not be done beside it (the plain claude's permissions not merged in)."""

    status: ClaudeAccountStatus
    refreshed: bool
    notes: tuple[str, ...] = ()


def clean_key(raw: str) -> str:
    """The key as typed or read: one token, whitespace around it dropped. :class:`KimiError`
    for an empty one, or one with whitespace or control characters inside: nothing to send."""
    key = raw.strip()
    flaw = provider_core.key_flaw(key)  # THE rule, the one the key's reader applies too
    if flaw == "empty":
        raise KimiError("no key was given — paste the key from the Kimi Code Console")
    if flaw == "split":
        raise KimiError(
            "that is not one key: it has spaces, line breaks or control characters inside"
        )
    if flaw == "not_ascii":
        # A key is ASCII; a pasted one cut short ends in '…'. Said here, not by the HTTP
        # layer, which cannot put it in a header and read as a network failure.
        raise KimiError(
            "that is not a whole key: it has a character no key has (a '…' where it was "
            "cut short?) — copy it again from the Kimi Code Console"
        )
    return key


CONSOLE = "the Kimi Code Console (kimi.com/code/console or kimi.ai/code/console)"
"""Where a Kimi Code key is made."""

_OPEN_PLATFORM = re.compile(r"\binvalid authentication\b", re.IGNORECASE)
"""Kimi's 401 for a key or base URL of the Kimi Open Platform used on Kimi Code (its error
reference, https://www.kimi.com/code/docs/en/kimi-code/error-reference.html, 2026-12-13)."""

_INACTIVE = re.compile(r"\bnot found or is no longer active\b", re.IGNORECASE)
"""Kimi's 401 for an account that is gone or disabled (the same reference)."""


KIMI_SIDE: Final = "if a brand-new key is refused too, it is on Kimi's side: ask Kimi support"
"""The last word on a refused key: Kimi Business Console keys got Kimi's 401 "invalid or may
have expired" from every client, Claude Code itself included (board seq 16733, 2026-12-14), so
past a new key nothing here, nor the plan, mends it."""


def refusal_fix(words: str | None) -> str:
    """What to do about a key Kimi refused, by Kimi's ``words``: an Open Platform key's fix only
    where Kimi says "Invalid Authentication", the case its reference gives it for; an account
    to check where Kimi says it is gone; else (the key "invalid or may have expired", words rlx
    does not know, or none) a new Console key, then Kimi's support (:data:`KIMI_SIDE`). Never
    the plan: a plan without Kimi Code is Kimi's 403 (:class:`NoKimiCode`), not a refused key."""
    if words and _OPEN_PLATFORM.search(words):
        return (
            f"use a key from {CONSOLE}; a Kimi Open Platform key or base URL (platform.kimi.ai, "
            "api.moonshot.ai) does not work here"
        )
    if words and _INACTIVE.search(words):
        return (
            "check that the Kimi account is still active (sign in at kimi.com), then make a new "
            f"key in {CONSOLE}"
        )
    if words:
        return f"make a new key in {CONSOLE}; {KIMI_SIDE}"
    return f"use a key from {CONSOLE} (a Kimi Open Platform key does not work here); {KIMI_SIDE}"


def check_key(
    key: str,
    region: str | None = None,
    *,
    fetch: UsageFetch | None = None,
    first: str | None = None,
) -> str:
    """The region whose Kimi Code endpoint takes ``key``: ``region`` alone when named, else
    ``first`` (a refreshed slot's own region), then the others in their order, the global one
    before China's (``claude_provider.REGIONS``). One authenticated ``GET {base}/v1/models``
    each, the request every read of Kimi makes (``claude_kimi.ask``), read as each of them
    reads it (``KimiAnswer.reading``). :class:`KeyRejected` when every region asked refuses
    the key itself (a 401, or a 403 that is Kimi's own authentication error), in Kimi's words
    with the fix they call for (:func:`refusal_fix`); :class:`NoKimiCode` as soon as one takes
    the key and says the plan has no Kimi Code (``claude_kimi.plan_refused``);
    :class:`KimiUnreachable` when none could say: no answer, an edge's 403, a 5xx, or Kimi's
    other 403s, which take the key and answer nothing (``claude_kimi.turned_away``: membership
    it could not verify just then, which Kimi asks to retry). The key is
    sent and never said: no message here quotes it, Kimi's words redacted of it
    (``claude_kimi.kimi_words``)."""
    get = fetch or accounts_service.http_get
    regions = (
        [region]
        if region is not None
        else sorted(provider_core.REGIONS, key=lambda name: name != first)
    )
    refused: list[tuple[str, str | None]] = []
    failed: list[str] = []
    for name in regions:
        answer = claude_kimi.ask(
            provider_core.REGIONS[name], claude_kimi.MODELS_PATH, key, fetch=get
        )
        reading = answer.reading
        if reading == "answered":
            return name
        words = claude_kimi.kimi_words(answer.body, key)
        if reading == "plan_refused":
            raise NoKimiCode(
                f"{claude_kimi.PLAN_REFUSED} ({answer.host}){claude_kimi.quoted(words)} — "
                f"{claude_kimi.PLAN_FIX}"
            )
        if reading == "refused":
            refused.append((answer.host, words))
        elif answer.error is not None:  # the network, a timeout, TLS: Kimi was not asked
            failed.append(f"{answer.host}: {_reason(answer.error)}")
        else:
            failed.append(f"{answer.host}: HTTP {answer.status}{claude_kimi.quoted(words)}")
    if refused and not failed:
        where = " and ".join(host for host, _ in refused)
        fix = refusal_fix(next((words for _, words in refused if words), None))
        raise KeyRejected(f"Kimi refused the key ({where}){_said(refused)} — {fix}")
    refusals = [f"{host}: refused the key{claude_kimi.quoted(words)}" for host, words in refused]
    said = "; ".join([*refusals, *failed])
    raise KimiUnreachable(f"the key could not be checked with Kimi ({said}) — nothing was added")


def _said(refused: list[tuple[str, str | None]]) -> str:
    """Kimi's words for a refusal in every region asked: once when they agree, by host when
    they do not, nothing when Kimi gave none."""
    distinct = list(dict.fromkeys(words for _, words in refused if words))
    if len(distinct) <= 1:
        return claude_kimi.quoted(distinct[0] if distinct else None)
    return ": " + "; ".join(f'{host} said "{words}"' for host, words in refused if words)


def _reason(exc: BaseException) -> str:
    reason = getattr(exc, "reason", None)
    return str(reason if reason is not None else exc) or type(exc).__name__


def kimi_accounts() -> list[ClaudeAccount]:
    """Every Kimi-backed slot, lowest first."""
    return [a for a in core.managed_accounts() if provider_core.is_kimi(a)]


def _target(slot: str | None, *, new: bool) -> ClaudeAccount | None:
    """The slot an add refreshes in place, or ``None`` for a new one: the slot named, else
    the one Kimi slot there is (re-adding replaces its key). Two or more and none named is
    refused: which one is the human's to say."""
    if slot is not None:
        account = accounts_service.resolve(slot)
        if not provider_core.is_kimi(account):
            raise KimiError(
                f"slot {account.slot} is not a Kimi account — its key cannot be replaced; "
                "add a Kimi account without --slot"
            )
        return account
    if new:
        return None
    existing = kimi_accounts()
    if len(existing) > 1:
        slots = ", ".join(str(a.slot) for a in existing)
        raise KimiError(
            f"there are several Kimi accounts (slots {slots}) — name the one whose key this "
            "replaces with --slot, or add another with --new"
        )
    return existing[0] if existing else None


def add(
    key: str,
    *,
    region: str | None = None,
    model: str | None = None,
    slot: str | None = None,
    new: bool = False,
    fetch: UsageFetch | None = None,
) -> KimiAdded:
    """Add a Kimi-backed Claude Code account from ``key``, or refresh one's key in place.

    The key is checked first (:func:`check_key`): nothing is made or changed before Kimi
    takes it. A new slot that fails to be written is taken away again. ``model`` is one of
    ``claude_provider.KIMI_MODELS`` (default ``k3.1-pro``; a refresh keeps the slot's)."""
    key = clean_key(key)
    if region is not None and region not in provider_core.REGIONS:
        raise KimiError(f"no Kimi region {region!r} — {' or '.join(provider_core.REGIONS)}")
    if model is not None and model not in provider_core.CONTEXT_WINDOWS:
        raise KimiError(f"no Kimi model {model!r} — {' or '.join(provider_core.KIMI_MODELS)}")
    target = _target(slot, new=new)
    current = provider_core.provider_of(target) if target is not None else None
    found = check_key(key, region, fetch=fetch, first=current.region if current else None)
    if target is not None:
        kept = model or (current.model if current is not None else provider_core.DEFAULT_MODEL)
        notes = write_slot(target, key, region=found, model=kept, onboard=False)
        return KimiAdded(
            status=accounts_service.complete_sign_in(target), refreshed=True, notes=notes
        )
    agent = provider_core.host_agent()
    if not accounts_service.install(agent).installed:
        raise accounts_service.not_installed(agent)
    account = core.create_account(agent)
    try:
        notes = write_slot(account, key, region=found, model=model or provider_core.DEFAULT_MODEL)
        status = accounts_service.complete_sign_in(account)
    except BaseException:
        core.discard_account(account)
        raise
    return KimiAdded(status=status, refreshed=False, notes=notes)


def write_slot(
    account: ClaudeAccount, key: str, *, region: str, model: str, onboard: bool = True
) -> tuple[str, ...]:
    """Make ``account`` a Kimi slot, or bring one up to date: the key's file, the marker's
    provider, its settings (everything else in them kept, rlx's hooks among it) with the
    plain claude's permissions merged in, and, for a new slot (``onboard``), its first-run
    answers. The key first: a slot whose marker says Kimi always has its key. What could not
    be done beside it, in words (the permissions not merged: the slot is made all the same)."""
    record = provider_core.marker_record(region, model)
    key_path = account.config_dir / record["key_file"]
    provider_core.write_key(key_path, key)
    provider_core.update_marker(account, lambda data: _record(data, record), load=_json_object)
    provider = provider_core.provider_of(account)
    if provider is None:  # just written: only a marker that cannot be read again
        raise KimiError(f"slot {account.slot}'s marker could not be read back after writing")
    settings = sharing.settings_path(account)
    if settings.is_symlink():
        settings.unlink()  # never write the key helper through a link into another file
    merged = provider_core.apply_settings(_json_object(settings), provider)
    atomic.write_replacing(settings, provider_core.dump(merged), keep_mode=False)
    notes = _merge_plain_permissions(account)
    if onboard:
        first = core.claude_json_path(account)
        answers = {**_json_object(first), **ONBOARDED}
        atomic.write_replacing(first, json.dumps(answers, indent=2) + "\n", owner_only=True)
    return notes


def _merge_plain_permissions(account: ClaudeAccount) -> tuple[str, ...]:
    """The plain claude's permissions merged into ``account``'s settings.json; nothing to
    say when it has none to give (no settings.json), a note when its file cannot be read."""
    source = accounts_service.settings_source()
    if not source.is_file():
        return ()
    try:
        sharing.merge_permissions(
            account,
            source,
            own_rules=provider_core.board_rules(),
            retired=provider_core.retired_board_rules(),
        )
    except (sharing.SharingError, OSError) as exc:
        return (
            f"the plain claude's permissions were not merged into it ({exc})"
            + prog.shell_advice(
                f" — fix that, then run: {prog.word()} accounts settings --sync",
                app=f" — fix that, then turn on share settings.json in {APP_SETTINGS}",
            ),
        )
    return ()


def _record(data: dict[str, Any], record: dict[str, str]) -> bool:
    """The marker ``data`` with the provider ``record`` in it: always something to write."""
    data[provider_core.MARKER_FIELD] = record
    return True


def _json_object(path: Any) -> dict[str, Any]:
    try:
        loaded: Any = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise KimiError(f"{path} could not be read ({exc})") from exc
    if not isinstance(loaded, dict):
        raise KimiError(f"{path} holds no JSON object")
    return loaded
