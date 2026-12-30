"""What an opencode agent may do, as opencode's own ordered rules.

opencode has no sandbox and no reviewer of its own: a permission intent is a list of rules
(``action``, ``resource``, ``effect``), the last match winning, on the agent the launch runs as.
An intent has no flag, so a spawn carries it to the window's launch by :data:`INTENT_ENV`, which
the launch reads and takes out again.
"""

from __future__ import annotations

import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from aisquare.core import harness, paths, selfcli
from aisquare.core.agent_adapters import opencode_asks
from aisquare.core.agent_adapters.types import PermissionIntent

INTENT_ENV = "AISQUARE_OPENCODE_PERMISSION"
Rule = dict[str, str]


def _rule(action: str, effect: str) -> Rule:
    return {"action": action, "resource": "*", "effect": effect}


_DRIVES = (
    "opencode_api",
    "opencode_session_*",
    "opencode_artifact_*",
    "artifact_publish",
    "automation_*",
    "machine_*",
    "browser",
    "handoff",
    "cd",
)
ALWAYS: tuple[Rule, ...] = tuple(_rule(action, "deny") for action in _DRIVES)
"""Every rlx agent's: it does not drive opencode itself (its sessions, what it runs by the clock,
other machines, its browser, pages it publishes), and is offered no tool that does."""
TOOLS = (
    *("read", "glob", "grep", "edit", "write", "patch", "shell", "execute", "todowrite"),
    *("skill", "subagent", "structured_output", "cancel", "question", "websearch", "webfetch"),
    *("generate_image", "generate_video", "classify", "opencode_models"),
    *("opencode_list_mcp_events", "opencode_list_mcp_resources", "opencode_read_mcp_resource"),
)
"""The tools of opencode's own an rlx agent may use, by the names 2.7.0 gives them
(``core/src/tool/plugin``). Any other is refused, one a later opencode brings too, until it is
named here."""
_ASKED = ("edit", "shell", "external_directory")
"""What an ``ask`` intent puts to a person: a changed file, a command, a path outside the
project."""


def rules(intent: PermissionIntent) -> list[Rule]:
    """``intent`` as rules, the ones that refuse last."""
    found = [_rule("*", "allow")]
    if intent.approvals != "never":
        found += [_rule(action, "ask") for action in _ASKED]
    if intent.write == "read_only":
        found.append(_rule("edit", "deny"))
    return [*found, *(dict(rule) for rule in ALWAYS)]


def closed(folder: Path) -> list[Rule]:
    """An agent's tools stay out of ``folder``, by either of its names where a link leads to it:
    nothing there is its work, and its launch's messages lie there."""
    names = dict.fromkeys((str(folder), str(folder.resolve())))
    return [
        {"action": action, "resource": resource, "effect": "deny"}
        for name in names
        for action, resource in (
            ("external_directory", f"{name}*"),
            ("read", f"{name}*"),
            ("edit", f"{name}*"),
            ("shell", f"*{name}*"),
        )
    ]


def limits(intent: PermissionIntent) -> list[Rule]:
    """What of ``intent`` holds for whichever agent works under the launch: opencode's own, a
    subagent, or one a project brings, after that agent's own rules. Without the leave to do
    everything, which would open what an agent such as ``explore`` is refused. Where nobody is
    asked, nor is a subagent, which opencode has ask before it reads a ``.env``."""
    nobody = [_rule("read", "allow")] if intent.approvals == "never" else []
    return [*nobody, *rules(intent)[1:]]


def default_intent(role: str) -> PermissionIntent:
    """Nobody is asked, as nobody may be watching: a reviewer reads, any other role works in its
    project."""
    reviewer = harness.base_role(role) == "reviewer"
    return PermissionIntent("read_only" if reviewer else "workspace", "never")


def guard(intent: PermissionIntent, *, shut: Sequence[Path] = ()) -> dict[str, Any]:
    """What no list of rules can say, for ``opencode_plugin/guard.js``: the tools of opencode's
    own that are open, the check of every command, whether a person is asked, and, where files
    are changed in the project alone, the folders besides it that are the agent's: the temporary
    ones, and rlx's own of its projects, where a manager writes its contracts. ``shut``, what
    :func:`closed` names: its rules compare a path as written, and a link has another."""
    alone = intent.write == "workspace" and intent.approvals == "never"
    folders = [Path(tempfile.gettempdir()), Path("/tmp"), paths.projects_dir()]
    named = dict.fromkeys(str(name) for each in folders for name in (each, each.resolve()))
    return {
        "tools": list(TOOLS),
        "check": selfcli.argv_for(["hook", opencode_asks.HOOK]),
        "asks": intent.approvals != "never",
        "within": list(named) if alone else None,
        "shut": [str(each) for each in shut],
    }


def named(intent: PermissionIntent) -> str:
    """What the Spawn dialog's Permission field calls ``intent``."""
    asks = "Never Ask" if intent.approvals == "never" else "Ask"
    where = {"read_only": "Read-only, ", "workspace": "Project only, ", "full": ""}[intent.write]
    return f"{where}{asks}"


def carried(env: Mapping[str, str], role: str) -> PermissionIntent:
    """The intent a spawn carried in ``env``, else the role's own."""
    value = env.get(INTENT_ENV, "")
    return PermissionIntent.parse(value) if value else default_intent(role)
