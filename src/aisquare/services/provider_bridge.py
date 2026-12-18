"""An Amazon Ergo slot's side of rlx's own Bedrock bridge (``services.bedrock_bridge``).

Bedrock serves no Anthropic Messages API for Ergo, so an Ergo slot's Claude Code talks to a
local bridge rlx runs, one per slot, on loopback, which translates each request into Bedrock's
Converse API and signs it with the slot's Bedrock API key. The bridge is its own module's; this
one is every call the provider side makes of it, so none is made twice or worded twice:

- :func:`ensure` makes sure the slot's bridge runs and writes what it says into the slot's
  ``settings.json`` (its loopback ``ANTHROPIC_BASE_URL`` and its key helper, which hands Claude
  Code the bridge's LOCAL token, never the Bedrock key): at every launch onto the slot
  (``services.account_provider.on_provider``) and at the add. A bridge that would not start
  stops the launch with :class:`BridgeDown`, which every launch site already stops on.
- :func:`state` is the doctor's reading of it; :func:`forget` goes with the slot's removal,
  which :func:`bridge_sessions` holds back while Claude Code sessions run on the slot;
  :func:`check_key` asks Bedrock whether a key works before an add makes a slot.

The bridge reads the slot's key file itself, per request; nothing here reads or passes the key
but :func:`check_key`, which is handed the key a person typed, before any slot holds it.
"""

from __future__ import annotations

import importlib
import json
from dataclasses import dataclass
from types import ModuleType
from typing import Any, Final

from aisquare.core.agent_adapters import claude_ergo
from aisquare.core.agent_adapters import claude_provider as provider_core
from aisquare.core.agent_adapters.claude_provider import SlotProvider
from aisquare.models import ClaudeAccount

BRIDGE_MODULE: Final = "aisquare.services.bedrock_bridge"


class BridgeDown(provider_core.ModelRefused):
    """An Ergo slot's bridge that would not start, or a build without one: the launch stops
    before anything starts, as for a model the slot cannot run (every launch site stops on
    ``claude_provider.ModelRefused``). Its words are the bridge's, never the key."""


def bridge() -> ModuleType:
    """The bridge module (``services.bedrock_bridge``), imported when an Ergo slot needs it:
    nothing else of rlx pays for it. :class:`BridgeDown` in a build without one."""
    try:
        return importlib.import_module(BRIDGE_MODULE)
    except ImportError as exc:
        raise BridgeDown(
            f"rlx's Bedrock bridge is not in this build ({type(exc).__name__}): an "
            f"{provider_core.ERGO_LABEL} slot cannot run without it"
        ) from None


def bridge_slot(account: ClaudeAccount, provider: SlotProvider) -> Any:
    """The bridge's record of ``account`` (``BridgeSlot``): its folder, its AWS Region, its
    inference profile and its key file (which the bridge alone reads)."""
    return bridge().BridgeSlot(
        config_dir=account.config_dir,
        region=provider.region,
        profile=provider.model,
        key_path=provider.key_path,
    )


def bridge_settings(account: ClaudeAccount, provider: SlotProvider) -> dict[str, Any]:
    """The slot's bridge, running (``ensure_running``), as its settings must say it
    (``settings_for``: the key helper, and an ``env`` with the bridge's base URL).
    :class:`BridgeDown` when it would not start."""
    module = bridge()
    slot = bridge_slot(account, provider)
    try:
        running = module.ensure_running(slot)
        found = module.settings_for(slot, running)
    except OSError as exc:
        if getattr(exc, "kept", False):  # it runs, kept for its sessions: its words say it all
            raise BridgeDown(f"slot {account.slot}: {exc}") from None
        raise BridgeDown(
            f"slot {account.slot}'s Bedrock bridge did not start ({exc}): its "
            f"{provider_core.ERGO_LABEL} sessions cannot reach Bedrock"
        ) from None
    if not isinstance(found, dict):
        raise BridgeDown(f"slot {account.slot}'s Bedrock bridge gave no settings")
    return found


def ensure(account: ClaudeAccount, provider: SlotProvider) -> bool:
    """Make sure ``account``'s bridge runs and its ``settings.json`` names it: the provider's
    env and the bridge's base URL and key helper set over what the file holds, everything else
    kept (``claude_provider.apply_settings``). Idempotent: written only when it changed (a new
    port, a moved home). Whether it was written. :class:`BridgeDown` when the bridge would not
    start; an ``OSError`` when the file cannot be written, and when it is a link: what it
    points to is not the slot's to write, and unlinking it would drop what it holds, so it is
    refused and left as it is (a re-add, *Replace key*, gives the slot a file of its own)."""
    from aisquare.core import atomic, regular_files
    from aisquare.core import claude_sharing as sharing

    target = sharing.settings_path(account)
    if target.is_symlink():
        raise OSError(
            "it is a link, not a file of the slot's own, and rlx writes no bridge through it: "
            "replacing the slot's key gives it one"
        )
    found = bridge_settings(account, provider)
    try:
        own: Any = json.loads(regular_files.read_regular(target).decode("utf-8"))
    except FileNotFoundError:
        own = {}
    except (ValueError, RecursionError) as exc:  # nested past Python's depth
        raise OSError(f"{target} is not JSON rlx reads ({exc})") from None
    if not isinstance(own, dict):
        raise OSError(f"{target} holds no JSON object")
    try:
        merged = provider_core.apply_settings(own, provider, bridge=found)
    except ValueError as exc:
        raise BridgeDown(f"slot {account.slot}'s Bedrock bridge: {exc}") from None
    if merged == own:
        return False
    atomic.write_replacing(target, provider_core.dump(merged), keep_mode=False)
    return True


def state(account: ClaudeAccount) -> claude_ergo.BridgeState | None:
    """The doctor's reading of ``account``'s bridge (``status``: running, stopped, never or
    unresponsive, and its port), with no request; ``None`` when it cannot be asked (a build
    without the bridge, a status that failed)."""
    try:
        found = bridge().status(account.config_dir)
    except (BridgeDown, OSError):
        return None
    raw_state = getattr(found, "state", None)
    port = getattr(found, "port", None)
    return claude_ergo.BridgeState(
        state=str(raw_state) if raw_state is not None else "unknown",
        port=port if isinstance(port, int) else None,
    )


def bridge_sessions(account: ClaudeAccount) -> int:
    """How many Claude Code sessions run on ``account`` now, by the bridge's own check
    (``running_sessions``: each session's file in the slot, a fleet agent's or not): its
    removal stops the bridge and deletes the key under them. 0 in a build without the bridge,
    where none can reach Bedrock anyway."""
    try:
        return int(bridge().running_sessions(account.config_dir))
    except (BridgeDown, OSError):
        return 0


def forget(account: ClaudeAccount) -> None:
    """Stop ``account``'s bridge and drop what it kept in the slot (its token, state and log;
    never the key file, which ``claude_provider.forget_key`` deletes): before the slot is
    retired. Best effort: a build without the bridge has nothing running to stop."""
    try:
        bridge().forget(account.config_dir)
    except (BridgeDown, OSError):
        return


@dataclass(frozen=True)
class KeyCheck:
    """What Bedrock said of a key at the add: ``ok``, else its HTTP status (``None``: no
    answer) and AWS's own error code and message, the key redacted by the bridge;
    ``key_refused``, whether the bridge read Bedrock refusing the key itself (another key
    fixes it) rather than its IAM user's permissions, ``None`` when it does not say."""

    ok: bool
    status: int | None = None
    code: str | None = None
    message: str | None = None
    key_refused: bool | None = None


def check_key(key: str, region: str, profile: str) -> KeyCheck:
    """Ask Bedrock whether ``key`` works for Ergo's ``profile`` (``global``, ``us``) in
    ``region``, before a slot is made: the bridge's own check (``check_key(key, region,
    profile_id)``: one tiny ConverseStream call on its client, as every turn makes, so a key
    without streaming access is caught too; no bridge running). AWS's code and message come
    back with the key redacted. :class:`BridgeDown` in a build whose bridge has no check."""
    module = bridge()
    checker = getattr(module, "check_key", None)
    if checker is None:
        raise BridgeDown(
            "this build's Bedrock bridge cannot check a key yet: an "
            f"{provider_core.ERGO_LABEL} account cannot be added with it"
        )
    try:
        found = checker(key, region, provider_core.ERGO_PROFILES[profile])
    except OSError as exc:
        return KeyCheck(False, None, type(exc).__name__, str(exc) or None)
    return KeyCheck(
        ok=bool(getattr(found, "ok", False)),
        status=getattr(found, "status", None),
        code=getattr(found, "aws_code", None) or getattr(found, "code", None),
        message=getattr(found, "aws_message", None) or getattr(found, "message", None),
        key_refused=_refused(getattr(found, "key_refused", None)),
    )


def _refused(said: Any) -> bool | None:
    """The bridge's ``KeyCheck.key_refused`` as a bool, ``None`` when it has none."""
    return said if isinstance(said, bool) else None
