"""One answer of opencode's without a window: ``opencode run``, for ``AgentAdapter.headless_call``.

The source it reads is nobody's to trust, so it is offered no tool, no server and no plugin but
rlx's, which removes the session when the run ends (``opencode_plugin/once.js``). opencode has no
flag for the shape of an answer: the schema stands in its agent's instructions, and whoever asked
checks what came.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from aisquare.core.agent_adapters import (
    opencode_copy,
    opencode_launch,
    opencode_start,
    opencode_trust,
)
from aisquare.core.agent_adapters.types import AgentStart

COMMAND = "run"
ANSWERER = "rlx-answer"
SCHEMA_FLAG = "--answer-schema"
"""rlx's own, taken out by :func:`finish`: the file the answer's shape is in."""
_REFUSED = {"action": "*", "resource": "*", "effect": "deny"}
_FENCED = re.compile(r"\A\s*```(?:json)?\s*\n(.*?)\n\s*```\s*\Z", re.DOTALL)


def call(schema: Path, model: str | None) -> list[str]:
    return [COMMAND, *(["--model", model] if model else []), SCHEMA_FLAG, str(schema)]


def finish(argv: Sequence[str], env: dict[str, str], *, home: Path) -> AgentStart:
    """How :func:`call`'s arguments are started, ``env`` given its variables. ``ValueError`` for
    one whose schema cannot be read."""
    schema, words = opencode_launch.taken(argv[2:], SCHEMA_FLAG)
    try:
        shape = Path(schema or "").read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"the answer's schema cannot be read ({exc.strerror or exc})") from exc
    started = opencode_trust.started(home, home)
    plugin = opencode_copy.hold(home)
    opencode_launch.prepare_home(home, started)
    env.update(opencode_launch.environment(settings(shape, home, plugin), home))
    env.update(opencode_trust.OFF)  # it answers about no project
    # A title given asks the model for none; archived, the session is in no list meanwhile.
    flags = ["--standalone", "--archived", "--format", "json", "--title", "rlx"]
    line = [COMMAND, *flags, "--agent", ANSWERER, *words]
    return opencode_start.command(argv[0], line, folder=opencode_start.own_folder(home))


def settings(shape: str, home: Path, plugin: Path) -> dict[str, Any]:
    return {
        **opencode_launch.HELD,
        "update": "disable",
        "share": "disabled",
        "permissions": [_REFUSED],
        "agents": {
            ANSWERER: {
                "disabled": False,
                "mode": "primary",
                "permissions": [_REFUSED],
                "system": (
                    "Answer with one JSON value and nothing else: no words before or after it, "
                    f"no code fence. It fits this JSON Schema:\n{shape}"
                ),
            }
        },
        "mcp": {
            "servers": {
                name: dict(opencode_launch.NO_SERVER)
                for name in (*opencode_launch.own_servers(home), opencode_launch.SERVER)
            }
        },
        "plugins": [{"package": str(plugin), "options": {"once": True}}],
    }


def answer(stdout: str) -> object | None:
    """The JSON the run answered with, or ``None``: an error, or words that are none."""
    said: dict[str, str] = {}
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "error":
            return None
        part = event.get("part")
        if event.get("type") == "text" and isinstance(part, dict):
            said[str(part.get("id"))] = str(part.get("text") or "")
    text = "".join(said.values())
    fenced = _FENCED.match(text)
    try:
        found: object = json.loads(fenced.group(1) if fenced else text)
    except (ValueError, RecursionError):
        return None
    return found
