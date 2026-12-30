"""What an administrator's opencode settings on this machine keep out (2.7.0).

opencode reads them above every other: a managed-preferences file on macOS, then the system's
own folder. Of their ``policies`` the file that ranks highest has the last word, and the last
line that fits within it (``core/src/config.ts``, ``managed-policy.ts``). An account's own rules
come after all of them, so a machine that denies rlx's plugin starts opencode without it.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from aisquare.core import regular_files
from aisquare.core.agent_adapters.types import HooksSwitch

SYSTEM = {"darwin": Path("/Library/Application Support/opencode"), "linux": Path("/etc/opencode")}
PREFERENCES = Path("/Library/Managed Preferences")
PLIST = "ai.opencode.managed.plist"
PLUGINS = "plugin.use"
_OLD = ("integration.use", "plugin:")  # how a policy named a plugin before `plugin.use`
_PIECE = re.compile(
    r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/|,(?=(?:\s|//[^\n]*|/\*.*?\*/)*[}\]])', re.S
)


def keeps_out(plugin: str, platform: str | None = None) -> HooksSwitch | None:
    """The administrator's policy that denies ``plugin``, a folder's path; ``None`` where none
    does. Read-only; never raises."""
    for path in _files(platform or sys.platform):
        policies = _policies(path)
        found = next((rule for rule in reversed(policies) if _names(rule, plugin)), None)
        if found is not None:
            if found.get("effect") != "deny":
                return None
            return HooksSwitch(f"the policy that denies plugins ({found['resource']})", path)
    return None


def _files(platform: str) -> Iterator[Path]:
    """The administrator's settings files, the one with the last word first."""
    if platform == "darwin":
        plists = (PREFERENCES / user / PLIST for user in (_user(), "") if user is not None)
        yield from [path for path in plists if path.is_file()][:1]
    folder = SYSTEM.get(platform)
    if folder is not None:
        yield from (folder / name for name in ("opencode.jsonc", "opencode.json"))


def _user() -> str | None:
    if sys.platform == "win32":
        return None
    import os
    import pwd

    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        return None


def _policies(path: Path) -> list[dict[str, Any]]:
    try:
        raw = regular_files.read_regular(path)
        held = _plist(raw) if path.suffix == ".plist" else json.loads(_plain(raw.decode()))
    except (OSError, ValueError, RecursionError):
        return []
    rules = held.get("policies") if isinstance(held, dict) else None
    return [rule for rule in rules if isinstance(rule, dict)] if isinstance(rules, list) else []


def _plist(raw: bytes) -> Any:
    import plistlib  # and its XML reader, for the few Macs that have such a file
    from xml.parsers.expat import ExpatError

    try:
        return plistlib.loads(raw)
    except ExpatError as exc:
        raise ValueError(str(exc)) from exc


def _plain(text: str) -> str:
    """JSON with comments and trailing commas, as opencode reads it, as plain JSON."""
    return _PIECE.sub(lambda piece: piece[0] if piece[0].startswith('"') else " ", text)


def _names(rule: dict[str, Any], plugin: str) -> bool:
    action, resource = rule.get("action"), rule.get("resource")
    if not isinstance(resource, str):
        return False
    if action == _OLD[0] and resource.startswith(_OLD[1]):
        action, resource = PLUGINS, resource.removeprefix(_OLD[1])
    pattern = re.escape(resource).replace(r"\*", ".*").replace(r"\?", ".")
    return action == PLUGINS and re.fullmatch(pattern, plugin, re.S) is not None
