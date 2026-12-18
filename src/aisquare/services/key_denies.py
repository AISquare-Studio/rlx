"""Claude Code's file tools kept off a provider's key on every Claude Code account here.

An Amazon Ergo account's settings deny Claude Code's file tools on its own key file and its
bridge's folder (``claude_provider.ERGO_DENIED``). A session on another account reads that
account's settings instead, so the same rules go into every other one's ``settings.json`` too,
the plain claude's among them: :func:`keep_denied`, at an add and a re-key
(``provider_slots.write_slot``) and at every launch of Claude Code through rlx
(``account_provider.on_provider``), which is how an account made before has them.
:func:`take_denies_back` takes exactly those out again when the account they guard is removed, and
when an uninstall deletes rlx's home with its keys.

Nothing is read or written where no account has a key file to guard (Kimi Code's row denies
none), nothing is written where the rules are there, and everything else in a file is kept. A
managed account's link is never written through, but one to the plain claude's file is covered
by it; the plain claude's own link is the person's arrangement, written through as rlx's hooks
are (``agents.write_settings_text``).
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from aisquare.core import agents
from aisquare.core import claude_accounts as core
from aisquare.core import claude_sharing as sharing
from aisquare.core.agent_adapters import claude_provider
from aisquare.models import ClaudeAccount

Settings = dict[str, Any]


@dataclass(frozen=True)
class Kept:
    """What :func:`keep_denied` did."""

    written: tuple[ClaudeAccount, ...] = ()
    """The accounts whose settings gained a rule now."""
    left: tuple[tuple[ClaudeAccount, str], ...] = ()
    """Those that could not be given one, each with why."""


def keep_denied() -> Kept:
    """Make sure every Claude Code account's settings deny the file tools on every key file
    there is to guard (:func:`_guarding`), idempotently."""
    rules = _guarding(core.managed_accounts())
    if not rules:
        return Kept()
    return _every_account_edited(
        lambda settings: claude_provider.with_denied(settings, rules), asked=rules
    )


def take_denies_back(rules: Sequence[str]) -> Kept:
    """Take ``rules`` (:func:`rules_for` an account now removed), and no other, out of every
    Claude Code account's settings."""
    gone = set(rules)
    return _every_account_edited(lambda settings: _deny_without(settings, gone)) if gone else Kept()


def rules_for(account: ClaudeAccount) -> list[str]:
    """The file-tool rules that guard ``account``'s key, none for an account with none."""
    provider = claude_provider.provider_of(account)
    return claude_provider.file_rules(provider) if provider is not None else []


def all_rules() -> list[str]:
    """The rules that guard every key there is now: what an uninstall takes back."""
    return _guarding(core.managed_accounts())


def added_note(kept: Kept, *, but: ClaudeAccount) -> list[str]:
    """What an add or a re-key of ``but`` says: where else the rules went, and where they
    could not go."""
    return [*_written_note(kept, but=but), *(_left_note(each, why) for each, why in kept.left)]


def launch_notes(config_dir: str | None) -> list[str]:
    """:func:`keep_denied` at a launch of Claude Code on ``config_dir`` (its home variable's
    value, ``None`` for the plain claude's): what was written, once, and why the account it
    runs on could not be, at each launch until that is fixed. Another account's is said at
    its own launch. Never stops a launch."""
    kept = keep_denied()
    home = Path(config_dir).expanduser() if config_dir else core.default_account().config_dir
    on = os.path.realpath(home)
    return [
        *_written_note(kept),
        *(
            _left_note(each, why)
            for each, why in kept.left
            if os.path.realpath(each.config_dir) == on
        ),
    ]


def _guarding(accounts: Sequence[ClaudeAccount]) -> list[str]:
    return list(dict.fromkeys(rule for account in accounts for rule in rules_for(account)))


def _every_account_edited(
    deny_edit: Callable[[Settings], Settings], *, asked: Sequence[str] = ()
) -> Kept:
    """``deny_edit`` made to every account's settings; ``asked``, the rules each must deny after."""
    written: list[ClaudeAccount] = []
    left: list[tuple[ClaudeAccount, str]] = []
    plain = core.default_account()
    for account in (plain, *core.managed_accounts()):
        try:
            if _settings_edited(account, sharing.settings_path(plain), deny_edit, asked):
                written.append(account)
        except (agents.AgentSettingsError, sharing.SharingError, UnicodeError) as exc:
            left.append((account, str(exc)))
        except OSError as exc:
            left.append((account, exc.strerror or str(exc)))
    return Kept(tuple(written), tuple(left))


def _settings_edited(
    account: ClaudeAccount,
    shared: Path,
    deny_edit: Callable[[Settings], Settings],
    asked: Sequence[str],
) -> bool:
    """``deny_edit`` made to ``account``'s settings.json, and whether that wrote it."""
    path = sharing.settings_path(account)
    if not os.path.isdir(account.config_dir):
        return False  # no Claude Code has run there: no folder is made for it
    if account.managed and path.is_symlink():
        if sharing.settings_state(account, shared) == "shared":
            return False  # the plain claude's file, written as its own
        raise sharing.SharingError("it is a link, not a file of its own")
    settings = agents.settings_for_write(path)
    changed = deny_edit(settings)
    if not set(asked) <= set(_denied(changed)):
        raise sharing.SharingError("its permissions are not a list of rules Claude Code reads")
    if changed == settings:
        return False
    agents.write_settings_text(path, json.dumps(changed, indent=2, ensure_ascii=False) + "\n")
    return True


def _denied(settings: Mapping[str, Any]) -> list[str]:
    permissions = settings.get("permissions")
    deny = permissions.get("deny") if isinstance(permissions, dict) else None
    return [rule for rule in deny if isinstance(rule, str)] if isinstance(deny, list) else []


def _deny_without(settings: Settings, gone: set[str]) -> Settings:
    """``settings`` with the rules in ``gone`` out of its deny list, and the list and the
    ``permissions`` left empty by that out with them."""
    if not gone & set(_denied(settings)):
        return settings
    permissions = dict(settings["permissions"])
    permissions["deny"] = [
        rule for rule in permissions["deny"] if not (isinstance(rule, str) and rule in gone)
    ]
    if not permissions["deny"]:
        del permissions["deny"]
    if permissions:
        return {**settings, "permissions": permissions}
    return {name: value for name, value in settings.items() if name != "permissions"}


def _written_note(kept: Kept, *, but: ClaudeAccount | None = None) -> list[str]:
    names = [core.label(each) for each in kept.written if but is None or each.slot != but.slot]
    if not names:
        return []
    where = " and ".join(filter(None, (", ".join(names[:-1]), names[-1])))
    return [f"Claude Code's file tools now stay off your {_LABEL} key on {where} too"]


def _left_note(account: ClaudeAccount, why: str) -> str:
    return (
        f"{core.label(account)}'s settings.json could not be given the rule that keeps Claude "
        f"Code's file tools off your {_LABEL} key ({why})"
    )


_LABEL = claude_provider.ERGO_LABEL
