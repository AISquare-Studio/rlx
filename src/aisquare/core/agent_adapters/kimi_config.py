"""Kimi Code's own files in its home, read and written for its adapter (``kimi.py``).

Its ``config.toml`` holds its hooks as ``[[hooks]]`` tables (``event``, ``matcher``,
``command``, ``timeout`` in seconds: a strict schema, read on 2.9.0) beside every other
setting it has; :class:`KimiHooksFile` reads and writes them as the document
``core.agents`` edits, and keeps the rest of the file's text as it was. Its ``tui.toml``
and ``config.toml`` take the switches a launch sets where the operator set none
(:func:`with_defaults`), and its ``mcp.json`` the servers it starts (:func:`with_servers`).
"""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Iterable, Mapping
from typing import Any

import tomli_w

#: A ``[[hooks]]`` header line, and any table header at all (what ends one).
_HOOKS_HEADER = re.compile(r"^\s*\[\[\s*hooks\s*\]\]\s*(#.*)?$")
_ANY_HEADER = re.compile(r"^\s*\[")
#: The keys of a ``[[hooks]]`` table, in the order its documentation writes them.
_ORDER = ("event", "matcher", "command", "timeout")


def _loads(text: str) -> dict[str, Any]:
    try:
        return tomllib.loads(text) if text.strip() else {}
    except (tomllib.TOMLDecodeError, RecursionError) as exc:
        raise ValueError(f"it is not valid TOML ({exc})") from exc


class KimiHooksFile:
    """``config.toml``'s ``[[hooks]]`` as the shared hooks document
    (``types.AgentHooksFile``): each table one group of one handler under its event, the
    group's ``matcher`` the table's, the handler ``{"type": "command", "command", "timeout"}``.
    Written back, a table the document still holds stays where it is, as written (its
    comments too), one it no longer holds is taken out, and a new one is appended, so a
    connect and a disconnect give the operator's file back as it was; where that would
    reorder one event's hooks, every table is taken out and the document's appended in its
    order. A file whose hooks are not ``[[hooks]]`` tables is refused, never rewritten."""

    def read(self, text: str) -> dict[str, Any]:
        data = _loads(text)
        tables = data.pop("hooks", None)
        if tables is None:
            return data
        if not isinstance(tables, list) or not all(isinstance(t, dict) for t in tables):
            raise ValueError("its hooks are not [[hooks]] tables")
        grouped: dict[str, list[dict[str, Any]]] = {}
        for table in tables:
            event = table.get("event")
            if not isinstance(event, str) or not event:
                raise ValueError("a [[hooks]] table names no event")
            handler = {"type": "command"}
            handler.update({k: v for k, v in table.items() if k not in ("event", "matcher")})
            group: dict[str, Any] = {"hooks": [handler]}
            if "matcher" in table:
                group["matcher"] = table["matcher"]
            grouped.setdefault(event, []).append(group)
        data["hooks"] = grouped
        return data

    def write(self, text: str, settings: Mapping[str, Any]) -> str:
        before = _loads(text)
        others = {key: value for key, value in settings.items() if key != "hooks"}
        tables = list(_tables(settings.get("hooks")))
        crlf = "\r\n" in text
        if others == {key: value for key, value in before.items() if key != "hooks"}:
            lines = text.splitlines(keepends=True)
            kept, added = _in_place(lines, tables)
            if _by_event(_loads(kept).get("hooks", []) + added) != _by_event(tables):
                # Kept where they were, one event's hooks would run in another order.
                kept, added = "".join(_without_hook_tables(lines)), tables
        else:  # another setting changed too: written whole, as the shared writers never do
            kept, added = tomli_w.dumps(others), tables
        blocks = ["[[hooks]]\n" + tomli_w.dumps(table) for table in added]
        body = kept.rstrip()
        if blocks:
            body = (body + "\n\n" if body else "") + "\n".join(blocks)
        body = body + "\n" if body else ""
        if crlf:
            body = body.replace("\r\n", "\n").replace("\n", "\r\n")
        after = _loads(body)
        if (
            _by_event(after.get("hooks", [])) != _by_event(tables)
            or {key: value for key, value in after.items() if key != "hooks"} != others
        ):
            raise ValueError("its hooks are not all [[hooks]] tables aisquare can rewrite")
        return body


def _by_event(tables: Iterable[Mapping[str, Any]]) -> dict[str, list[Mapping[str, Any]]]:
    """``tables`` grouped by event, in order: what Kimi Code runs, and in which order."""
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for table in tables:
        grouped.setdefault(str(table.get("event")), []).append(table)
    return grouped


def _in_place(lines: list[str], tables: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """The text of ``lines`` with each ``[[hooks]]`` block whose table is still wanted kept
    where it is, as written (its comments too), and each other one taken out; and the wanted
    tables no block holds, to append."""
    wanted = list(tables)
    out: list[str] = []
    block: list[str] | None = None

    def close() -> None:
        if block is None:
            return
        try:
            found = tomllib.loads("".join(block)).get("hooks", [None])[0]
        except (tomllib.TOMLDecodeError, RecursionError, IndexError, AttributeError):
            found = None
        if found in wanted:
            wanted.remove(found)
            out.extend(block)

    for line in lines:
        if _HOOKS_HEADER.match(line):
            close()
            block = [line]
        elif block is not None and _ANY_HEADER.match(line):
            close()
            block = None
            out.append(line)
        elif block is not None:
            block.append(line)
        else:
            out.append(line)
    close()
    return "".join(out), wanted


def _tables(hooks: object) -> Iterable[dict[str, Any]]:
    """The shared document's ``hooks`` as ``[[hooks]]`` tables, event by event, in order."""
    if not isinstance(hooks, Mapping):
        return
    for event, groups in hooks.items():
        for group in groups if isinstance(groups, list) else ():
            if not isinstance(group, Mapping):
                continue
            for handler in group.get("hooks") or ():
                if not isinstance(handler, Mapping):
                    continue
                table: dict[str, Any] = {"event": event}
                if group.get("matcher") is not None:
                    table["matcher"] = group["matcher"]
                for key, value in handler.items():
                    if key != "type" and value is not None:
                        table[key] = value
                yield {
                    **{key: table[key] for key in _ORDER if key in table},
                    **{key: value for key, value in table.items() if key not in _ORDER},
                }


def _without_hook_tables(lines: list[str]) -> Iterable[str]:
    inside = False
    for line in lines:
        if _HOOKS_HEADER.match(line):
            inside = True
            continue
        if inside and _ANY_HEADER.match(line):
            inside = False
        if not inside:
            yield line


def with_defaults(text: str, defaults: Mapping[str, Any]) -> tuple[str, tuple[str, ...]]:
    """``text`` (a TOML file of Kimi Code's) with each top-level key of ``defaults`` it does
    not set, each put before its first table so it stays top-level, and the keys it already
    set (the operator's choice, left as it is). ``ValueError`` for a file that is no TOML."""
    data = _loads(text)
    missing = {key: value for key, value in defaults.items() if key not in data}
    kept = tuple(key for key in defaults if key in data)
    if not missing:
        return text, kept
    crlf = "\r\n" in text
    lines = text.replace("\r\n", "\n").splitlines(keepends=True)
    at = next((n for n, line in enumerate(lines) if _ANY_HEADER.match(line)), len(lines))
    head = "".join(lines[:at])
    if head and not head.endswith("\n"):
        head += "\n"
    added = tomli_w.dumps(missing)
    tail = "".join(lines[at:])
    body = head + added + ("\n" + tail if tail else "")
    if crlf:
        body = body.replace("\n", "\r\n")
    if _loads(body) != {**data, **missing}:
        raise ValueError("its top-level settings cannot be added to")
    return body, kept


def with_servers(text: str, servers: Mapping[str, Any]) -> str:
    """``mcp.json``'s text with ``servers`` in its ``mcpServers``, each of the same name
    replaced, every other server and key as it was. ``ValueError`` for a file that is no
    JSON object or whose ``mcpServers`` is no object."""
    try:
        data = json.loads(text) if text.strip() else {}
    except json.JSONDecodeError as exc:
        raise ValueError(f"it is not valid JSON ({exc.msg})") from exc
    if not isinstance(data, dict):
        raise ValueError("it is not a JSON object")
    found = data.get("mcpServers", {})
    if not isinstance(found, dict):
        raise ValueError("its mcpServers is not an object")
    data["mcpServers"] = {**found, **servers}
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"
