"""rlx's opencode plugin run in node, for what needs no opencode: each test gives the program
that plays opencode's side."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.agent_adapters import opencode_copy

NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="needs node, which runs the plugin's code")


def in_node(program: str, part: str, given: Any, *, cwd: Path | None = None) -> Any:
    """What ``program`` prints, as JSON. Its first argument is the address of ``part``, a file of
    the plugin's; its second, ``given``."""
    assert NODE is not None
    with tempfile.TemporaryDirectory() as made:
        plugin = Path(made) / "plugin"
        shutil.copytree(opencode_copy.PLUGIN, plugin)
        # A node before 20.19 takes a bare `.js` for the older kind of module.
        (plugin / "package.json").write_text('{"type": "module"}', encoding="utf-8")
        address = (plugin / part).as_uri()
        done = subprocess.run(
            [NODE, "--input-type=module", "-e", program, address, json.dumps(given)],
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
            check=False,
        )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)
