"""rlx's opencode plugin run in node, for what needs no opencode: each test gives the program
that plays opencode's side."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import warnings
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.agent_adapters import opencode_copy

NODE = shutil.which("node")
LIMIT_S = 60
THROUGH = "[the program is through]"
"""What node writes as it begins its own end: once nothing is left open, or at `process.exit`."""
_SAYS_SO = f"""
import {{ writeSync as saysSo }} from "node:fs"
process.on("exit", () => saysSo(2, {json.dumps(THROUGH)}))
"""
needs_node = pytest.mark.skipif(NODE is None, reason="needs node, which runs the plugin's code")


def in_node(program: str, part: str, given: Any, *, cwd: Path | None = None) -> Any:
    """What ``program`` prints as it ends, as JSON. Its first argument is the address of ``part``, a
    file of the plugin's; its second, ``given``.

    Now and then node does not get out of its own end (nodejs/node#54918): the answer of a program
    that is through counts once :data:`LIMIT_S` are over too, with a warning. One that something
    keeps open is not, and fails with what it did print."""
    assert NODE is not None
    with tempfile.TemporaryDirectory() as made:
        plugin = Path(made) / "plugin"
        shutil.copytree(opencode_copy.PLUGIN, plugin)
        # A node before 20.19 takes a bare `.js` for the older kind of module.
        (plugin / "package.json").write_text('{"type": "module"}', encoding="utf-8")
        address = (plugin / part).as_uri()
        with subprocess.Popen(
            [NODE, "--input-type=module", "-e", _SAYS_SO + program, address, json.dumps(given)],
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        ) as node:
            try:
                printed, errors = node.communicate(timeout=LIMIT_S)
            except subprocess.TimeoutExpired:
                node.kill()
                printed, errors = node.communicate(timeout=10)
                late = f"node had not ended after {LIMIT_S} s"
                if THROUGH not in errors:
                    pytest.fail(f"{late}, and had printed {printed!r} and {errors!r}")
                warnings.warn(f"{late}, but its program was through", stacklevel=2)
                return json.loads(printed)
    assert node.returncode == 0, errors
    return json.loads(printed)
