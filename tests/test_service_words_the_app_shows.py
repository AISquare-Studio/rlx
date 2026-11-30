"""What a service composes and the app shows says *preset* and names no flag (#79; R13, Q15).

Tester #5056 on #26, live in rc 341d8fdd: the Doctor's remote-control row said
"ANTHROPIC_BASE_URL in its binding points at 127.0.0.1", and the Spawn dialog, which shows a
refusal as ``str(FleetError)``, said "'claude-x' is not on your PATH (chosen by: config) —
install it, pass --bin, or change the role's binding": a CLI flag in the app (R13), and the
CLI's word for what the app calls a preset (Q15). #71's sweep (``tests/test_ui_spawn.py``)
reads the app's own strings; the R13 guards read a command a shared message spells
(``tests/test_shell_advice.py``) and the app's own text (``tests/test_asq_names_no_command.py``).
None read a bare flag, or *binding*, in a sentence a service composes for the app: a Doctor
row's detail, a FleetError the Spawn dialog or a fleet action shows, a spawn's notes, an
account's refusal, a board event.

The sweep here reads every sentence of :data:`SWEPT` that says one of #71's
:data:`BIND_WORDS` or names a flag (:data:`FLAG`). Each is the shell's (the first argument of
``shell_advice`` or ``detail_advice``, the ``else`` of an ``in_app()`` test, a doctor row's
``fix``, which the app replaces with ``ui_way``, or a variable only those read), or
:data:`ALLOWED`, with why; the app's own side (their ``app=``, an ``in_app()`` test's body)
says neither, ever.

Each sentence fixed is tested both ways below: where the app shows it (``program.enter_app()``,
or ``program.IN_APP_ENV`` for the ``doctor --json`` asq runs) and at a shell, where it is byte
for byte what it was.
"""

from __future__ import annotations

import ast
import functools
import os
import re
from collections import defaultdict
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widgets import Input

from aisquare.cli.ui.spawn import SpawnDialog
from aisquare.cli.ui.views.doctor import render_checks
from aisquare.core import harness
from aisquare.core import program as prog
from aisquare.core.agent_adapters import get_adapter, register, unregister
from aisquare.core.config import AppConfig, FleetRoleSettings, load_config, save_config
from aisquare.core.store import open_store
from aisquare.models import ProjectInfo, UsageCause
from aisquare.services import agent_launch, delivery, diagnostics
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import fleet as fleet_service
from aisquare.services import settings as settings_service
from aisquare.services.fleet import FleetError
from tests import fakebin
from tests.fake_agent import FakeAgentAdapter
from tests.test_codex_account_switch import codex_on_path  # noqa: F401 - fixture, by name
from tests.test_fleet_service import (  # noqa: F401 - fixtures, by name
    FakeTmux,
    _board_events,
    claude_on_path,
    plain_project,
    project,
    repo,
    tmux,
)
from tests.test_ui_spawn import BIND_WORDS, Host, drive, note, settle

SRC = Path(__file__).resolve().parents[1] / "src" / "aisquare"
UI = SRC / "cli" / "ui"

SWEPT = (
    "services/diagnostics.py",
    "services/fleet.py",
    "services/claude_accounts.py",
    "services/agent_launch.py",
)
"""The services whose sentences the app shows most (the contract of #79): the Doctor's rows,
the fleet's refusals, notes and events (the Spawn dialog, Restart, Switch, Stop, the board),
the accounts' notes and refusals, and the agent's launch (its refusals and its model notes,
which a spawn hands the Spawn dialog: the manager's decision on #79)."""

FLAG = re.compile(r"(?<![\w-])--[a-z][\w-]*")
"""A long option, as a person types it at a shell: ``--bin``, ``--board-context``."""

ADVICE = frozenset({"shell_advice", "detail_advice"})
_ADDS = frozenset({"append", "extend", "insert"})
"""A list's own methods that add to it: what they add is what it says."""
"""``core.program``'s two: the first argument is the shell's, the second (``app=``) the app's."""

FIXES = {"_warn": 2, "_fail": 2, "DoctorCheck": None}
"""The doctor's row builders, and where each takes its ``fix`` besides ``fix=``: the shell's,
which asq's Doctor shows only as ``ui_way`` (its ``ui_fix``, a button, the manager)."""

ALLOWED: dict[tuple[str, str], str] = {
    ("services/claude_accounts.py::<module>", "--refresh"): (
        "data: USAGE_FIXES, the shell's; usage_fix says _APP_FIXES' in the app (tested below)"
    ),
    ("services/claude_accounts.py::choose", "binding"): (
        "data: the rung's AccountChoice.source, 'role binding', which the Spawn dialog says as "
        "the role's preset (spawn.default_note)"
    ),
    ("services/claude_accounts.py::account_pin", "--account"): (
        "data: why an agent's account is pinned, which its one caller (hooks' before-limit) "
        "only tests for None"
    ),
    ("services/claude_accounts.py::account_pin", "bound"): (
        "data: why an agent's account is pinned, which its one caller (hooks' before-limit) "
        "only tests for None"
    ),
    ("services/claude_accounts.py::account_pin", "binding"): (
        "data: why an agent's account is pinned, which its one caller (hooks' before-limit) "
        "only tests for None"
    ),
    ("services/diagnostics.py::_check_role_bindings", "bindings"): (
        "data: the row's key, 'role bindings', which the app names presets "
        "(views.doctor.shown_name)"
    ),
    ("services/fleet.py::_fleet_branches", "--format"): "data: git's own argv",
    ("services/fleet.py::spawn", "binds"): (
        "data: a session identity's note, said ('no board join') only for an agent that "
        "names its own session at launch, which neither of these two branches is"
    ),
    ("services/fleet.py::_board_context", "--board-context"): (
        "flag-only: said only of the CLI's --board-context: the app never passes one, and a "
        "role's or a record's is one of BOARD_CONTEXTS"
    ),
    ("services/fleet.py::_shutdown_verdict", "--forget"): (
        "flag-only: `fleet shutdown --forget`'s verdicts: the app never passes forget"
    ),
    ("services/fleet.py::_shutdown_row", "--forget"): (
        "flag-only: `fleet shutdown --forget`'s verdicts: the app never passes forget"
    ),
    ("services/fleet.py::_planned", "--forget"): (
        "flag-only: `fleet shutdown --forget`'s plan: the app never passes forget"
    ),
    ("services/fleet.py::_fork_prompt", "--oneline"): "agent: a fork's first prompt",
    ("services/fleet.py::_handoff_prompt", "--oneline"): "agent: a hand-over's first prompt",
    ("services/fleet.py::_codename_changed", "--project"): (
        "agent: the board note of a rename, for the agents whose commands take --project"
    ),
}
"""``(path::qualname, word)`` → why a sentence there says it where the app may show it. Kinds:
``agent`` (text an agent reads, and acts on), ``data`` (a value, never said as it is),
``flag-only`` (said only when the CLI's flag of that name was given, a keyword the app never
passes: :func:`test_a_flag_only_sentence_is_one_the_app_never_reaches`)."""


# --- the sweep --------------------------------------------------------------------------------


def _callee(call: ast.Call) -> str | None:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    return func.id if isinstance(func, ast.Name) else None


def _ids(node: ast.AST | None) -> set[int]:
    return set() if node is None else {id(inner) for inner in ast.walk(node)}


def _argument(call: ast.Call, index: int | None, name: str) -> ast.expr | None:
    if index is not None and len(call.args) > index:
        return call.args[index]
    return next((kw.value for kw in call.keywords if kw.arg == name), None)


def _asks_in_app(test: ast.expr, flags: set[str]) -> bool:
    """``prog.in_app()``, or a name set from it (``app = prog.in_app()``)."""
    if isinstance(test, ast.Name):
        return test.id in flags
    return any(isinstance(n, ast.Call) and _callee(n) == "in_app" for n in ast.walk(test))


def _spread(sides: tuple[set[int], set[int]], values: set[int], reads: list[int]) -> bool:
    """``values`` (nodes' ids) join the side every one of ``reads`` is on, if they all are on
    one; whether any joined."""
    for side in sides:
        if reads and all(read in side for read in reads):
            new = values - side
            side |= new
            return bool(new)
    return False


@functools.cache
def _named_in() -> dict[str, frozenset[str]]:
    """Every module of the package, by its path under ``src/aisquare``: the private names in it."""
    return {
        path.relative_to(SRC).as_posix(): frozenset(
            re.findall(r"\b_\w+\b", path.read_text("utf-8"))
        )
        for path in SRC.rglob("*.py")
    }


def _private_here(name: str, rel: str) -> bool:
    """Whether ``name`` is a private function no other module of the package names: its every
    call is in ``rel``, which can be read for the side each is on."""
    return name.startswith("_") and not any(
        name in names for where, names in _named_in().items() if where != rel
    )


def _follow_names(tree: ast.Module, rel: str, sides: tuple[set[int], set[int]]) -> None:
    """A variable read only on one side is that side's, and so is what it is set to: ``fix =
    "…"`` then ``_warn(…, fix)``; ``flag = f" --agent {a}"`` then ``shell_advice(f"…{flag}")``
    (its reads in what it is set to aside: ``fix = "…" + fix``). Per function, a module's
    constants at its top level. And what a private function returns is the side its every
    call is on (``_exited_ways``, called inside ``shell_advice``). To a fixpoint."""
    functions = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)]
    scopes: list[tuple[list[ast.stmt], ast.AST]] = [(tree.body, tree)]
    scopes += [([f], f) for f in functions]
    calls: dict[str, list[int]] = defaultdict(list)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            calls[node.func.id].append(id(node))
    # A read that only tests a value shows none of its text: `if parts`, `len(parts) > 3`.
    tested: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.If | ast.IfExp | ast.While):
            tested |= _ids(node.test)
        elif isinstance(node, ast.Compare) or (
            isinstance(node, ast.Call) and _callee(node) == "len"
        ):
            tested |= _ids(node)
    for node in ast.walk(tree):  # a list built up: `parts.append(f"…")`; its receiver
        if isinstance(node, ast.Call) and _callee(node) in _ADDS:
            assert isinstance(node.func, ast.Attribute)
            tested.add(id(node.func.value))
    flows: list[tuple[set[int], list[int]]] = []
    for statements, readers in scopes:
        values: dict[str, list[ast.expr]] = defaultdict(list)
        for statement in statements:
            for node in [statement] if readers is tree else ast.walk(statement):
                if (
                    isinstance(node, ast.Expr)
                    and isinstance(node.value, ast.Call)
                    and _callee(node.value) in _ADDS
                    and isinstance(node.value.func, ast.Attribute)
                    and isinstance(node.value.func.value, ast.Name)
                ):
                    values[node.value.func.value.id] += node.value.args
                if isinstance(node, ast.Assign | ast.AugAssign | ast.AnnAssign):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    for target in targets:
                        if isinstance(target, ast.Name) and node.value is not None:
                            values[target.id].append(node.value)
        reads: dict[str, list[int]] = defaultdict(list)
        for node in ast.walk(readers):
            if (
                isinstance(node, ast.Name)
                and isinstance(node.ctx, ast.Load)
                and id(node) not in tested
            ):
                reads[node.id].append(id(node))
        for name, set_to in values.items():
            own = set().union(*(_ids(value) for value in set_to))
            flows.append((own, [read for read in reads[name] if read not in own]))
    for function in functions:
        if function.name in calls and _private_here(function.name, rel):
            returned = [n.value for n in ast.walk(function) if isinstance(n, ast.Return)]
            flows.append((set().union(*(_ids(value) for value in returned)), calls[function.name]))
    changed = True
    while changed:
        changed = False
        for values_of, read_at in flows:
            changed |= _spread(sides, values_of, read_at)


def _sides(tree: ast.Module, rel: str) -> tuple[set[int], set[int], set[int]]:
    """``(the shell's, the app's, what nobody reads)`` of ``tree``, as its nodes' ids."""
    shell: set[int] = set()
    app: set[int] = set()
    unread: set[int] = set()
    flags = {
        target.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Call)
        and _callee(node.value) == "in_app"
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            unread.add(id(node.value))  # a docstring
        elif isinstance(node, ast.Compare):
            unread |= _ids(node)  # a value compared against: `source == "role binding"`
        elif isinstance(node, ast.Subscript) and getattr(node.value, "id", None) == "Literal":
            unread |= _ids(node.slice)  # a type's values
        elif isinstance(node, ast.Call):
            callee = _callee(node)
            if callee == "compile":
                unread |= _ids(node)
            elif callee in ADVICE:
                shell |= _ids(_argument(node, 0, "text"))
                app |= _ids(_argument(node, 1, "app"))
            elif callee in FIXES:
                shell |= _ids(_argument(node, FIXES[callee], "fix"))
        elif isinstance(node, ast.IfExp | ast.If) and _asks_in_app(node.test, flags):
            for part in node.body if isinstance(node.body, list) else [node.body]:
                app |= _ids(part)
            for part in node.orelse if isinstance(node.orelse, list) else [node.orelse]:
                shell |= _ids(part)
    _follow_names(tree, rel, (shell, app))
    return shell, app, unread


def _literals(tree: ast.Module) -> Iterator[tuple[ast.Constant, str, str]]:
    """Every string literal of ``tree``, f-strings' parts too: the node, its text, and the
    qualname around it."""

    def visit(node: ast.AST, scope: list[str]) -> Iterator[tuple[ast.Constant, str, str]]:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            scope = [*scope, node.name]
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node, node.value, ".".join(scope) or "<module>"
        for child in ast.iter_child_nodes(node):
            yield from visit(child, scope)

    yield from visit(tree, [])


def _said_in(source: str, rel: str) -> Iterator[tuple[str, str, int, str]]:
    """``(path::qualname, word, line, side)`` for each bind word or flag a sentence of
    ``source`` says where the app may show it: ``app`` on the app's own side, else ``shown``.
    A sentence has a space in it: never an id, a key or a flag passed as argv alone."""
    tree = ast.parse(source)
    shell, app, unread = _sides(tree, rel)
    for node, text, scope in _literals(tree):
        if id(node) in unread or not re.search(r"\s", text):
            continue
        if id(node) in app:
            side = "app"
        elif id(node) in shell:
            continue
        else:
            side = "shown"
        for match in (*BIND_WORDS.finditer(text), *FLAG.finditer(text)):
            yield f"{rel}::{scope}", match.group(0).lower(), node.lineno, side


def _said() -> list[tuple[str, str, int, str]]:
    return [found for rel in SWEPT for found in _said_in((SRC / rel).read_text("utf-8"), rel)]


def test_no_service_sentence_the_app_shows_says_binding_or_names_a_flag() -> None:
    """The app's side never; another sentence only where :data:`ALLOWED` says why."""
    unsaid = sorted(
        f"{where}:{line}: {word} ({side})"
        for where, word, line, side in _said()
        if side == "app" or (where, word) not in ALLOWED
    )
    assert unsaid == []


def test_every_allowance_is_still_needed() -> None:
    """No stale entry: one that outlives its sentence lets a new one there through unseen."""
    needed = {(where, word) for where, word, _, side in _said() if side == "shown"}
    assert sorted(set(ALLOWED) - needed) == []


def test_every_allowance_names_its_kind() -> None:
    kinds = ("agent:", "data:", "flag-only:")
    assert [key for key, why in ALLOWED.items() if not why.startswith(kinds)] == []


def test_a_flag_only_sentence_is_one_the_app_never_reaches() -> None:
    """A ``flag-only`` sentence is said only when the CLI's flag of that name was given: the
    app passes no keyword of that name (``--board-context`` is ``board_context=``) anywhere."""
    keywords = {
        word.lstrip("-").replace("-", "_")
        for (_, word), why in ALLOWED.items()
        if why.startswith("flag-only:")
    }
    assert keywords == {"board_context", "forget"}
    passed = {
        (path.relative_to(UI).as_posix(), kw.arg)
        for path in sorted(UI.rglob("*.py"))
        for node in ast.walk(ast.parse(path.read_text("utf-8")))
        if isinstance(node, ast.Call)
        for kw in node.keywords
        if kw.arg in keywords
    }
    assert passed == set()


SWEEP_SAMPLE = """
def refuse(app_up, role, bin_flag):
    app = prog.in_app()
    raise FleetError("pass --bin, or change the role's binding")
def said(role):
    return prog.shell_advice("pass --bin", app="a bound one")
def shell_only(role):
    way = "install it, pass --bin" if bin_flag else "or re-bind it"
    return prog.shell_advice(f"x {way}", app="install it")
def both(role):
    way = "change the role's binding"
    return prog.shell_advice(way, app=way)
def by_test(role):
    app = prog.in_app()
    return "the role's preset" if app else "the role's binding, --bin"
def a_row():
    fix = "run it with --all"
    fix += "; or unbind it"
    return _warn("role bindings", "the detail says --chrome", fix)
def compared(source):
    if source == "role binding":
        return ""
    return prog.detail_advice("in its binding", "in its preset")
def _the_shell_s(n):
    parts = []
    parts.append(f"run it with --all {n}")
    listed = "or re-bind it"
    then = "" if parts else listed
    parts.append(then)
    if len(parts) > 1:
        pass
    return "; ".join(parts)
def detail():
    return prog.detail_advice(_the_shell_s(1), app="see the list")
def _said_anywhere():
    return "pass --bin"
def refusal():
    raise FleetError(_said_anywhere())
def public_helper():
    return "pass --force"
def caller():
    return prog.shell_advice(public_helper())
"""


def test_the_sweep_reads_each_side_and_what_a_variable_carries_to_it() -> None:
    """Each side as its call or test says; a variable, a list built up, and what a private
    function returns, as far as what reads them; never a public function, which another module
    may call where the app shows it; a value only tested, as no text."""
    found = sorted(
        (where.split("::")[1], word, side)
        for where, word, _, side in _said_in(SWEEP_SAMPLE, "sample.py")
    )
    assert found == [
        ("_said_anywhere", "--bin", "shown"),  # returned to a FleetError
        ("a_row", "--chrome", "shown"),  # a row's detail; its fix is the shell's
        ("a_row", "bindings", "shown"),  # its name, which the Doctor shows
        ("both", "binding", "shown"),  # a variable the app's side reads too
        ("public_helper", "--force", "shown"),  # public: called from anywhere
        ("refuse", "--bin", "shown"),
        ("refuse", "binding", "shown"),
        ("said", "bound", "app"),
    ]


# --- the Doctor's rows, both ways ---------------------------------------------------------------


@pytest.fixture
def in_the_app_s_doctor(monkeypatch: pytest.MonkeyPatch) -> Callable[[bool], None]:
    """``shown(True)``: the report is the one asq runs to show (``program.IN_APP_ENV``);
    ``shown(False)``: a shell's ``doctor``."""

    def shown(app: bool) -> None:
        if app:
            monkeypatch.setenv(prog.IN_APP_ENV, "1")
        else:
            monkeypatch.delenv(prog.IN_APP_ENV, raising=False)

    shown(False)
    return shown


def test_the_remote_control_row_names_a_preset_in_the_app_and_a_binding_at_a_shell(
    monkeypatch: pytest.MonkeyPatch, in_the_app_s_doctor: Callable[[bool], None]
) -> None:
    """Tester #5056: "coder: ANTHROPIC_BASE_URL in its binding points at 127.0.0.1" in the
    app's Doctor, whose ``render_checks`` shows a detail as it is."""
    config = AppConfig()
    config.fleet.roles["coder"] = FleetRoleSettings.model_validate({"remote_control": True})
    save_config(config)
    settings_service.bind_role(
        "coder",
        env={"ANTHROPIC_BASE_URL": "http://127.0.0.1:9/v1", "CLAUDE_CODE_OAUTH_TOKEN": "sk-x"},
    )

    def no_server(socket: str) -> Any:
        raise RuntimeError("no fleet server in this test")

    monkeypatch.setattr(diagnostics, "_fleet_server", no_server)
    blockers = (
        "coder: ANTHROPIC_BASE_URL in its {} points at 127.0.0.1; "
        "coder: CLAUDE_CODE_OAUTH_TOKEN is set in its {}"
    )

    shell = diagnostics._check_remote_control(environ={})
    in_the_app_s_doctor(True)
    app = diagnostics._check_remote_control(environ={})

    assert shell is not None and app is not None
    assert shell.detail == f"on for coder, but Claude Code will refuse it: {blockers}".format(
        "binding", "binding"
    )
    assert app.detail == shell.detail.replace("in its binding", "in its preset")
    shown = render_checks([app]).plain
    assert "in its preset points at 127.0.0.1" in shown and not BIND_WORDS.search(shown), shown
    assert app.fix == shell.fix, "the fix is the shell's either way; ui_way says the app's"


def test_the_browser_row_says_claude_in_chrome_is_turned_on_in_the_app_and_its_flag_at_a_shell(
    tmp_path: Path, in_the_app_s_doctor: Callable[[bool], None]
) -> None:
    """The browser-tools row said "the ui-tester role passes --chrome" in the app's Doctor: a
    flag of Claude Code's, named where the app names none."""
    shell = diagnostics._check_browser_tools(tmp_path).detail
    in_the_app_s_doctor(True)
    app = diagnostics._check_browser_tools(tmp_path).detail

    told = "Claude in Chrome cannot be detected from here (a browser extension); "
    assert f"{told}the ui-tester role passes --chrome and learns at its first tool call" in shell
    assert f"{told}the ui-tester role turns it on and learns at its first tool call" in app, app
    assert not FLAG.search(app), app


def test_a_codex_ui_testers_browser_row_names_no_flag_in_the_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, in_the_app_s_doctor: Callable[[bool], None]
) -> None:
    """A ui-tester whose agent brings its own browser: "… own browser tools (no --chrome)" at a
    shell; the app's says the tools alone."""
    from aisquare.core.config import RoleLaunchProfile

    home = tmp_path / "codex-home"
    home.mkdir()
    (home / "config.toml").write_text('[plugins."browser@openai-bundled"]\nenabled = true\n')
    monkeypatch.setenv("CODEX_HOME", str(home))
    settings = load_config()
    settings.team.profiles["ui-tester"] = RoleLaunchProfile(agent="codex")
    save_config(settings)

    shell = diagnostics._check_browser_tools(tmp_path).detail
    in_the_app_s_doctor(True)
    app = diagnostics._check_browser_tools(tmp_path).detail

    assert shell.endswith("— it browses with Codex's own browser tools (no --chrome)"), shell
    assert app == shell.removesuffix(" (no --chrome)"), app


def test_the_database_row_says_a_launch_record_in_the_app_and_a_binding_at_a_shell(
    monkeypatch: pytest.MonkeyPatch, in_the_app_s_doctor: Callable[[bool], None]
) -> None:
    """The two launch-metadata triggers' sentences said "a new launch binding" and "a binding
    a session refreshes" in the app's Doctor."""
    from aisquare.core.store import SqliteStore

    open_store().close()
    # The open puts back a trigger this build makes, so the store says them missing here.
    missing = ["trigger team_meta_insert_time", "trigger team_meta_update_time"]
    monkeypatch.setattr(SqliteStore, "missing_schema", lambda self: list(missing))

    shell = diagnostics._check_database().detail
    in_the_app_s_doctor(True)
    app = diagnostics._check_database().detail

    assert (
        "without trigger team_meta_insert_time a new launch binding or replay record is never "
        "dated" in shell
    ), shell
    assert "without trigger team_meta_update_time a binding a session refreshes keeps" in shell
    assert app == shell.replace("launch binding", "launch record").replace(
        "a binding a session", "a record a session"
    ), app
    assert not BIND_WORDS.search(app), app


def test_the_app_s_doctor_says_no_binding_and_names_no_flag(
    in_the_app_s_doctor: Callable[[bool], None],
) -> None:
    """Every row of this home's report as the app shows it (``render_checks``: each detail as
    it is, and what rlx has in place of a fix)."""
    in_the_app_s_doctor(True)
    shown = render_checks(diagnostics.doctor()).plain
    assert shown.strip(), "the doctor ran"
    assert [
        line for line in shown.splitlines() if BIND_WORDS.search(line) or FLAG.search(line)
    ] == []


def test_each_usage_fix_names_no_flag_in_the_app_and_keeps_the_shell_s() -> None:
    """``USAGE_FIXES`` are the shell's (``(or --refresh)``); the app's are ``_APP_FIXES``'."""
    shell = {cause: accounts_service.usage_fix(cause) for cause in UsageCause}
    prog.enter_app()
    try:
        app = {cause: accounts_service.usage_fix(cause) for cause in UsageCause}
    finally:
        prog.leave_app()
    assert any(fix and "--refresh" in fix for fix in shell.values()), "the premise"
    assert [f"{cause}: {fix}" for cause, fix in app.items() if fix and FLAG.search(fix)] == []


# --- the fleet's refusals, both ways ------------------------------------------------------------


def _both(make: Callable[[], object]) -> tuple[str, str]:
    """``(at a shell, in the app)``: what ``make`` raises, as each says it."""
    with pytest.raises(FleetError) as shell:
        make()
    prog.enter_app()
    try:
        with pytest.raises(FleetError) as app:
            make()
    finally:
        prog.leave_app()
    return str(shell.value), str(app.value)


@pytest.mark.parametrize(
    ("source", "shown"),
    [
        ("flag", "named in Binary"),
        ("env", "set in the environment rlx runs in"),
        ("env:global", "set in the environment rlx runs in"),
        ("config", "the role's preset"),
        ("default", "the default"),
    ],
)
@pytest.mark.parametrize("bin_flag", [True, False], ids=["spawn", "restart"])
def test_a_missing_binary_says_where_in_rlx_to_change_it_and_at_a_shell_its_flag(
    source: str, shown: str, bin_flag: bool
) -> None:
    """Tester #5056: the Spawn dialog said "(chosen by: config) — install it, pass --bin, or
    change the role's binding". The app says where it acts: the role's preset in Settings, the
    Spawn dialog's Binary where the caller takes one (``bin_flag``: Restart and Switch take
    none). A shell's is byte for byte what it was."""
    missing = harness.BinaryResolution(binary="claude-x", source=source)

    def refuse() -> None:
        raise fleet_service._not_on_path(missing, bin_flag=bin_flag)

    shell, app = _both(refuse)

    if bin_flag:
        assert shell == (
            f"'claude-x' is not on your PATH (chosen by: {source}) — install it, pass --bin, "
            "or change the role's binding"
        )
        assert app == (
            f"'claude-x' is not on your PATH ({shown}) — install it, change the role's preset "
            "in Settings ▸ App settings, or name another Binary in the Spawn dialog"
        )
    else:
        assert shell == (
            f"'claude-x' is not on your PATH (chosen by: {source}) — install it, or change the "
            "role's binding"
        )
        assert app == (
            f"'claude-x' is not on your PATH ({shown}) — install it, or change the role's "
            "preset in Settings ▸ App settings"
        )


def test_the_spawn_dialog_says_a_missing_binary_s_way_out_in_rlx_by_the_real_spawn(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    """What the Spawn dialog shows (``str(FleetError)``, spawn.py's ``_refused``), from the
    fleet's own spawn with the app up in this process; and the CLI's spawn says the shell's."""

    async def scenario(pilot: Pilot[None], host: Host, dialog: SpawnDialog) -> str | None:
        dialog.query_one("#spawn-binary", Input).value = "claude-gone"
        await settle(pilot)
        await pilot.click("#spawn-submit")
        await settle(pilot)
        return note(dialog, "#spawn-status")

    prog.enter_app()
    try:
        said = drive(project, scenario)
    finally:
        prog.leave_app()
    with pytest.raises(FleetError) as at_a_shell:
        fleet_service.spawn(project, "coder", binary="claude-gone")

    assert said == (
        "'claude-gone' is not on your PATH (named in Binary) — install it, change the role's "
        "preset in Settings ▸ App settings, or name another Binary in the Spawn dialog"
    )
    assert str(at_a_shell.value) == (
        "'claude-gone' is not on your PATH (chosen by: flag) — install it, pass --bin, or "
        "change the role's binding"
    )
    assert tmux.spawned == []


def test_a_restart_whose_role_binary_is_gone_says_the_preset_in_the_app(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``_binary_for`` as Restart and Switch ask it (``bin_flag=False``)."""
    monkeypatch.setenv("AISQUARE_BIN_CODER", str(tmp_path / "gone" / "claude"))

    shell, app = _both(lambda: fleet_service._binary_for("coder", bin_flag=False))

    gone = repr(str(tmp_path / "gone" / "claude"))
    assert shell == (
        f"{gone} is not on your PATH (chosen by: env) — install it, or change the role's binding"
    )
    assert app == (
        f"{gone} is not on your PATH (set in the environment rlx runs in) — install it, or "
        "change the role's preset in Settings ▸ App settings"
    )


def test_a_replay_whose_binary_is_gone_says_the_preset_in_the_app_each_way_it_is_refused(
    project: ProjectInfo,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """``_in_place_of_recorded``'s three refusals and its note: Restart's, in the app's words."""
    recorded = str(tmp_path / "old" / "claude")
    monkeypatch.setenv("AISQUARE_BIN_CODER", recorded)

    def replayed(notes: list[str] | None = None) -> object:
        return fleet_service._in_place_of_recorded(
            project, "coder", recorded, family=None, notes=[] if notes is None else notes
        )

    shell, app = _both(replayed)
    gone = f"{recorded!r}, the binary it was launched with, is no longer on your PATH"
    assert shell == (
        f"{gone}, and the role still resolves to it (chosen by: env) — install it, or change "
        "the role's binding"
    )
    assert app == (
        f"{gone}, and the role still resolves to it (set in the environment rlx runs in) — "
        "install it, or change the role's preset in Settings ▸ App settings"
    )

    elsewhere = str(tmp_path / "elsewhere" / "claude")
    monkeypatch.setenv("AISQUARE_BIN_CODER", elsewhere)
    shell, app = _both(replayed)
    assert shell.endswith(
        f"neither is {elsewhere!r}, which the role resolves to today (chosen by: env) — install "
        "one of them, or change the role's binding"
    ), shell
    assert app.endswith(
        f"neither is {elsewhere!r}, which the role resolves to today (set in the environment "
        "rlx runs in) — install one of them, or change the role's preset in Settings ▸ App "
        "settings"
    ), app

    monkeypatch.delenv("AISQUARE_BIN_CODER")
    other = str(tmp_path / "old" / "aider")
    shell, app = _both(
        lambda: fleet_service._in_place_of_recorded(project, "coder", other, family=None, notes=[])
    )
    assert "today (chosen by: default), not known to be the same kind" in shell, shell
    assert "today (the default), not known to be the same kind" in app, app
    assert not FLAG.search(app) and not BIND_WORDS.search(app), app

    on_path = str(claude_on_path)
    monkeypatch.setenv("AISQUARE_BIN_CODER", on_path)
    notes: list[str] = []
    replayed(notes)
    prog.enter_app()
    try:
        replayed(notes)
    finally:
        prog.leave_app()
    assert notes == [
        f"{gone} — starting {on_path!r} (chosen by: env) instead",
        f"{gone} — starting {on_path!r} (set in the environment rlx runs in) instead",
    ]


def test_a_take_over_onto_an_agent_that_is_not_installed_says_the_preset_in_the_app(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``_refuse_a_cross_agent_start``: a Take over onto Codex, which this machine lacks."""
    agent = fleet_service.spawn(project, "coder", worktree=False).agent
    tmux.die(agent.pane_id, 0)
    monkeypatch.setenv("PATH", str(claude_on_path.parent))

    shell, app = _both(
        lambda: fleet_service.restart(project, agent.label, fresh=True, to_agent="codex")
    )

    assert shell.endswith("— install Codex, or change the role's binding; nothing was stopped"), (
        shell
    )
    assert app.endswith(
        "— install Codex, or change the role's preset in Settings ▸ App settings; nothing was "
        "stopped"
    ), app
    assert "(chosen by: default)" in shell and "(the default)" in app, app


def test_a_wrapper_that_is_gone_names_no_flag_in_the_app(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    """A spawn's ``--command`` program, and a replay's, that is not on PATH."""
    shell, app = _both(
        lambda: fleet_service.spawn(project, "agent", worktree=False, wrapper="wrapgone")
    )
    assert shell == (
        "'wrapgone' is not on your PATH (--command: the program run as Claude Code) — install "
        "it, or spawn without --command"
    )
    assert app == "'wrapgone' is not on your PATH (the program run as Claude Code) — install it"

    wrapper = claude_on_path.with_name("altclaude" + claude_on_path.suffix)
    wrapper.write_bytes(claude_on_path.read_bytes())
    wrapper.chmod(claude_on_path.stat().st_mode)
    row = fleet_service.spawn(project, "agent", worktree=False, wrapper="altclaude").agent
    tmux.die(row.pane_id, 0)
    wrapper.unlink()

    shell, app = _both(lambda: fleet_service.restart(project, row.label))
    refused = f"cannot restart {row.label!r}: 'altclaude' is not on your PATH "
    assert shell == f"{refused}(the --command its spawn named)"
    assert app == f"{refused}(the program its spawn ran the agent as)"


def test_a_model_s_agent_that_is_not_installed_names_no_flag_in_the_app(
    tmux: FakeTmux,  # noqa: F811
    codex_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``--model fable`` on a machine with Codex alone: the shell's "or pass --agent"."""
    monkeypatch.setenv(
        "PATH",
        os.pathsep.join(
            entry
            for entry in os.environ["PATH"].split(os.pathsep)
            if not any((Path(entry) / name).exists() for name in ("claude", "claude.cmd"))
        ),
    )

    shell, app = _both(lambda: fleet_service.spawn(project, "coder", model="fable"))

    said = "'claude' is not on your PATH (chosen by: the model 'fable', Claude Code's) — "
    assert shell == f"{said}install it, name another agent's model, or pass --agent"
    assert app == f"{said}install it, or choose another Model or Agent"


def test_an_unknown_role_is_one_with_a_preset_in_the_app() -> None:
    """``_require_role``'s app side said "a bound one"."""
    shell, app = _both(lambda: fleet_service._require_role("scrib"))
    assert "a harness role, one bound with `" in shell and " team bind`, or 'agent'" in shell
    assert app == shell.split(", a harness role, ")[0] + (
        ", a harness role, one with a preset, or 'agent' for no role"
    )
    assert not BIND_WORDS.search(app), app


def test_a_worktree_outside_git_is_turned_off_in_the_app(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    plain_project: ProjectInfo,  # noqa: F811
) -> None:
    shell, app = _both(lambda: fleet_service.spawn(plain_project, "coder", worktree=True))
    assert shell == "not a git repository — spawn without --worktree or pick a repo inside it"
    assert app == "not a git repository — spawn with Worktree off, or pick a repo inside it"


def test_an_agent_s_own_a_is_explained_at_a_shell_alone(
    tmux: FakeTmux,  # noqa: F811
    codex_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    """``fleet spawn -a never`` for Codex: the shell is told its -a is --account; the app's
    Account is a list of accounts, where no flag was typed."""
    shell, app = _both(
        lambda: fleet_service.spawn(project, "coder", agent="codex", account="never")
    )
    tail = ". fleet spawn's -a is --account: for Codex's own -a, pass -a never after --"
    assert shell.endswith(tail), shell
    assert app.startswith("no Codex account") and "-a" not in app, app
    assert not FLAG.search(app), app


class _NoAccounts(FakeAgentAdapter):
    """An agent with no account slots."""

    id = "plain-agent"
    label = "Plain Agent"
    binary = "plainagent"
    accounts = None  # type: ignore[assignment]  # what it is for: no account slots


def test_an_account_for_an_agent_with_none_names_no_flag_in_the_app(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    fakebin.executable_fake(claude_on_path.parent, "plainagent", windows="", posix="")
    agent = _NoAccounts()
    register(agent)
    try:
        shell, app = _both(
            lambda: fleet_service.spawn(
                project, "coder", agent=agent.id, account="2", worktree=False
            )
        )
    finally:
        unregister(agent.id)
    assert shell == "--account selects an account, and Plain Agent has no account slots"
    assert app == "an Account was chosen, and Plain Agent has no account slots"


def test_a_written_permission_beside_a_native_one_names_no_flag_in_the_app() -> None:
    shell, app = _both(
        lambda: fleet_service._permission_intent(
            "coder", FleetRoleSettings(), "workspace:ask", native_given=True
        )
    )
    assert shell == (
        "--permission-mode workspace:ask is mapped to each agent's own flags; pass it without "
        "--sandbox or --approval, or pass those alone"
    )
    assert app == (
        "Permission workspace:ask is mapped to each agent's own settings; choose it without a "
        "Sandbox or an Approval, or those alone"
    )


def test_a_roles_unknown_persona_is_changed_in_app_settings_in_the_app(
    project: ProjectInfo,  # noqa: F811
) -> None:
    role_config = FleetRoleSettings.model_validate({"persona": "ghost-persona"})
    shell, app = _both(
        lambda: fleet_service._chosen_persona(project, "coder", None, role_config, [])
    )
    assert shell.startswith("[fleet.roles.coder].persona = 'ghost-persona': "), shell
    assert shell.endswith(" — fix the key or pass --persona"), shell
    assert app == shell.removesuffix(" — fix the key or pass --persona") + (
        " — change coder's persona in Settings ▸ App settings, or choose another Persona"
    )


def test_the_fleet_s_first_prompt_flag_points_to_first_prompt_in_the_app() -> None:
    claude = get_adapter("claude-code")
    shell, app = _both(
        lambda: fleet_service._launch_options([delivery.FIRST_PROMPT_FLAG, "x"], claude)
    )
    told = (
        f"{delivery.FIRST_PROMPT_FLAG} is the fleet's own: it hands a window the first message "
        "the fleet wrote for it. Give the agent its first message "
    )
    assert shell == f"{told}with --prompt"
    assert app == f"{told}in First prompt"


def test_the_app_s_forced_stop_is_forced_on_the_board_and_a_shell_s_is_its_flag(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    """The Stop dialog's *Force*, and ``fleet stop --force``: the exit event on the board."""
    first = fleet_service.spawn(project, "coder", worktree=False, label="coder-a").agent
    second = fleet_service.spawn(project, "coder", worktree=False, label="coder-b").agent
    fleet_service.stop(project, first.label, force=True, actor="user")
    prog.enter_app()
    try:
        fleet_service.stop(project, second.label, force=True, actor="user")
    finally:
        prog.leave_app()

    events = _board_events(project, "agent_exited")
    said = {event.text.split(" ")[0]: event.text for event in events}
    assert said["coder-a"] == "coder-a exited (?) — stopped by user (--force)"
    assert said["coder-b"] == "coder-b exited (?) — stopped by user (forced)"


# --- the agent's own launch, as the Spawn dialog shows it (#79, the manager's decision) ---------


@pytest.mark.parametrize(
    ("binding", "came_from", "comes_from"),
    [
        ("config", "team.profiles.coder.bin", "coder's preset"),
        ("role-env", "AISQUARE_BIN_CODER", "AISQUARE_BIN_CODER in the environment rlx runs in"),
        ("global-env", "AISQUARE_AGENT_BIN", "AISQUARE_AGENT_BIN in the environment rlx runs in"),
    ],
)
def test_an_agent_that_cannot_vouch_for_a_presets_binary_names_the_dialog_s_fields_in_the_app(
    binding: str, came_from: str, comes_from: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Spawn dialog's Agent set to Codex for a role whose preset runs ``claude2``: the
    refusal said "--agent codex cannot vouch for 'claude2' … pass its executable (codex) on this
    command". The app names the dialog's Agent and Binary, and the preset in Settings."""
    from aisquare.core.config import RoleLaunchProfile

    if binding == "role-env":
        monkeypatch.setenv("AISQUARE_BIN_CODER", "claude2")
    elif binding == "global-env":
        monkeypatch.setenv("AISQUARE_AGENT_BIN", "claude2")
    else:
        config = load_config()
        config.team.profiles["coder"] = RoleLaunchProfile(bin="claude2")
        save_config(config)

    def resolve() -> None:
        try:
            agent_launch.resolve("coder", agent="codex")
        except ValueError as exc:
            raise FleetError(str(exc)) from exc  # as spawn hands it to the dialog

    shell, app = _both(resolve)

    assert shell == (
        f"--agent codex cannot vouch for 'claude2': it comes from {came_from}, not from this "
        "command, and its agent family is unknown. To run Codex itself, pass its executable "
        f"(codex) on this command; to run 'claude2' as Codex, declare it: {prog.word()} team "
        "bind coder --agent codex --bin claude2."
    )
    assert app == (
        f"Agent Codex cannot vouch for 'claude2': it comes from {comes_from}, not from the "
        "Spawn dialog, and its agent family is unknown. To run Codex itself, name its "
        "executable (codex) in Binary; to run 'claude2' as Codex, set Agent Codex and Binary "
        "'claude2' in coder's preset in Settings ▸ App settings."
    )


def test_an_empty_effort_names_the_dialog_s_effort_in_the_app() -> None:
    selected = agent_launch.resolve("coder", agent="claude-code")

    def empty() -> None:
        try:
            agent_launch.model_for(selected, "coder", probe=False, effort=" ")
        except ValueError as exc:
            raise FleetError(str(exc)) from exc

    shell, app = _both(empty)

    assert shell == "--effort requires a reasoning level, not an empty value"
    assert app == "Effort requires a reasoning level, not an empty value"


def test_a_native_effort_over_the_dialog_s_effort_names_no_flag_in_the_app() -> None:
    """Extra agent args naming Codex's own effort beside the dialog's Effort: the note said
    "takes precedence over --effort 'low'" in the spawn's toast."""
    selected = agent_launch.resolve("coder", agent="codex")

    def notes() -> list[str]:
        resolved = agent_launch.model_for(
            selected,
            "coder",
            probe=False,
            effort="low",
            raw_args=["-c", "model_reasoning_effort=high"],
        )
        assert resolved is not None
        return resolved.notes

    shell = notes()
    prog.enter_app()
    try:
        app = notes()
    finally:
        prog.leave_app()

    assert "Native effort 'high' takes precedence over --effort 'low'." in shell, shell
    assert "Native effort 'high' takes precedence over Effort 'low'." in app, app
    assert not [note for note in app if FLAG.search(note)], app
