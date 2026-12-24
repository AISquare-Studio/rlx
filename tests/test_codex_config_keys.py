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
import itertools
import re
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

import aisquare
from aisquare.core.agent_adapters.codex import TOOL_FEATURES
from tests import codex_config_keys as config_keys
from tests import test_codex_native as native
from tests.codex_config_keys import (
    LEGACY_FIELDS_SOURCE,
    LEGACY_FIELDS_VERSION,
    MADE_UP,
    codex_home,
    config_values,
    emitted,
    features_off,
    legacy_keys,
    refuses_unknown,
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


def _flag(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value in ("-c", "--config")


def _pairs(tree: ast.Module, module: str) -> dict[str, list[ast.expr]]:
    """Each place in ``tree`` that spells a ``-c``/``--config`` pair: a list or tuple holding the
    flag and, after it, anything but another option. The values of each, by
    ``<module>.<owner>``."""
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    found: dict[str, list[ast.expr]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.List | ast.Tuple):
            continue
        for flag, value in zip(node.elts, node.elts[1:], strict=False):
            if not _flag(flag):
                continue
            if isinstance(value, ast.Constant) and str(value.value).startswith("-"):
                continue  # an option list (``value_options``, ``_EMBEDDED``), no pair
            found.setdefault(f"{module}.{_owner(node, parents)}", []).append(value)
    return found


def _modules() -> list[tuple[ast.Module, str]]:
    """Every module of the Codex adapter, parsed, and its name."""
    return [
        (ast.parse(module.read_text(encoding="utf-8")), module.stem)
        for module in sorted(ADAPTERS.glob("codex*.py"))
    ]


def _sites() -> dict[str, list[ast.expr]]:
    """:func:`_pairs` of every module of the Codex adapter."""
    return {
        site: values for tree, name in _modules() for site, values in _pairs(tree, name).items()
    }


#: The functions that read a ``-c`` out of arguments somebody else wrote.
_READERS = frozenset({"option_values", "option_occurrences", "rewrite_option_values"})
#: The places that name the flag to say what it is, and pass none.
_NAMES_ONLY = frozenset(
    {
        "codex.SHARED_SHORT",
        "codex._SETTINGS",  # words for the person
        "codex.CodexAdapter",  # ``capabilities.value_options``
        "codex.CodexAdapter.merged_args",
        "codex_transcript._EMBEDDED",
    }
)


#: A string that is the flag, or a word of it and what its key starts with (``-cmodel``,
#: ``-c"a b"``), or holds one before a key (``exec -c a.b=1``). Prose about the flag has no key.
_SPELT = re.compile(
    r"""^(?:-c|--config)(?:$|=|["'\w])|(?:^|\s)(?:-c|--config)(?:=|\s+)?["'\w][\w."'-]*="""
)


def _other_spellings(tree: ast.Module, module: str) -> list[str]:
    """Each string of ``tree`` that is the flag, or spells it (:data:`_SPELT`), outside a pair
    :func:`_pairs` reads, outside a question asked of arguments (a comparison, ``startswith``,
    :data:`_READERS`) and outside :data:`_NAMES_ONLY`: a pair :func:`_pairs` would not find, as
    ``append("-c")``, ``"--config=" + pair``, ``f"-c{pair}"`` and a flag held in a name are."""
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    paired = {id(value) for values in _pairs(tree, module).values() for value in values}
    said = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}  # docstrings
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            continue
        if id(node) in said or not re.search(_SPELT, node.value):
            continue
        around: list[ast.AST] = [node]
        while around[-1] in parents and not isinstance(around[-1], ast.stmt):
            around.append(parents[around[-1]])
        asked = any(
            isinstance(at, ast.Compare)
            or (
                isinstance(at, ast.Call)
                and (
                    (isinstance(at.func, ast.Name) and at.func.id in _READERS)
                    or (isinstance(at.func, ast.Attribute) and at.func.attr == "startswith")
                )
            )
            for at in around
        )
        holder = parents.get(node)
        pair = isinstance(holder, ast.List | ast.Tuple) and any(
            flag is node and id(value) in paired
            for flag, value in zip(holder.elts, holder.elts[1:], strict=False)
        )
        owner = f"{module}.{_owner(node, parents)}"
        if not (asked or pair or owner in _NAMES_ONLY):
            found.append(f"{owner}:{node.lineno}")
    return found


#: What a written pair fills in, in :func:`_written`: no character of a source string.
_FILLED = "\0"


def _written(value: ast.expr) -> list[str]:
    """Each text ``value`` can write, :data:`_FILLED` for each thing filled in: a string, an
    f-string, a sum of them, ``.format()`` or ``%`` on one, and either branch of an ``if``."""
    if isinstance(value, ast.Constant):
        return [str(value.value)]
    if isinstance(value, ast.FormattedValue):
        return _written(value.value)
    if isinstance(value, ast.IfExp):
        return [*_written(value.body), *_written(value.orelse)]
    if isinstance(value, ast.JoinedStr):
        parts = [_written(part) for part in value.values]
        return ["".join(one) for one in itertools.product(*parts)]
    if isinstance(value, ast.BinOp) and isinstance(value.op, ast.Add):
        return [a + b for a in _written(value.left) for b in _written(value.right)]
    if isinstance(value, ast.BinOp) and isinstance(value.op, ast.Mod):
        return [re.sub(r"%[sdr]", _FILLED, one) for one in _written(value.left)]
    if (
        isinstance(value, ast.Call)
        and isinstance(value.func, ast.Attribute)
        and value.func.attr == "format"
    ):
        return [re.sub(r"\{[^{}]*\}", _FILLED, one) for one in _written(value.func.value)]
    return [_FILLED]


def _shapes(value: ast.expr) -> list[re.Pattern[str]]:
    """What each pair ``value`` writes out looks like once passed, each thing it fills in being
    anything; none for one that writes no part of a key (a name, a call, ``f"{key}={v}"``)."""
    return [
        re.compile(".*".join(map(re.escape, text.split(_FILLED))), re.DOTALL)
        for text in _written(value)
        if re.search(r"\w", text.partition("=")[0])
    ]


def test_every_place_the_codex_adapter_passes_a_config_key_is_asked(
    passed: dict[str, list[str]],
) -> None:
    found = _sites()
    unasked = {site: lines for site, lines in found.items() if site not in passed}
    assert not unasked, (
        f"these pass Codex a -c pair that tests/codex_config_keys.py's emitted() does not ask "
        f"for, so no test checks its keys against Codex's list: {sorted(unasked)}"
    )
    assert set(passed) <= set(found), set(passed) - set(found)


def test_every_pair_the_codex_adapter_writes_out_is_one_the_tests_saw_passed(
    passed: dict[str, list[str]],
) -> None:
    """A key behind a branch no call here takes would be in no harvest, and in no pin (CX3): each
    pair written in the source is one its place passed."""
    unseen = [
        f"{site}:{value.lineno}"
        for site, values in _sites().items()
        for value in values
        for shape in _shapes(value)
        if not any(shape.fullmatch(one) for one in passed.get(site, []))
    ]
    assert not unseen, (
        f"these pairs are written in the source and no call in tests/codex_config_keys.py's "
        f"emitted() passes them, so their keys are checked by nothing: {unseen}"
    )


def test_the_codex_adapter_spells_a_config_pair_one_way() -> None:
    """As a list's or tuple's flag and the value after it, where :func:`_pairs` finds it (CX3)."""
    odd = [place for tree, name in _modules() for place in _other_spellings(tree, name)]
    assert not odd, (
        f"these name Codex's -c where no pair is read and no argument is asked about: {odd}. "
        'Write a pair as [..., "-c", "key=value"], or add a place that only names the flag to '
        "_NAMES_ONLY"
    )


@pytest.mark.parametrize(
    "source",
    [
        'def f(args):\n    args.append("-c")\n    args.append("a.b=1")\n',
        'def f(pair):\n    return ["--config=" + pair]\n',
        'def f(pair):\n    return [f"--config={pair}"]\n',
        'def f(pair):\n    return [f"-c{pair}"]\n',
        'def f():\n    return ["--config=a.b=1"]\n',
        'def f():\n    return ["-ca.b=1"]\n',
        'FLAG = "-c"\ndef f(pair):\n    return [FLAG, pair]\n',
        'def f(name):\n    return [f"-cmcp_servers.{name}.enabled=false"]\n',
        'def f():\n    return ["-cmcp_servers.a-1.enabled=false"]\n',
        'def f(v):\n    return ["-cmodel" + "=" + v]\n',
        'def f():\n    return "exec -c a.b=1".split()\n',
        'def f():\n    return "exec --config=a.b=1".split()\n',
    ],
    ids=[
        "appended", "joined", "joined-f", "short-f", "one-word", "short-word", "a-name",
        "short-f-key", "short-word-hyphen", "short-joined", "one-string", "one-string-long",
    ],
)  # fmt: skip
def test_every_other_spelling_of_the_flag_is_seen(source: str) -> None:
    tree = ast.parse(source)
    assert not _pairs(tree, "codex_x"), "the premise: no pair is read there"
    assert _other_spellings(tree, "codex_x"), source


@pytest.mark.parametrize(
    ("value", "passes", "unseen"),
    [
        ('"a=1" if v else "new=1"', ["a=1"], 1),
        ('"new=" + v', ["a=1"], 1),
        ('"new={}".format(v)', ["a=1"], 1),
        ('"new=%s" % v', ["a=1"], 1),
        ("f\"new.{v if v else 'x'}=1\"", ["a=1"], 2),
        ('"a=1" if v else "new=1"', ["a=1", "new=1"], 0),
        ('"new=" + v', ["new=2"], 0),
        ("pair", ["a=1"], 0),
        ('f"{key}={v}"', ["a=1"], 0),
    ],
)
def test_the_key_of_a_written_pair_is_read_however_it_is_put_together(
    value: str, passes: list[str], unseen: int
) -> None:
    (found,) = _pairs(ast.parse(f'def f(v):\n    return ["-c", {value}]\n'), "x").values()
    shapes = [shape for pair in found for shape in _shapes(pair)]
    assert sum(not any(s.fullmatch(one) for one in passes) for s in shapes) == unseen


def test_config_values_reads_every_spelling_codex_takes() -> None:
    args = ["-c", "a=1", "--config", "b=2", "--config=c.d=3", "-ce=4", "-c=f=5", "--disable", "x"]
    assert config_values(args) == ["a=1", "b=2", "c.d=3", "e=4", "f=5"]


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


class _StandInCodex:
    """What the native canary asks of Codex, answered as ``version`` answers it, with no process:
    its ``--version``, and ``features list`` after ``-c`` pairs, whose keys it checks against its
    list when ``checks``. ``refusal`` is what it says instead of naming the key, ``code`` what it
    then ends on (``0``: it only warns). ``features`` are
    those it knows, which ``--disable`` takes and switches off (every one it is given, for
    ``None``); ``stuck`` are listed on whatever it is given, ``unified_exec`` as a real Codex
    keeps it (``config_keys.KEPT_ON``)."""

    def __init__(
        self,
        version: str,
        *,
        checks: bool,
        refusal: str | None = None,
        code: int = 1,
        features: Sequence[str] | None = ("hooks", *TOOL_FEATURES),
        stuck: Sequence[str] = ("unified_exec",),
    ) -> None:
        self.version, self.checks, self.refusal, self.code = version, checks, refusal, code
        self.features, self.stuck = features, stuck
        self.asked: list[list[str]] = []
        self.switched: list[list[str]] = []

    def run(self, argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if argv[1:] == ["--version"]:
            return subprocess.CompletedProcess(argv, 0, f"codex-cli {self.version}\n", "")
        if "--disable" in argv:
            return self._without(argv, features_off(argv))
        values = config_values(argv)
        self.asked.append(values)
        try:
            for value in values if self.checks else []:
                legacy_keys(value)
        except ValueError as error:
            said = self.refusal or f"Error: {error}\n"
            return subprocess.CompletedProcess(argv, self.code, "", said)
        return subprocess.CompletedProcess(argv, 0, "hooks  stable  true\n", "")

    def _without(self, argv: list[str], off: list[str]) -> subprocess.CompletedProcess[str]:
        self.switched.append(off)
        known = off if self.features is None else self.features
        unknown = [name for name in off if name not in known]
        if unknown:
            said = f"Error: Unknown feature flag: {unknown[0]}\n"
            return subprocess.CompletedProcess(argv, 1, "", said)
        rows = []
        for name in known:
            stage = "removed" if name == "worktrees" else "under development"
            on = name not in off or name == "worktrees" or name in self.stuck
            rows.append(f"{name:<20}  {stage:<17}  {str(on).lower()}\n")
        return subprocess.CompletedProcess(argv, 0, "".join(rows), "")


def _canary(codex: _StandInCodex, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: f"/nowhere/{name}")
    monkeypatch.setattr(subprocess, "run", codex.run)
    monkeypatch.setattr(native, "_stop_app_servers", lambda *homes: None)
    native.test_real_codex_takes_every_config_key_rlx_passes_it_without_a_word(tmp_path)


def test_the_native_canary_passes_on_a_codex_that_checks_its_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    codex = _StandInCodex("0.177.4", checks=True)
    _canary(codex, tmp_path, monkeypatch)
    assert codex.asked[0] == [f"{MADE_UP}=1"]
    assert len(codex.asked) == 14, "the made-up key, and each place that passes one"
    assert all(codex.asked)
    assert codex.switched == [[MADE_UP], ["hooks", *TOOL_FEATURES]]


@pytest.mark.parametrize(
    ("features", "stuck", "said"),
    [
        (("codex_hooks", *TOOL_FEATURES), (), "Unknown feature flag: hooks"),
        (("hooks", *TOOL_FEATURES[1:]), (), f"Unknown feature flag: {TOOL_FEATURES[0]}"),
        (("hooks", *TOOL_FEATURES), ("unified_exec", "hooks"), r"not listed as off: \['hooks'\]"),
        (
            ("hooks", *TOOL_FEATURES),
            ("unified_exec", "shell_tool"),
            r"not listed as off: \['shell_tool', 'unified_exec'\]",
        ),
        (None, ("unified_exec",), "no longer checked here"),
    ],
    ids=[
        "hooks-renamed",
        "a-tool-renamed",
        "hooks-still-on",
        "the-shell-still-on",
        "takes-any-name",
    ],
)
def test_the_native_canary_fails_on_a_codex_that_does_not_switch_off_what_rlx_disables(
    features: Sequence[str] | None,
    stuck: Sequence[str],
    said: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex = _StandInCodex("0.177.4", checks=True, features=features, stuck=stuck)
    with pytest.raises(AssertionError, match=said):
        _canary(codex, tmp_path, monkeypatch)


#: ``codex --disable shell_tool --disable unified_exec features list``'s two rows, from the real
#: 0.174.0: ``unified_exec`` stays on.
REAL_ROWS = (
    "shell_tool                               stable             false\n"
    "unified_exec                             stable             true\n"
)


def test_unified_exec_left_on_is_let_through_only_beside_the_shell_tool_switched_off() -> None:
    assert config_keys.left_on(REAL_ROWS, ["shell_tool", "unified_exec"]) == []
    assert config_keys.left_on(REAL_ROWS, ["unified_exec"]) == ["unified_exec"]
    shell_on = REAL_ROWS.replace("false", "true")
    assert config_keys.left_on(shell_on, ["shell_tool", "unified_exec"]) == [
        "shell_tool",
        "unified_exec",
    ]
    without = REAL_ROWS.splitlines()[0]
    assert config_keys.left_on(without, ["shell_tool", "unified_exec"]) == ["unified_exec"]


def test_a_feature_codex_does_not_list_is_not_taken_for_one_it_switched_off() -> None:
    listed = "hooks  stable  false\nshell_tool  stable  true\nworktrees  removed  true\n"
    asked = ["hooks", "shell_tool", "worktrees", "not_listed"]
    assert config_keys.left_on(listed, asked) == ["shell_tool", "not_listed"]


@pytest.mark.parametrize(
    ("version", "refusal", "code"),
    [
        ("0.177.4", None, 1),
        ("0.178.0", None, 1),
        ("0.177.4", "Error: the config did not load\n", 1),
        ("0.177.4", f"warning: ignoring the unknown field `{MADE_UP}`\n", 0),
    ],
    ids=["takes-any-key", "a-later-one-takes-any-key", "names-none", "only-warns"],
)
def test_the_native_canary_fails_on_a_codex_that_does_not_refuse_the_made_up_key_by_name(
    version: str, refusal: str | None, code: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CX3: such a Codex takes every key rlx passes, read or not, and the canary used to pass."""
    codex = _StandInCodex(version, checks=refusal is not None, refusal=refusal, code=code)
    with pytest.raises(AssertionError, match="no longer checked here"):
        _canary(codex, tmp_path, monkeypatch)


def test_the_native_canary_fails_when_a_place_gives_it_nothing_to_ask(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def short(home: Path, cwd: Path, scratch: Path) -> dict[str, list[str]]:
        return {**emitted(home, cwd, scratch), "codex.CodexAdapter.mcp_args": []}

    monkeypatch.setattr(config_keys, "emitted", short)
    with pytest.raises(AssertionError, match=r"nothing to ask Codex of: .*mcp_args"):
        _canary(_StandInCodex("0.177.4", checks=True), tmp_path, monkeypatch)


def test_the_native_canary_asks_a_codex_before_the_list_for_no_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    codex = _StandInCodex("0.174.0", checks=False)
    _canary(codex, tmp_path, monkeypatch)
    assert [f"{MADE_UP}=1"] not in codex.asked
    assert [refuses_unknown(v) for v in ("codex-cli 0.174.9", "codex-cli 0.175.0", "")] == [
        False,
        True,
        True,
    ]
