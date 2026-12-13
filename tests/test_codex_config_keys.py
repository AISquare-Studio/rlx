"""CX2: every ``-c`` key rlx passes Codex is one Codex's ``-c`` still takes, and the set is pinned.

From 0.175.0 (openai/codex#65357) Codex's ``-c``/``--config`` is deprecated and takes only a
frozen list of legacy keys (``tests/codex_config_keys.py``: :data:`LEGACY_FIELDS`, copied from
0.177.4). A key off it stops Codex before it starts, and every setting rlx gives a Codex launch
is a ``-c`` pair. Here, without Codex: each place in the Codex adapter that passes one is found
in the source and asked what it passes, each key is walked through that list as Codex walks it,
and the whole set is pinned, so a key rlx starts passing fails at once and is checked against
Codex's list before it ships. ``tests/test_codex_native.py`` hands the same pairs to the real
Codex on every CI leg.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import aisquare
from tests.codex_config_keys import (
    LEGACY_FIELDS_SOURCE,
    LEGACY_FIELDS_VERSION,
    codex_home,
    emitted,
    legacy_keys,
)

#: The Codex adapter's modules: the one place rlx spells Codex's arguments.
ADAPTERS = Path(aisquare.__file__).parent / "core" / "agent_adapters"

#: Every key rlx passes Codex as ``-c``, as Codex's list names it (``*`` for a map's key: an
#: MCP server's name, the permission profile's, a path). Each is on :data:`LEGACY_FIELDS` of
#: Codex 0.177.4.
PASSED = frozenset(
    {
        "agents.enabled",
        "approvals_reviewer",
        "check_for_update_on_startup",
        "default_permissions",
        "developer_instructions",
        "features.hooks",
        "mcp_servers.*.args",
        "mcp_servers.*.command",
        "mcp_servers.*.default_tools_approval_mode",
        "mcp_servers.*.enabled",
        "mcp_servers.*.env.*",
        "mcp_servers.*.env_vars",
        "mcp_servers.*.required",
        "model_reasoning_effort",
        "notice.hide_rate_limit_model_nudge",
        "otel.exporter.otlp-http.endpoint",
        "otel.exporter.otlp-http.protocol",
        "otel.log_user_prompt",
        "permissions.*.extends",
        "permissions.*.filesystem.*",
        "shell_environment_policy.exclude",
        "web_search",
    }
)


@pytest.fixture
def passed(tmp_path: Path) -> dict[str, list[str]]:
    """What each place passes, for a launch in a workspace with a scratch Codex home."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    return emitted(codex_home(tmp_path), workspace, tmp_path)


def _owner(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> str:
    """Where ``node`` sits: its enclosing classes and functions, or the module-level name it
    is assigned to."""
    names: list[str] = []
    target = "<module>"
    at = node
    while at in parents:
        at = parents[at]
        if isinstance(at, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.append(at.name)
        elif isinstance(at, ast.Assign | ast.AnnAssign) and target == "<module>":
            assigned = at.targets[0] if isinstance(at, ast.Assign) else at.target
            if isinstance(assigned, ast.Name):
                target = assigned.id
    return ".".join(reversed(names)) or target


def _sites() -> dict[str, list[int]]:
    """Each place in the Codex adapter's modules that spells a ``-c``/``--config`` pair: a
    list or tuple holding the flag and, after it, anything but another option. The lines of
    each, by ``<module>.<owner>``."""
    found: dict[str, list[int]] = {}
    for module in sorted(ADAPTERS.glob("codex*.py")):
        tree = ast.parse(module.read_text(encoding="utf-8"))
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        for node in ast.walk(tree):
            if not isinstance(node, ast.List | ast.Tuple):
                continue
            for flag, value in zip(node.elts, node.elts[1:], strict=False):
                if not (isinstance(flag, ast.Constant) and flag.value in ("-c", "--config")):
                    continue
                if isinstance(value, ast.Constant) and str(value.value).startswith("-"):
                    continue  # an option list (``value_options``, ``_EMBEDDED``), no pair
                site = f"{module.stem}.{_owner(node, parents)}"
                found.setdefault(site, []).append(node.lineno)
    return found


def test_every_place_the_codex_adapter_passes_a_config_key_is_asked(
    passed: dict[str, list[str]],
) -> None:
    found = _sites()
    unasked = {site: lines for site, lines in found.items() if site not in passed}
    assert not unasked, (
        f"these pass Codex a -c pair that tests/codex_config_keys.py's emitted() does not ask "
        f"for, so no test checks its keys against Codex's list: {unasked}"
    )
    assert set(passed) <= set(found), set(passed) - set(found)


def test_every_config_key_rlx_passes_codex_is_on_its_legacy_list(
    passed: dict[str, list[str]],
) -> None:
    refused = []
    for site, values in passed.items():
        for value in values:
            try:
                legacy_keys(value)
            except ValueError as error:
                refused.append(f"{site} passes -c {value.partition('=')[0]}: {error}")
    assert not refused, (
        f"Codex {LEGACY_FIELDS_VERSION} refuses to start with these (its -c takes only "
        f"{LEGACY_FIELDS_SOURCE}): " + "; ".join(refused)
    )


def test_the_config_keys_rlx_passes_codex_are_pinned(passed: dict[str, list[str]]) -> None:
    keys = {key for values in passed.values() for value in values for key in legacy_keys(value)}
    assert keys == PASSED, (
        f"new: {sorted(keys - PASSED)}, gone: {sorted(PASSED - keys)}. A key rlx passes Codex "
        f"as -c must be on the list its -c still takes ({LEGACY_FIELDS_SOURCE}), or Codex from "
        "0.175.0 refuses to start: check it there, then pin it in PASSED"
    )


def test_every_place_passes_codex_a_key_but_the_settings_layer_which_has_none_today(
    passed: dict[str, list[str]],
) -> None:
    """Each place's harvest is not empty, so a call that stops passing anything (a changed
    signature, a skipped branch) is seen; Codex's launch slots answer no settings today."""
    empty = {site for site, values in passed.items() if not values}
    assert empty == {"codex.CodexAdapter.settings_layer"}, empty


def test_the_walk_takes_and_refuses_what_codex_does() -> None:
    """:func:`legacy_keys` against the cases of Codex 0.177.4's own tests
    (``config_override.rs``) and its unknown-field message, word for word."""
    with pytest.raises(ValueError, match="unknown configuration field `future_setting` for -c"):
        legacy_keys("future_setting=1")
    with pytest.raises(ValueError, match=r"field `mcp_servers\.\*\.nonesuch` for"):
        legacy_keys("mcp_servers.x.nonesuch=1")
    with pytest.raises(ValueError, match=r"field `mcp_servers\.\*\.nonesuch` for"):
        legacy_keys('mcp_servers.x={command = "c", nonesuch = 1}')
    assert legacy_keys('mcp_servers.x.env={K = "v"}') == {"mcp_servers.*.env.*"}
    assert legacy_keys('permissions.p.filesystem={"/a" = "read"}') == {"permissions.*.filesystem.*"}
    assert legacy_keys("model=gpt-6.3-astra") == {"model"}
