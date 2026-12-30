"""Every message rlx types into an agent's pane takes one step, ``delivery.paste``, where the one
check of a line the agent takes as its own command is enforced (``delivery.typed_command``).

Manager on #110's round-4 reopen, blocker 1: the check sat in ``fleet.tell``, a spawn's and a
restart's prompt and quiet compaction's line, and the remote's ``prompt`` and ``interrupt``
modes typed past it (``remote_actions.action_paste``), as the captain's paste and its brain's
did: a told ``/auto`` opened Kimi Code's mode picker, and the next ``ok`` chose Never Ask. So no
code under ``src/aisquare`` asks tmux to paste but ``delivery.paste``; and the few that key
text in as typed (``send_literal``) are listed here with what they type, none a message.
"""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "aisquare"

PASTES_OF_THEIR_OWN = {
    "services/delivery.py::paste": "the one step: it asks typed_command first",
    "cli/ui/terminal.py::TerminalPane._over_pipe": "the human's own paste in asq's terminal",
    "cli/ui/terminal.py::TerminalPane._polled": "the human's own paste in asq's terminal",
}
"""Where tmux is asked to paste, each with whose text it is."""

KEYED_AS_TYPED = {
    "cli/ui/terminal.py::TerminalPane._over_pipe": "the human's own keys in asq's terminal",
    "cli/ui/terminal.py::TerminalPane._polled": "the human's own keys in asq's terminal",
    "services/fleet.py::PlacedPane.type_line": "its agent's own exit command (`fleet stop`)",
    "services/tmux_panes.py::adopt": "its agent's own exit command",
    "services/remote_needs.py::_needs_send": "the phone holder's answer to the dialog it shows",
    "services/remote_server.py::live_writes.write_send_keys": "the phone holder's keys pad",
}
"""Where text is keyed in as typed (``send_literal``), each with what it is: no message."""


def _calls(attr: str) -> dict[str, list[int]]:
    """Every ``<x>.<attr>(…)`` under ``src/aisquare`` but ``delivery.<attr>(…)``, by the module
    and the function it is in."""
    found: dict[str, list[int]] = {}
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()

        def visit(node: ast.AST, where: str, rel: str = rel) -> None:
            for child in ast.iter_child_nodes(node):
                inner = where
                if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                    inner = f"{where}.{child.name}" if where else child.name
                if (
                    isinstance(child, ast.Call)
                    and isinstance(child.func, ast.Attribute)
                    and child.func.attr == attr
                    and not (
                        isinstance(child.func.value, ast.Name) and child.func.value.id == "delivery"
                    )
                ):
                    found.setdefault(f"{rel}::{where}", []).append(child.lineno)
                visit(child, inner)

        visit(ast.parse(path.read_text(encoding="utf-8")), "")
    return found


def test_no_message_is_pasted_but_through_the_one_step() -> None:
    assert sorted(_calls("paste")) == sorted(PASTES_OF_THEIR_OWN), (
        "paste through delivery.paste(server, pane, text, agent=…), or list it with whose text "
        "it is"
    )


def test_what_is_keyed_in_as_typed_is_no_message() -> None:
    assert sorted(_calls("send_literal")) == sorted(KEYED_AS_TYPED), (
        "a message goes through delivery.paste; list a key-in with what it types"
    )


def test_the_tell_paths_of_the_reopen_take_it() -> None:
    """The paths the reopen named reach ``delivery.paste`` (with the pane's recorded agent): the
    two deliveries, the remote's paste, the captain's paste and its brain's line, and the
    fleet's tell, typed prompt (a spawn's, a restart's, a hand-off's), quiet compaction's line
    and its pane's own two."""
    for rel, function in (
        ("services/delivery.py", "deliver_typed"),
        ("services/delivery.py", "type_then_enter"),
        ("services/remote_actions.py", "action_paste"),
        ("services/captain/actions.py", "_paste"),
        ("services/captain/brain.py", "_type"),
        ("services/fleet.py", "tell"),
        ("services/fleet.py", "_typed_prompt"),
        ("services/fleet.py", "_delivered_line"),
        ("services/fleet.py", "deliver_typed"),
        ("services/fleet.py", "type_then_enter"),
    ):
        tree = ast.parse((SRC / rel).read_text(encoding="utf-8"))
        body = next(
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == function
        )
        calls = [
            node
            for node in ast.walk(body)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute | ast.Name)
            and (node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id)
            in {"paste", "type_then_enter", "deliver_typed"}
        ]
        assert calls, f"{rel}::{function} types nothing"
        assert all(any(kw.arg == "agent" for kw in call.keywords) for call in calls), (
            f"{rel}::{function} types without the pane's agent"
        )
