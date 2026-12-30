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

The sweep here reads every sentence of :data:`SWEPT` as the app would show it (a name, a
list built up, a join, the app's side of an advice or an ``in_app()`` test, read into it) for
one of #71's :data:`BIND_WORDS`, a flag (:data:`FLAG`) or any shell line (:data:`SHELL_LINE`).
Each is the shell's (the first argument of ``shell_advice`` or ``detail_advice``, the shell's
side of an ``in_app()`` test, a doctor fix the app never shows, or a variable or private
function only those read), or explained (:func:`_explained`, :data:`ALLOWED`); the app's own
side (an advice's ``app=``, a row's ``ui_fix``, an ``in_app()`` test's app side) says none of
them, ever. A doctor fix is APP text unless its row has a ``ui_fix`` or the fix names a command
(round 2, reviewer #5120: ``ui_way`` shows any other fix as it is). Where the sweep cannot
read, :data:`KNOWN_LIMITS` says so.

Each sentence fixed is tested both ways below: where the app shows it (``program.enter_app()``,
or ``program.IN_APP_ENV`` for the ``doctor --json`` asq runs) and at a shell, where it is byte
for byte what it was.
"""

from __future__ import annotations

import ast
import asyncio
import functools
import os
import re
from collections import defaultdict
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from textual.app import App, ComposeResult
from textual.pilot import Pilot
from textual.widgets import Button, Collapsible, Input, Static

from aisquare.cli.ui.spawn import SpawnDialog
from aisquare.cli.ui.views import doctor as doctor_view
from aisquare.cli.ui.views.doctor import ask_text, render_checks, ui_way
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
    clock,
    plain_project,
    project,
    repo,
    tmux,
)
from tests.test_shell_advice import ALLOWED as SPELT_ALLOWED
from tests.test_ui_spawn import BIND_WORDS, Host, drive, note, settle
from tests.ui_workers import pause_until

SRC = Path(__file__).resolve().parents[1] / "src" / "aisquare"
UI = SRC / "cli" / "ui"

SWEPT = (
    "services/diagnostics.py",
    "services/fleet.py",
    "services/claude_accounts.py",
    "services/agent_launch.py",
    "services/persona_import.py",
    "services/first_run.py",
    "services/explainability_ops.py",
)
"""The services whose sentences the app shows most (the contract of #79): the Doctor's rows,
the fleet's refusals, notes and events (the Spawn dialog, Restart, Switch, Stop, the board),
the accounts' notes and refusals, and the agent's launch (its refusals and its model notes,
which a spawn hands the Spawn dialog: the manager's decision on #79). Then the persona Import
dialog's refusals and Welcome's agent step (#83: tester #5278 and reviewer #5292 on #26)."""

FLAG = re.compile(r"(?<![\w-])--[a-z][\w-]*")
"""A long option, as a person types it at a shell: ``--bin``, ``--board-context``."""

SHELL_LINE = doctor_view.COMMAND
"""Any line a person would type at a shell: one of rlx's commands, ``<program> --flag``, a
backticked command, a tmux line, ``python -m``, ``cp`` (``views.doctor.COMMAND``, widened in
round 2 of #79, reviewer #5120)."""

SAID = (BIND_WORDS, FLAG, SHELL_LINE)
"""What no sentence the app shows says."""

ADVICE = frozenset({"shell_advice", "detail_advice"})
"""``core.program``'s two: the first argument is the shell's, the second (``app=``) the app's."""

ADDS = frozenset({"append", "extend", "insert"})
"""A list's own methods that add to it: what they add is what it says."""

FIXES = {"_warn": 2, "_fail": 2, "DoctorCheck": None, "degrade": 2}
"""The doctor's row builders, and where each takes its ``fix`` besides ``fix=``. asq's Doctor
shows a row's ``ui_fix`` in its place; else ``ui_way`` turns a fix that names a command into a
button or the manager; and a fix that names none it shows AS IT IS (reviewer #5120): app text."""

SPELLERS = {
    "word": "rlx",
    "fleet_command": "rlx fleet X",
    "onboard_command": "rlx project onboard X",
    "forget_command": "rlx project forget X",
    "config_dir_command": "rlx agents X",
    "trust_command": "rlx accounts trust X",
    "claude_plugin_command": "claude plugin X",
}
"""The calls that spell a command, as the sweep reads what they return."""

MOST_NAMES = 3
"""How deep the sweep reads a name in a sentence back to what it is set to."""

KNOWN_LIMITS = (
    "a sentence built in another module, or by a function another module calls or that is "
    "handed on by reference, reads as a placeholder there (its own sentences are swept where "
    "they are written, when that is one of SWEPT; a Codex launch's refusal of its arguments, "
    "codex.args_refusal, which fleet says after the setting, is not a limit: "
    "tests/test_codex_flag_words.py sweeps every one, validator #5592 gap 3)",
    "a name set by unpacking, an attribute, a subscript or a loop reads as a placeholder",
    "a name is read back MOST_NAMES deep, no further",
    "the statements after `if in_app(): return …` read as the app's, not the shell's: a "
    "sentence there is flagged, never missed",
    "a short option (`-a`, `-P`) is caught only inside a shell line SHELL_LINE knows",
    "a doctor fix counts as naming a command when any branch of it does; ui_way decides on "
    "the text it is given, so a branch naming none would be shown as it is (none today)",
    "SHELL_LINE may take made-up prose for a command ('rlx -based', 'a cp of'); a misfire "
    "only routes a fix to a button or the manager (none in src today)",
)
"""Where the sweep cannot read a sentence the app may show: named, as the manager asked on #79
(round 2), rather than left for a reader to find."""

ALLOWED: dict[tuple[str, str], str] = {
    ("services/fleet.py::_tell_the_split", "--to"): (
        "agent: what a manager that was split is told to do, on the board or in its own shell"
    ),
    ("services/claude_accounts.py::<module>", "--refresh"): (
        "data: USAGE_FIXES, the shell's; usage_fix says _APP_FIXES' in the app (tested below)"
    ),
    ("services/claude_accounts.py::<module>", "--kimi"): (
        "data: USAGE_FIXES' key_refused, the shell's re-add; usage_fix says _APP_FIXES' "
        "(Replace key, #106) in the app (tested below)"
    ),
    ("services/claude_accounts.py::<module>", "--ergo"): (
        "data: KEY_REFUSED_FIXES' Ergo re-add, the shell's; usage_fix says _APP_FIXES' "
        "(Replace key) in the app (tested below)"
    ),
    ("services/claude_accounts.py::<module>", "--slot"): (
        "data: USAGE_FIXES' key_refused, the shell's re-add; usage_fix says _APP_FIXES' "
        "(Replace key, #106) in the app (tested below)"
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
    ("services/diagnostics.py::_account_default_checks", "bindings"): (
        "data: the row's key, '<agent>-account-bindings', which the app names "
        "'<agent>-account-presets' (views.doctor.shown_name)"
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
    ("services/first_run.py::connect_fix", "--config-dir"): (
        "data: an argument of the command Welcome's Connect runs (FixCommand.argv), never "
        "shown; its shown source is the command before it"
    ),
    # services/explainability_ops.py (#84): every sentence below is the shell's or data. The
    # phone's lane verdict shows only failing rows' details (remote_server._lane_verdict),
    # whose flags go through detail_advice; the routing row and a proxy's remediation name a
    # command, so asq shows ui_way, or nothing, in their place.
    ("services/explainability_ops.py::deployment_fix", "--target"): (
        "data: returns the command the config row's fix and a proxy's remediation give; asq "
        "shows a remediation only when it names no command (views/explainability.py)"
    ),
    ("services/explainability_ops.py::probe_ingest", "--live"): (
        "data: the probe span's source attribute, sent to the gateway, never shown"
    ),
    **{
        (f"services/explainability_ops.py::{name}", "--proxy-url"): (
            "data: the CLI doctor's proxy row's fix and a proxy's remediation, which asq's "
            "Explainability page shows only when it names no command, and this names one"
        )
        for name in ("_proxy_fix", "_proxy_destination_fix")
    },
    ("services/explainability_ops.py::apply_fixes", "--reinit"): (
        "cli: `explainability doctor --fix`'s own steps, printed at a shell"
    ),
    ("services/explainability_ops.py::apply_fixes", "--yes"): (
        "cli: `explainability doctor --fix`'s own steps, printed at a shell"
    ),
    ("services/explainability_ops.py::apply_fixes", "--target"): (
        "cli: `explainability doctor --fix`'s own steps, printed at a shell"
    ),
    ("services/explainability_ops.py::apply_fixes", "--fix"): (
        "cli: `explainability doctor --fix`'s own steps, printed at a shell"
    ),
    ("services/explainability_ops.py::install_sdk", "pip install"): (
        "cli: the SDK's install, run and said at a shell"
    ),
    ("services/explainability_ops.py::routing_sources", "bind"): (
        "data: a binding source's fix, said by `explainability reset` at a shell; the "
        "Anthropic-routing row gives the reset command instead (tests/"
        "test_explainability_ops_words.py)"
    ),
    ("services/explainability_ops.py::routing_sources", "--unset"): (
        "data: a binding source's fix, said by `explainability reset` at a shell; the "
        "Anthropic-routing row gives the reset command instead (tests/"
        "test_explainability_ops_words.py)"
    ),
    ("services/explainability_ops.py::routing_sources", "binding"): (
        "data: a binding source's fix, said by `explainability reset` at a shell; the "
        "Anthropic-routing row gives the reset command instead (tests/"
        "test_explainability_ops_words.py)"
    ),
}
"""``(path::qualname, what)`` → why a sentence there says it where the app may show it. Kinds:
``agent`` (text an agent reads, and acts on), ``data`` (a value, never said as it is),
``flag-only`` (said only when the CLI's flag of that name was given, a keyword the app never
passes: :func:`test_a_flag_only_sentence_is_one_the_app_never_reaches`), ``cli`` (said only
where the CLI runs it, every call in the CLI's own modules:
:func:`test_what_only_the_cli_says_is_out_of_the_app_s_reach`)."""


# --- the sweep --------------------------------------------------------------------------------

Side = str
"""``app``: the app's own words; ``shown``: words the app may show; ``fix``: a doctor fix the
app shows as it is; ``shell``: a shell's alone."""

Scope = ast.FunctionDef | ast.AsyncFunctionDef | ast.Module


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


def _when(test: ast.expr, flags: set[str]) -> tuple[Side | None, Side | None]:
    """``(the side a test's body is on, the side its else is on)``, each ``None`` when the test
    does not say: ``in_app()`` (or a name set from it) is ``(app, shell)``; ``not`` swaps;
    ``a and b`` says its body when either does, ``a or b`` its else."""
    if (isinstance(test, ast.Call) and _callee(test) == "in_app") or (
        isinstance(test, ast.Name) and test.id in flags
    ):
        return "app", "shell"
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        body, orelse = _when(test.operand, flags)
        return orelse, body
    if isinstance(test, ast.BoolOp):
        sides = [_when(value, flags) for value in test.values]
        if isinstance(test.op, ast.And):
            return next((body for body, _ in sides if body), None), None
        return None, next((orelse for _, orelse in sides if orelse), None)
    return None, None


class _Module:
    """One module, read for what each of its sentences says and where the app may show it."""

    def __init__(self, source: str, rel: str) -> None:
        self.rel = rel
        self.tree = ast.parse(source)
        self.parent: dict[int, ast.AST] = {}
        self.scope: dict[int, Scope] = {}
        self.functions: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
        self._walk(self.tree, self.tree)
        self.defined = {function.name: function for function in self.functions}
        self.values = {id(scope): self._values(scope) for scope in [self.tree, *self.functions]}
        self.flags = {
            target.id
            for node in ast.walk(self.tree)
            if isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Call)
            and _callee(node.value) == "in_app"
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        self.sides: dict[Side, set[int]] = {"shell": set(), "app": set(), "fix": set()}
        self.unread: set[int] = set()
        self._mark()
        self._follow()

    def _walk(self, node: ast.AST, scope: Scope) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            self.functions.append(node)
            scope = node
        self.scope[id(node)] = scope
        for child in ast.iter_child_nodes(node):
            self.parent[id(child)] = node
            self._walk(child, scope)

    def _values(self, scope: Scope) -> dict[str, list[ast.expr]]:
        """What each name is set to in ``scope``: assigned, added to, or appended to; at a
        module's top level, its own statements only."""
        values: dict[str, list[ast.expr]] = defaultdict(list)
        nodes = scope.body if isinstance(scope, ast.Module) else list(ast.walk(scope))
        for node in nodes:
            if isinstance(node, ast.Assign | ast.AugAssign | ast.AnnAssign) and node.value:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if isinstance(target, ast.Name):
                        values[target.id].append(node.value)
            elif (
                isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Call)
                and _callee(node.value) in ADDS
                and isinstance(node.value.func, ast.Attribute)
                and isinstance(node.value.func.value, ast.Name)
            ):
                values[node.value.func.value.id] += node.value.args
        return values

    def _set_to(self, name: str, at: ast.AST) -> list[ast.expr]:
        scope = self.scope.get(id(at), self.tree)
        return self.values[id(scope)].get(name) or self.values[id(self.tree)].get(name, [])

    def text(self, node: ast.AST, depth: int = 0, *, helpers: bool = False) -> str:
        """What ``node`` says where the app shows it: an ``in_app()`` test's or an advice's app
        side, a name's values (each, joined), a command's spelling, and (``helpers``) what a
        function of this module returns; ``X`` for the unknown."""

        def said(inner: ast.AST, deeper: int = depth) -> str:
            return self.text(inner, deeper, helpers=helpers)

        if isinstance(node, ast.Constant):
            return node.value if isinstance(node.value, str) else "X"
        if isinstance(node, ast.JoinedStr):
            return "".join(said(value) for value in node.values)
        if isinstance(node, ast.FormattedValue):
            return said(node.value)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return said(node.left) + said(node.right)
        if isinstance(node, ast.IfExp):
            body, orelse = _when(node.test, self.flags)
            if body == "app" or orelse == "shell":
                return said(node.body)
            if orelse == "app" or body == "shell":
                return said(node.orelse)
            return f"{said(node.body)} | {said(node.orelse)}"
        if isinstance(node, ast.Call):
            return self._call(node, depth, helpers)
        if isinstance(node, ast.Name) and depth < MOST_NAMES:
            set_to = self._set_to(node.id, node)
            return " | ".join(said(value, depth + 1) for value in set_to) or "X"
        if isinstance(node, ast.List | ast.Tuple | ast.Set):
            return " ".join(said(element) for element in node.elts)
        if isinstance(node, ast.GeneratorExp | ast.ListComp | ast.SetComp):
            return said(node.elt)
        return "X"

    def _call(self, call: ast.Call, depth: int, helpers: bool) -> str:
        def said(inner: ast.AST, deeper: int = depth) -> str:
            return self.text(inner, deeper, helpers=helpers)

        callee = _callee(call)
        if callee in ADVICE:
            shown = _argument(call, 1, "app")
            return "" if shown is None else said(shown)
        if callee in SPELLERS:
            return SPELLERS[callee]
        if callee in ("command_line", "words", "line") and call.args:
            line = said(call.args[0])
            return f"rlx {line}" if callee == "words" else line
        if callee in ("fromkeys", "sorted", "list", "tuple", "set", "reversed") and call.args:
            return said(call.args[0])  # the same items, in an order, once each
        if (
            callee == "join"
            and isinstance(call.func, ast.Attribute)
            and isinstance(call.func.value, ast.Constant)
            and isinstance(call.func.value.value, str)
            and call.args
        ):
            glue, joined = call.func.value.value, call.args[0]
            if isinstance(joined, ast.List | ast.Tuple):
                return glue.join(said(element) for element in joined.elts)
            return said(joined)
        if callee == "format" and isinstance(call.func, ast.Attribute):
            return said(call.func.value)
        own = self.defined.get(callee or "") if isinstance(call.func, ast.Name) else None
        if helpers and own is not None and depth < MOST_NAMES:
            returned = [n.value for n in ast.walk(own) if isinstance(n, ast.Return) and n.value]
            return " | ".join(said(value, depth + 1) for value in returned) or "X"
        return "X"

    def _mark(self) -> None:
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
                self.unread.add(id(node.value))  # a docstring
            elif isinstance(node, ast.Compare):
                self.unread |= _ids(node)  # a value compared against: `source == "role binding"`
            elif isinstance(node, ast.Subscript) and getattr(node.value, "id", None) == "Literal":
                self.unread |= _ids(node.slice)  # a type's values
            elif isinstance(node, ast.Call):
                self._mark_call(node)
            elif isinstance(node, ast.IfExp | ast.If):
                body, orelse = _when(node.test, self.flags)
                for side, parts in ((body, node.body), (orelse, node.orelse)):
                    if side is not None:
                        for part in parts if isinstance(parts, list) else [parts]:
                            self.sides[side] |= _ids(part)

    def _mark_call(self, call: ast.Call) -> None:
        callee = _callee(call)
        if callee == "compile":
            self.unread |= _ids(call)
        elif callee in ADVICE:
            self.sides["shell"] |= _ids(_argument(call, 0, "text"))
            self.sides["app"] |= _ids(_argument(call, 1, "app"))
        elif callee in FIXES:
            fix = _argument(call, FIXES[callee], "fix")
            own = _argument(call, None, "ui_fix")
            if own is not None:  # the app shows the row's own ui_fix in the fix's place
                self.sides["app"] |= _ids(own)
                self.sides["shell"] |= _ids(fix)
            elif fix is not None:
                # ui_way turns a fix that names a command into a button or the manager; one
                # that names none, the app shows as it is.
                named = SHELL_LINE.search(self.text(fix, helpers=True)) is not None
                self.sides["shell" if named else "fix"] |= _ids(fix)

    def _follow(self) -> None:
        """A name read on one side alone is that side's, and so is what it is set to (its
        reads in what it is set to aside: ``fix = "…" + fix``, and a read that only tests it:
        ``if parts``, ``len(parts)``, ``parts.append``). A private function every use of which
        is a call on one side returns that side's sentences. To a fixpoint."""
        tested: set[int] = set()
        for node in ast.walk(self.tree):
            if isinstance(node, ast.If | ast.IfExp | ast.While):
                tested |= _ids(node.test)
            elif isinstance(node, ast.Compare) or (
                isinstance(node, ast.Call) and _callee(node) == "len"
            ):
                tested |= _ids(node)
            elif isinstance(node, ast.Call) and _callee(node) in ADDS:
                assert isinstance(node.func, ast.Attribute)
                tested.add(id(node.func.value))
        flows: list[tuple[set[int], list[int]]] = []
        for scope in [self.tree, *self.functions]:
            reads: dict[str, list[int]] = defaultdict(list)
            for node in ast.walk(scope):
                if (
                    isinstance(node, ast.Name)
                    and isinstance(node.ctx, ast.Load)
                    and id(node) not in tested
                ):
                    reads[node.id].append(id(node))
            for name, set_to in self.values[id(scope)].items():
                own = set().union(*(_ids(value) for value in set_to))
                flows.append((own, [read for read in reads[name] if read not in own]))
        uses: dict[str, list[ast.Name]] = defaultdict(list)
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                uses[node.id].append(node)
        for function in self.functions:
            named = uses.get(function.name, [])
            calls = [self.parent[id(use)] for use in named]
            if (
                not named
                or not _private_here(function.name, self.rel)
                or any(
                    not isinstance(call, ast.Call) or call.func is not use
                    for call, use in zip(calls, named, strict=True)
                )
            ):
                continue  # public, used elsewhere, or handed on by reference: not followed
            returned = [n.value for n in ast.walk(function) if isinstance(n, ast.Return)]
            flows.append(
                (set().union(*(_ids(value) for value in returned)), [id(c) for c in calls])
            )
        changed = True
        while changed:
            changed = False
            for carried, read_at in flows:
                for side in self.sides.values():
                    if read_at and all(read in side for read in read_at):
                        new = carried - side
                        side |= new
                        changed |= bool(new)
                        break

    def side(self, node: ast.AST) -> Side | None:
        """The side ``node`` is on: the app's own, a fix shown as it is, shown, or ``None`` for
        a shell's alone or what nobody reads."""
        if id(node) in self.unread:
            return None
        for side in ("app", "shell", "fix"):
            if id(node) in self.sides[side]:
                return None if side == "shell" else side
        return "shown"

    def sentences(self) -> Iterator[tuple[ast.AST, str]]:
        """Each sentence: a string, f-string or ``+`` of them that no larger one holds, with
        the qualname around it."""
        joined = (ast.JoinedStr, ast.FormattedValue)

        def holds(node: ast.AST) -> bool:
            return isinstance(node, joined) or (
                isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add)
            )

        for node in ast.walk(self.tree):
            if not (
                (isinstance(node, ast.Constant) and isinstance(node.value, str))
                or isinstance(node, ast.JoinedStr)
                or (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add))
            ):
                continue
            up = self.parent.get(id(node))
            if up is not None and holds(up):
                continue
            yield node, self._qualname(node)

    def _qualname(self, node: ast.AST) -> str:
        names: list[str] = []
        at: ast.AST | None = node
        while at is not None:
            if isinstance(at, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                names.append(at.name)
            at = self.parent.get(id(at))
        return ".".join(reversed(names)) or "<module>"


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
    """Whether ``name`` is a private function no other module of the package names."""
    return name.startswith("_") and not any(
        name in names for where, names in _named_in().items() if where != rel
    )


def _said_in(source: str, rel: str) -> Iterator[tuple[str, str, int, Side]]:
    """``(path::qualname, what, line, side)`` for each bind word, flag or shell line a sentence
    of ``source`` says where the app may show it. A sentence with no space is an id, a key or
    an argument alone, never said."""
    module = _Module(source, rel)
    for node, qualname in module.sentences():
        side = module.side(node)
        if side is None:
            continue
        said = module.text(node)
        if not re.search(r"\s", said):
            continue
        for pattern in SAID:
            for match in pattern.finditer(said):
                yield f"{rel}::{qualname}", match.group(0).lower(), getattr(node, "lineno", 0), side


@functools.cache
def _said() -> tuple[tuple[str, str, int, Side], ...]:
    return tuple(found for rel in SWEPT for found in _said_in((SRC / rel).read_text("utf-8"), rel))


def _explained(where: str, word: str, side: Side) -> bool:
    """Whether a sentence the app may show says ``word`` for a reason: :data:`ALLOWED`'s; or a
    shell line where the R13 guard (``tests/test_shell_advice.py``) allows its function's spelt
    commands, with why (an agent's text, data, a command only the CLI runs). Never on the app's
    side, and never in a fix the app shows as it is."""
    if side == "app":
        return False
    if (where, word) in ALLOWED:
        return True
    return side == "shown" and SHELL_LINE.match(word) is not None and where in SPELT_ALLOWED


def test_no_service_sentence_the_app_shows_says_binding_a_flag_or_a_shell_line() -> None:
    """The app's side never; a fix the app shows as it is, or another sentence, only where
    :func:`_explained` says why."""
    unsaid = sorted(
        {
            f"{where}:{line}: {word!r} ({side})"
            for where, word, line, side in _said()
            if not _explained(where, word, side)
        }
    )
    assert unsaid == []


def test_every_allowance_is_still_needed() -> None:
    """No stale entry: one that outlives its sentence lets a new one there through unseen."""
    needed = {(where, word) for where, word, _, side in _said() if side != "app"}
    assert sorted(set(ALLOWED) - needed) == []


def test_every_allowance_names_its_kind() -> None:
    kinds = ("agent:", "data:", "flag-only:", "cli:")
    assert [key for key, why in ALLOWED.items() if not why.startswith(kinds)] == []


def _mentions(tree: ast.AST, names: set[str], unread: set[int]) -> Iterator[str]:
    """The function around each mention of ``names`` in ``tree``: a name or an attribute, an
    import's alias, or the name as a string (not a docstring)."""

    def visit(node: ast.AST, around: str) -> Iterator[str]:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            around = node.name
        if (
            (isinstance(node, ast.Name) and node.id in names)
            or (isinstance(node, ast.Attribute) and node.attr in names)
            or (isinstance(node, ast.alias) and node.name.rsplit(".", 1)[-1] in names)
            or (isinstance(node, ast.Constant) and node.value in names and id(node) not in unread)
        ):
            yield around
        for child in ast.iter_child_nodes(node):
            yield from visit(child, around)

    yield from visit(tree, "<module>")


def _imports() -> dict[str, set[str]]:
    """What each module of the package imports of it, as paths under ``src/aisquare``: an
    ``import``, a ``from … import`` (absolute or relative; a submodule by its name too), a
    module's dotted name as a string (``importlib``), each with the packages whose
    ``__init__`` its import runs on the way. Anywhere in the module, a function's body too."""
    named: dict[str, str] = {}
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        parts = ["aisquare", *rel.removesuffix(".py").split("/")]
        named[".".join(parts[:-1] if parts[-1] == "__init__" else parts)] = rel

    def runs(dotted: str) -> set[str]:
        parts = dotted.split(".")
        return {named[d] for i in range(1, len(parts) + 1) if (d := ".".join(parts[:i])) in named}

    graph: dict[str, set[str]] = {}
    for dotted, rel in named.items():
        package = dotted.split(".") if rel.endswith("__init__.py") else dotted.split(".")[:-1]
        found: set[str] = set()
        for node in ast.walk(ast.parse((SRC / rel).read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                found |= {m for alias in node.names for m in runs(alias.name)}
            elif isinstance(node, ast.ImportFrom):
                base = package[: len(package) - node.level + 1] if node.level else []
                module = ".".join([*base, *([node.module] if node.module else [])])
                found |= runs(module)
                found |= {m for alias in node.names for m in runs(f"{module}.{alias.name}")}
            elif isinstance(node, ast.Constant) and node.value in named:
                found |= runs(node.value)
        graph[rel] = found - {rel}
    return graph


def _reached(graph: dict[str, set[str]], starts: list[str]) -> dict[str, str]:
    """Each module ``starts`` import, directly or through others, to the one that imports it."""
    reached: dict[str, str] = {}
    todo = list(starts)
    while todo:
        here = todo.pop()
        for there in graph[here] - reached.keys() - set(starts):
            reached[there] = here
            todo.append(there)
    return reached


def test_what_only_the_cli_says_is_out_of_the_app_s_reach() -> None:
    """A ``cli`` allowance is proven by every mention of its function anywhere in the package:
    an import of it (under any alias), a reference to it (called, or handed on uncalled), or
    its name as a string (``getattr``). Each is in the CLI's own modules (``cli/``, never
    ``cli/ui``), or inside another ``cli`` function of its own module (reviewer #5417: a proof
    by ``ops.``-qualified calls let a from-import elsewhere through). The by-name call graph
    the shell advice guard reads cannot prove it: it joins asq's Doctor to the CLI's
    ``explainability doctor`` through the one name ``doctor``.

    And no module of the app's (``cli/ui``) or the services' (the phone's server among them)
    imports a CLI module that mentions one, directly or through others (reviewer #5460): asq
    imports some of ``cli/`` (``views/agent.py``, ``cli/fleet.py``)."""
    cli = {
        (where.split("::")[0], where.split("::")[1].split(".")[-1])
        for (where, _), why in ALLOWED.items()
        if why.startswith("cli:")
    }
    assert cli == {
        ("services/explainability_ops.py", "apply_fixes"),
        ("services/explainability_ops.py", "install_sdk"),
    }
    names = {name for _, name in cli}
    homes = {home for home, _ in cli}
    mentions: list[tuple[str, str]] = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        unread = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}  # docstrings
        mentions += [(rel, around) for around in _mentions(tree, names, unread)]
    cli_modules = {
        rel for rel, _ in mentions if rel.startswith("cli/") and not rel.startswith("cli/ui/")
    }
    assert "cli/explainability.py" in cli_modules, "the premise: the CLI is what calls them"
    outside = sorted(
        f"{rel}::{around}"
        for rel, around in mentions
        if rel not in cli_modules and not (rel in homes and around in names)
    )
    assert outside == []
    graph = _imports()
    starts = sorted(rel for rel in graph if rel.startswith(("cli/ui/", "services/")))
    reached = _reached(graph, starts)
    assert "cli/fleet.py" in _reached(graph, ["cli/ui/views/agent.py"]), "the premise: it sees"
    assert reached.keys() > {"core/program.py", "cli/fleet.py", "cli/watch.py", "cli/common.py"}
    imported = sorted(f"{rel} (by {reached[rel]})" for rel in cli_modules & reached.keys())
    assert imported == []


def test_a_flag_only_sentence_is_one_the_app_never_reaches() -> None:
    """A ``flag-only`` sentence is said only when the CLI's flag of that name was given: neither
    the app nor the phone's server (``services/remote_*``) passes a keyword of that name
    (``--board-context`` is ``board_context=``) anywhere."""
    keywords = {
        word.lstrip("-").replace("-", "_")
        for (_, word), why in ALLOWED.items()
        if why.startswith("flag-only:")
    }
    assert keywords == {"board_context", "forget"}
    callers = [*sorted(UI.rglob("*.py")), *sorted((SRC / "services").glob("remote_*.py"))]
    passed = {
        (path.relative_to(SRC).as_posix(), kw.arg)
        for path in callers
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
def by_not(role):
    return "the role's binding" if not prog.in_app() else "the role's preset, --bin"
def by_and(role, x):
    return "in app, --bin" if prog.in_app() and x else "either, --all"
def a_row():
    fix = "run it with --all"
    fix += "; or unbind it"
    return _warn("role bindings", "the detail says --chrome", fix)
def a_named_fix():
    fix = f"keep a copy, report `{prog.word()} --version`"
    return _fail("store", "the detail", fix)
def a_copy_fix():
    return _fail("store", "the detail", f"keep a copy ({line(['cp', 'a', 'b'])}) and wait")
def a_plain_fix(path):
    return _fail("store", "the detail", f"keep a copy of {path} and pass --keep")
def an_own_fix():
    return _warn("x", "the detail", "copy it --by-hand", ui_fix="it bound --nothing")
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
def _by_reference():
    return "pass --late"
def handed_on():
    prog.shell_advice(_by_reference())
    return sorted(items, key=_by_reference)
def bare_flags(n):
    flag = "--bin"
    raise FleetError(f"pass {flag}" + " or " + "--agent" + " ".join(["", "--model"]))
def a_line(pane):
    raise FleetError(f"rename it: `tmux -S {pane} rename-window`, or `fleet ls`")
"""


def test_the_sweep_reads_each_side_what_a_name_carries_and_each_shell_line() -> None:
    """Each side as its call or test says (``not``, ``and`` too); a doctor fix as the app shows
    it (its own ``ui_fix``, a button for one naming a command, else as it is); a name, a list
    built up and what a private function returns, as far as what reads them; never a public
    function, or one handed on by reference; a bare flag joined into a sentence; a shell line."""
    found = {
        (where.split("::")[1], word, side)
        for where, word, _, side in _said_in(SWEEP_SAMPLE, "sample.py")
    }
    assert found == {
        ("_by_reference", "--late", "shown"),  # handed on by reference: not followed
        ("_said_anywhere", "--bin", "shown"),  # returned to a FleetError
        ("a_line", "`fleet ls`", "shown"),
        ("a_line", "tmux -s", "shown"),
        ("a_plain_fix", "--keep", "fix"),  # a fix naming no command: shown as it is
        ("a_row", "--all", "fix"),
        ("a_row", "unbind", "fix"),
        ("a_row", "--chrome", "shown"),  # its detail
        ("a_row", "bindings", "shown"),  # its name, which the Doctor shows
        ("an_own_fix", "bound", "app"),  # the row's own ui_fix is the app's
        ("an_own_fix", "--nothing", "app"),
        ("bare_flags", "--agent", "shown"),
        ("bare_flags", "--bin", "shown"),
        ("bare_flags", "--model", "shown"),
        ("both", "binding", "shown"),  # a variable the app's side reads too
        ("by_and", "--all", "shown"),  # `in_app() and x` may be false in the app too
        ("by_and", "--bin", "app"),
        ("by_not", "--bin", "app"),  # `not in_app()`: the else is the app's
        ("public_helper", "--force", "shown"),  # public: called from anywhere
        ("refuse", "--bin", "shown"),
        ("refuse", "binding", "shown"),
        ("said", "bound", "app"),
    }, "a_named_fix and a_copy_fix name a command (`rlx --version`, `cp a b`): ui_way's"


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


def test_the_app_s_doctor_says_no_binding_no_flag_and_no_shell_line(
    in_the_app_s_doctor: Callable[[bool], None],
) -> None:
    """Every row of this home's report as the app shows it: each detail as it is, and what rlx
    has in place of a fix (``ui_way``: its ui_fix, a button, the manager, or a fix naming no
    command as it is). A row's name is its key (``asq instances``, the shell advice guard's
    data allowance; a preset's, ``shown_name``'s)."""
    in_the_app_s_doctor(True)
    rows = diagnostics.doctor()
    assert rows, "the doctor ran"
    shown = [
        f"{row.name}: {text}"
        for row in rows
        for text in (row.detail, ui_way(row, {}) or "")
        if any(pattern.search(text) for pattern in SAID)
    ]
    assert shown == []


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


# --- round 2 (reviewer #5120): a fix shown as it is, any shell line, the rename toast ----------


@pytest.mark.parametrize(
    "line",
    [
        "keep a copy (cp /x/rlx.db /x/rlx.db.bak)",
        "with the output of `aisquare --version`",
        "or `rlx -h`",
        "`fleet ls`, `tell` and `stop` are unaffected",
        "hidden from `project list --all`",
        "`tmux -S /tmp/s rename-window -t %1 x` does that",
        "with no agent running: tmux -L asq kill-server",
        "shadows `python -m aisquare` run from here",
        "use `python3 -P -m aisquare`",
    ],
)
def test_the_doctor_s_command_pattern_knows_any_shell_line(line: str) -> None:
    """``names_a_command`` knew ``<program> <command>`` and a few installers: a fix naming a
    copy or ``rlx --version`` was shown in the app as it is (reviewer #5120)."""
    assert doctor_view.names_a_command(line), line


@pytest.mark.parametrize(
    "words",
    [
        "rlx's own runs are not affected",
        "the tmux server is not running",
        "tmux list-panes could not be reached",
        "copy it by hand",
        "add `gate = false` under [captain]",
        "the python package of the same name",
        "rlx — Delegate. Relax.",
        "a well-known rlx-made folder",
    ],
)
def test_the_doctor_s_command_pattern_leaves_plain_words_alone(words: str) -> None:
    assert not doctor_view.names_a_command(words), words


def test_the_database_row_s_fix_is_rlx_s_own_words_in_the_app_and_the_copy_at_a_shell(
    monkeypatch: pytest.MonkeyPatch, in_the_app_s_doctor: Callable[[bool], None]
) -> None:
    """Reviewer #5120, live: the database row's fix named ``cp …/rlx.db …bak`` and ``aisquare
    --version`` in the app, as ``ui_way`` showed a fix naming no command it knew as it is.
    The row has its own ui_fix now; the shell's fix is byte for byte, and names a command."""
    from aisquare.core import paths
    from aisquare.core.store import SqliteStore
    from aisquare.services import install_route

    open_store().close()
    monkeypatch.setattr(SqliteStore, "missing_schema", lambda self: ["index ix_probe"])
    database = paths.db_path()
    keep = install_route.command_line(["cp", str(database), f"{database}.bak"])
    issues = "https://github.com/AISquare-Studio/rlx/issues"

    shell = diagnostics._check_database()
    in_the_app_s_doctor(True)
    app = diagnostics._check_database()

    assert shell.fix is not None and shell.fix.endswith(
        "The history in it is intact, so do not move it aside: keep a copy "
        f"({keep}), with {database.name}-wal and {database.name}-shm beside it when they are "
        "there, as the newest writes are in them, and report this line, with the output of "
        f"`{prog.word()} --version`, at {issues}"
    ), shell.fix
    assert doctor_view.names_a_command(shell.fix), "never shown as it is"
    assert app.fix == shell.fix, "the manager is handed the shell's fix whole"
    way = ui_way(app, {})
    assert way == app.ui_fix
    assert way is not None and way.endswith(
        f"keep a copy of {database}, with {database.name}-wal and {database.name}-shm beside it "
        "when they are there, as the newest writes are in them, and report this row, with the "
        f"version of rlx you run, at {issues}"
    ), way
    assert not doctor_view.names_a_command(way) and not FLAG.search(way), way


def test_the_self_invocation_row_names_no_module_run_in_the_app(
    tmp_path: Path, in_the_app_s_doctor: Callable[[bool], None]
) -> None:
    (tmp_path / "aisquare.py").write_text("", encoding="utf-8")

    shell = diagnostics._check_self_invocation(tmp_path).detail
    in_the_app_s_doctor(True)
    app = diagnostics._check_self_invocation(tmp_path).detail

    assert shell == (
        f"aisquare.py in {tmp_path} shadows `python -m aisquare` run from here (the cwd goes "
        "first on sys.path); rlx's own re-invocations pass -P and are fine"
    )
    assert app == (
        f"aisquare.py in {tmp_path} shadows rlx's package for a Python module run started in "
        "this folder; rlx's own runs are not affected"
    )


def _both_said(make: Callable[[], str | None]) -> tuple[str | None, str | None]:
    """``(at a shell, in the app)``: what ``make`` returns, as each says it."""
    shell = make()
    prog.enter_app()
    try:
        return shell, make()
    finally:
        prog.leave_app()


def test_a_rename_tmux_refused_names_no_tmux_line_and_no_command_in_the_app(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reviewer #5120: the rename toast (``relabel``'s note, app.py's toast) named ``tmux -S …
    rename-window -t …`` and ``fleet ls``, ``tell``, ``stop`` and ``reap``."""
    from aisquare.core.tmux import TmuxError
    from tests.test_fleet_service import _coder

    coder = _coder(project, label="coder-1")

    def refusing(pane_id: str, name: str) -> None:
        raise TmuxError("no server running on /tmp/tmux-1000/asq")

    monkeypatch.setattr(tmux, "rename_window", refusing)
    [shell] = fleet_service.relabel(project, "coder-1", "login fix").notes
    prog.enter_app()
    try:
        [app] = fleet_service.relabel(project, "login-fix", "auth work").notes
    finally:
        prog.leave_app()

    told = "but tmux could not rename its window (no server running on /tmp/tmux-1000/asq)"
    assert shell.startswith(f"the label is login-fix, {told} — `tmux -"), shell
    assert shell.endswith(
        f" rename-window -t {coder.pane_id} login-fix` does that. `fleet ls`, `tell`, `stop` "
        "and `reap` are unaffected — they address panes by id"
    ), shell
    assert app == (
        f"the label is auth-work, {told} — rlx still reaches the agent by its pane, so telling "
        "it, stopping it and the fleet's list are unaffected"
    )


def test_a_paused_agent_s_rename_refusal_says_resume_in_the_app(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    """The agent view's rename (``relabel_refusal``) of a paused agent said `fleet resume`."""
    from datetime import UTC, datetime

    from tests.test_fleet_service import _coder

    now = datetime.now(UTC)
    paused = _coder(project, label="coder-1").model_copy(update={"ended_at": now, "paused_at": now})

    shell, app = _both_said(lambda: fleet_service.relabel_refusal(paused))

    said = "coder-1 is paused — only a running agent is renamed; "
    tail = " brings it back under this label, and it can be renamed then"
    assert shell == f"{said}`fleet resume`{tail}"
    assert app == f"{said}Resume{tail}"


def test_a_window_whose_place_cannot_be_recorded_names_no_command_in_the_app(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aisquare.core import launch_seal

    monkeypatch.setattr(launch_seal, "placed", lambda agent_id, window: "disk full")

    shell, app = _both(lambda: fleet_service.spawn(project, "coder", worktree=False))

    said = (
        "its launch record could not say where its window is (disk full) — its tmux window was "
        "killed rather than left where "
    )
    assert shell == f"{said}no `fleet tell` or `fleet stop` could reach it"
    assert app == f"{said}rlx could not reach it to tell or stop it"


def test_a_launch_record_that_cannot_be_written_names_no_command_in_the_app() -> None:
    shell, app = _both_said(lambda: fleet_service._unrecorded_refusal("disk full"))
    said = (
        "its launch record could not be written (disk full) — no agent is started without "
        "one: it holds what a restart or a switch runs, and the pane "
    )
    assert shell == f"{said}`fleet tell` types into and `fleet stop` kills"
    assert app == f"{said}rlx tells and stops"


def test_a_first_message_not_yet_taken_names_no_listing_in_the_app(
    tmux: FakeTmux,  # noqa: F811
    clock: Any,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    """The spawn's note when no turn starts on its first message in its wait (a spawn's toast
    in the app) said "`fleet ls` says `attention`"."""

    def note_of(label: str) -> str:
        receipt = fleet_service.spawn(
            project, "coder", worktree=False, prompt="go", ack_wait=45.0, label=label
        )
        [said] = [n for n in receipt.notes if n.startswith("no turn has started")]
        return said

    shell, app = _both_said(lambda: note_of("coder-shell" if not prog.in_app() else "coder-app"))

    assert shell == (
        "no turn has started on its first message yet — `fleet ls` says `attention` if it is "
        "still waiting in 45 s"
    )
    assert app == (
        "no turn has started on its first message yet — its row says attention if it is still "
        "waiting in 45 s"
    )


def test_the_captured_projects_row_names_no_listing_in_the_app(
    tmp_path: Path, project_capture: None, in_the_app_s_doctor: Callable[[bool], None]
) -> None:
    """The projects row (capture on) said "hidden from the sidebar and `project list`"."""
    from aisquare.core.store import store_session

    with store_session() as store:
        store.ensure_project(ProjectInfo(id="prj_one", root=tmp_path / "one"))
        store.ensure_project(ProjectInfo(id="prj_two", root=tmp_path / "two"))

    [shell] = diagnostics._check_captured_projects()
    in_the_app_s_doctor(True)
    [app] = diagnostics._check_captured_projects()

    said = "2 captured directories hidden from the sidebar"
    why = " (a hooked session ran there; nothing added it on purpose)"
    assert shell.detail.startswith(f"{said} and `project list`{why} — see them: "), shell.detail
    assert app.detail == f"{said}{why}", app.detail


# --- round 3 (tester #5136): the whole Doctor page in the app ---------------------------------


class _DoctorHost(App[None]):
    def __init__(self, view: doctor_view.DoctorView) -> None:
        super().__init__()
        self.view = view

    def compose(self) -> ComposeResult:
        yield self.view


def _page_said(view: doctor_view.DoctorView) -> list[str]:
    """Every line the Doctor page shows: each title, detail and fix way (its report and its
    fold), each button's label, each tooltip, the fold's title."""
    said: list[str] = []
    for widget in view.query("*"):
        if isinstance(widget, Button):
            said.append(str(widget.label))
        elif isinstance(widget, Static):
            said.append(str(widget.render()))
        if isinstance(widget, Collapsible):
            said.append(str(widget.title))
        if widget.tooltip is not None:
            said.append(str(widget.tooltip))
    return [line for text in said for line in text.splitlines() if line.strip()]


@pytest.mark.parametrize("manager", [None, "api's manager"], ids=["no-manager", "a-manager"])
def test_the_whole_doctor_page_in_the_app_names_no_command(
    tmp_path: Path,
    manager: str | None,
    in_the_app_s_doctor: Callable[[bool], None],
) -> None:
    """Tester #5136 on #79's round 2: the app's Doctor named a command in one row title,
    ``asq instances`` (asq is a console script). This home's whole report on the machine
    Doctor page, every title, detail, fix, button and tooltip, passes ``names_a_command``;
    the row's key, the CLI's doctor and ``--json`` keep the name."""
    in_the_app_s_doctor(True)
    rows = diagnostics.doctor()
    assert "asq instances" in {row.name for row in rows}, "the premise: the row is there"

    async def drive() -> list[str]:
        view = doctor_view.DoctorView(
            cwd=tmp_path,
            machine=True,
            refresh=lambda cwd: rows,
            update_refusal=lambda: None,
            manager=lambda cwd: manager,
        )
        host = _DoctorHost(view)
        async with host.run_test(size=(140, 60)) as pilot:
            view.show(rows)
            update = view.query_one("#doctor-update", Button)
            await pause_until(pilot, lambda: not update.disabled, what="Update offered")
            return _page_said(view)

    said = asyncio.run(drive())
    assert [line for line in said if doctor_view.names_a_command(line)] == []
    assert "rlx windows open: no rlx is running on this home" in " ".join(said), said
    assert doctor_view.shown_name("asq instances") == "rlx windows open"
    row = next(row for row in rows if row.name == "asq instances")
    assert ask_text(row).startswith("rlx's doctor: its asq instances check"), "the key, unchanged"
