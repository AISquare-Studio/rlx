"""Provider-backed Claude Code accounts: add one from another provider's key, or refresh its key.

A provider-backed slot is a managed Claude Code slot (``core.claude_accounts``) whose model
provider is another than Anthropic (``core.agent_adapters.claude_provider``'s table: Kimi Code,
Amazon Ergo). Adding one takes no sign-in session: the key is checked with the provider first
(each provider's own module: ``services.kimi_slots``, ``services.ergo_slots``), and only a key
the provider takes makes a slot. Then, in the new slot alone (:func:`write_slot`):

- the marker records the provider (its name, region, base URL, model, the key's file);
- the key goes into a 0600 file beside it, and nowhere else;
- ``settings.json`` carries the provider's Claude Code configuration and an ``apiKeyHelper``:
  for Kimi one that reads the key file, so the key is in no settings file; for a bridged
  provider (Ergo) the bridge's, which hands Claude Code the bridge's local token, its base URL
  the bridge's loopback one (``services.provider_bridge``);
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

Anything that fails after the slot was made takes the slot away again (:func:`make`): a
refused key, or a write that failed, leaves no slot behind.

Re-adding (``accounts add --kimi`` / ``--ergo`` while one such slot exists) or naming a slot
refreshes that slot's key, and its region or model when given, in place (:func:`target`): the
same number, the same hooks, the same transcripts.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from aisquare.core import atomic, regular_files
from aisquare.core import claude_accounts as core
from aisquare.core import claude_sharing as sharing
from aisquare.core import program as prog
from aisquare.core.agent_adapters import claude_provider as provider_core
from aisquare.core.places import APP_SETTINGS
from aisquare.models import ClaudeAccount, ClaudeAccountStatus
from aisquare.services import claude_accounts as accounts_service

ONBOARDED: Mapping[str, Any] = {"hasCompletedOnboarding": True}
"""What a provider-backed slot's first ``.claude.json`` says: onboarding done, so Claude Code
opens at its prompt. Measured with Claude Code 2.1.335 (2026-12-03) in a scratch config dir:
without it the first session opens on the theme picker; with it and the key helper, straight at
the prompt (no API-key or login question). Folder trust is asked as on any slot, and shared to
it as to any slot (``core.claude_sharing``)."""


class ProviderError(accounts_service.AccountsError):
    """Why a provider-backed account was not added or refreshed, in words for the terminal."""


class KeyRejected(ProviderError):
    """The provider answered that the key is not one it takes."""


class PlanRefused(ProviderError):
    """The provider took the key and will not serve its account (Kimi: a plan, or a seat in a
    Kimi Business workspace, without Kimi Code): a new key on the same plan fails alike."""


class Unreachable(ProviderError):
    """The provider could not be asked: the network, TLS or the provider itself failed."""


class Done(str):
    """A note of an add's that says what it did, not what it could not: shown as news, without
    the warning's mark."""


@dataclass(frozen=True)
class Added:
    """What an add did: the slot's status, whether it was an existing slot refreshed, and
    what could not be done beside it (the plain claude's permissions not merged in), then
    what was (:class:`Done`)."""

    status: ClaudeAccountStatus
    refreshed: bool
    notes: tuple[str, ...] = ()


def clean_key(raw: str, *, source: str) -> str:
    """The key as typed or read: one token, whitespace around it dropped. :class:`ProviderError`
    for an empty one, or one with whitespace or control characters inside: nothing to send.
    ``source`` is where a person makes the key (``Provider.key_source``)."""
    key = raw.strip()
    flaw = provider_core.key_flaw(key)  # THE rule, the one the key's reader applies too
    if flaw == "empty":
        raise ProviderError(f"no key was given — paste the key from {source}")
    if flaw == "split":
        raise ProviderError(
            "that is not one key: it has spaces, line breaks or control characters inside"
        )
    if flaw == "not_ascii":
        # A key is ASCII; a pasted one cut short ends in '…'. Said here, not by the HTTP
        # layer, which cannot put it in a header and read as a network failure.
        raise ProviderError(
            "that is not a whole key: it has a character no key has (a '…' where it was "
            f"cut short?) — copy it again from {source}"
        )
    return key


def provider_accounts(name: str) -> list[ClaudeAccount]:
    """Every slot of provider ``name``, lowest first."""
    found: list[ClaudeAccount] = []
    for account in core.managed_accounts():
        provider = provider_core.provider_of(account)
        if provider is not None and provider.name == name:
            found.append(account)
    return found


def target(name: str, slot: str | None, *, new: bool) -> ClaudeAccount | None:
    """The slot of provider ``name`` an add refreshes in place, or ``None`` for a new one: the
    slot named, else the one such slot there is (re-adding replaces its key). Two or more and
    none named is refused: which one is the human's to say."""
    spec = provider_core.PROVIDERS[name]
    if slot is not None:
        account = accounts_service.resolve(slot)
        provider = provider_core.provider_of(account)
        if provider is None or provider.name != name:
            said = (
                f"slot {account.slot} is not {_article(spec.short)} account — its key cannot be "
                "replaced"
            )
            if name != provider_core.KIMI:  # rlx adds no new one of Kimi's (0.10.8)
                said += f"; add {_article(spec.short)} account without --slot"
            raise ProviderError(said)
        return account
    if new:
        return None
    existing = provider_accounts(name)
    if len(existing) > 1:
        slots = ", ".join(str(a.slot) for a in existing)
        raise ProviderError(
            f"there are several {spec.short} accounts (slots {slots}) — name the one whose key "
            "this replaces with --slot, or add another with --new"
        )
    return existing[0] if existing else None


def _article(word: str) -> str:
    return f"an {word}" if word[:1].lower() in "aeiou" else f"a {word}"


def make(
    refreshing: ClaudeAccount | None, write: Callable[[ClaudeAccount, bool], tuple[str, ...]]
) -> Added:
    """Write a checked key into ``refreshing`` in place, or into a new slot: ``write(account,
    onboard)`` makes ``account`` the provider's slot (:func:`write_slot`), ``onboard`` for a
    new one. A new slot that fails to be written, or whose sign-in cannot be completed, is
    taken away again. Called only once the provider has taken the key."""
    if refreshing is not None:
        notes = write(refreshing, False)
        return Added(
            status=accounts_service.complete_sign_in(refreshing), refreshed=True, notes=notes
        )
    agent = provider_core.host_agent()
    if not accounts_service.install(agent).installed:
        raise accounts_service.not_installed(agent)
    account = core.create_account(agent)
    try:
        notes = write(account, True)
        status = accounts_service.complete_sign_in(account)
    except BaseException:
        _forget_provider(account)
        core.discard_account(account)
        raise
    return Added(status=status, refreshed=False, notes=notes)


def _forget_provider(account: ClaudeAccount) -> None:
    """What a new slot that failed holds of its provider, let go before the slot is discarded:
    its bridge stopped and forgotten (a bridged provider's: Ergo's), then its key file deleted,
    and the rules that guarded it taken out of the other accounts (``services.key_denies``).
    The discard's ``rmtree`` ignores errors, so on Windows a file the bridge still held open
    could have kept the folder, the key in it (EG2 review, nit 13). Best effort, whatever goes
    wrong here: the key file is still deleted when the bridge's forget fails, the slot is still
    discarded after, and the add's own error is what is raised (round 2, nit 3: an error forget
    raised past ``OSError`` skipped the discard and left the new slot's key file)."""
    try:
        found = provider_core.provider_of(account)
    except Exception:  # an unreadable marker: the discard's rmtree takes the folder as it is
        return
    if found is None:  # no marker yet: nothing of a provider was written
        return
    if found.spec.bridged:
        from aisquare.services import provider_bridge

        with contextlib.suppress(Exception):
            provider_bridge.forget(account)
    with contextlib.suppress(Exception):
        provider_core.forget_key(account)
    with contextlib.suppress(Exception):  # the rules other accounts were given for that key
        from aisquare.services import key_denies

        key_denies.take_denies_back(key_denies.guard_of(account))


def write_slot(
    account: ClaudeAccount,
    key: str,
    *,
    provider: str,
    region: str,
    model: str,
    onboard: bool = True,
) -> tuple[str, ...]:
    """Make ``account`` a slot of ``provider``, or bring one up to date: the key's file, the
    marker's provider, its settings (everything else in them kept, rlx's hooks among it) with
    the plain claude's permissions merged in, and, for a new slot (``onboard``), its first-run
    answers. The key first: a slot whose marker names a provider always has its key. A bridged
    provider's settings are its running bridge's (``services.provider_bridge.bridge_settings``;
    ``provider_bridge.BridgeDown`` when it would not start). Then every account here keeps
    Claude Code's file tools off each key there is to guard (``services.key_denies``). What was
    done on other accounts, and what could not be done beside it, in words (the permissions not
    merged: the slot is made all the same)."""
    record = provider_core.marker_record(region, model, provider=provider)
    key_path = account.config_dir / record["key_file"]
    provider_core.write_key(key_path, key)
    provider_core.update_marker(account, lambda data: _record(data, record), load=json_object)
    found = provider_core.provider_of(account)
    if found is None:  # just written: only a marker that cannot be read again
        raise ProviderError(f"slot {account.slot}'s marker could not be read back after writing")
    bridge: dict[str, Any] | None = None
    if found.spec.bridged:
        from aisquare.services import provider_bridge

        bridge = provider_bridge.bridge_settings(account, found)
    settings = sharing.settings_path(account)
    if settings.is_symlink():
        settings.unlink()  # never write the key helper through a link into another file
    merged = provider_core.apply_settings(json_object(settings), found, bridge=bridge)
    atomic.write_replacing(settings, provider_core.dump(merged), keep_mode=False)
    from aisquare.services import key_denies

    kept = key_denies.keep_denied()
    notes = (
        *_merge_plain_permissions(account),
        *key_denies.left_notes(kept),
        *(Done(line) for line in key_denies.written_note(kept, but=account)),
    )
    if onboard:
        first = core.claude_json_path(account)
        answers = {**json_object(first), **ONBOARDED}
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


def json_object(path: Any) -> dict[str, Any]:
    """The JSON object at ``path``, ``{}`` when there is no file; :class:`ProviderError` for
    one that cannot be read or holds no object."""
    try:
        loaded: Any = json.loads(regular_files.read_regular(path).decode("utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError) as exc:  # nested past Python's depth
        raise ProviderError(f"{path} could not be read ({exc})") from exc
    if not isinstance(loaded, dict):
        raise ProviderError(f"{path} holds no JSON object")
    return loaded
