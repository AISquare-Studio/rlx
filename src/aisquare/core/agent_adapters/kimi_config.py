"""Kimi Code's own files in its home, read and written for its adapter (``kimi.py``).

Its ``config.toml`` holds its hooks as ``[[hooks]]`` tables (``event``, ``matcher``,
``command``, ``timeout`` in seconds: a strict schema, read on 2.9.0) beside every other
setting it has; :class:`KimiHooksFile` reads and writes them as the document
``core.agents`` edits, and keeps the rest of the file's text as it was. Its ``tui.toml``
and ``config.toml`` take the switches a launch sets where the operator set none
(:func:`with_defaults`), each marked as rlx's (:data:`LAUNCH_MARK`), which a disconnect takes
back out (:meth:`KimiHooksFile.take_back`), and its ``mcp.json`` the servers it starts
(:func:`with_servers`).
A slot rlx made has its ``default_permission_mode`` set to ask (:func:`with_value`) before
a launch that asks. Beside rlx's ``kimi-asks`` hook, its ``[[permission.rules]]`` hold the ask
rule that hook's mark needs (:func:`with_ask_rule`, ``core.agent_adapters.kimi_asks``), and
lose it with it.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any

import tomli_w

from aisquare.core import regular_files
from aisquare.core.agent_adapters import kimi_asks

#: A ``[[hooks]]`` header line, and any table header at all (what ends one).
_HOOKS_HEADER = re.compile(r"^\s*\[\[\s*hooks\s*\]\]\s*(#.*)?$")
_ANY_HEADER = re.compile(r"^\s*\[")
_RULES_HEADER = re.compile(r"^\s*\[\[\s*permission\s*\.\s*rules\s*\]\]\s*(#.*)?$")
#: rlx's ``kimi-asks`` hook command, however its program is spelled.
_ASKS_COMMAND = re.compile(rf"(^|\s)hook\s+{re.escape(kimi_asks.HOOK)}(\s|$)")
#: A ``[[hooks]]`` table's ``matcher`` line.
_MATCHER_LINE = re.compile(r"^\s*matcher\s*=")
#: The comment after each setting a launch writes where the operator set none
#: (:func:`with_defaults`): what says it is rlx's, for the operator and for a disconnect, which
#: takes out a line that still reads so (:func:`without_defaults`), and no other.
LAUNCH_MARK = "set by rlx for its launches; disconnecting rlx takes it out"
#: The keys of a ``[[hooks]]`` table, in the order its documentation writes them.
_ORDER = ("event", "matcher", "command", "timeout")


def _dumps(value: Mapping[str, Any]) -> str:
    """``value`` as TOML, every ``None`` in it left out: TOML has no null, and a key with
    none is a key not set (``tomli_w`` raises ``TypeError`` on one)."""
    return tomli_w.dumps(_without_none(value))


def _without_none(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _without_none(item) for key, item in value.items() if item is not None}
    if isinstance(value, list):
        return [_without_none(item) for item in value if item is not None]
    return value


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
    order. A file whose hooks are not ``[[hooks]]`` tables is refused, never rewritten.
    Where the document holds rlx's ``kimi-asks`` hook, the file holds its ask rule too
    (:func:`with_ask_rule`); where it no longer does, the rule goes. ``launch_defaults`` are
    the settings a launch writes in each of its home's files (by name) where the operator set
    none, which :meth:`take_back` takes out again, ``launch_markers`` the empty files a launch
    makes there (by name), which it removes again where rlx made them, and ``own_files`` those
    no one but rlx writes, which it removes whatever they hold."""

    def __init__(
        self,
        launch_defaults: Mapping[str, Mapping[str, Any]] | None = None,
        launch_markers: Sequence[str] = (),
        own_files: Sequence[str] = (),
    ) -> None:
        self._launch_defaults = dict(launch_defaults or {})
        self._launch_markers = tuple(launch_markers)
        self._own_files = tuple(own_files)

    def take_back(self, path: Path) -> None:
        """Each of :attr:`_launch_defaults`' settings taken back out of the home ``path`` (its
        ``config.toml``) is in, where a launch wrote it and it still reads as it did, marked
        (:func:`without_defaults`); a value the operator set, or changed, is theirs and kept.
        Its line ends kept as they were (``\\r\\n``). A file rlx made (``agents.made_here``)
        that holds nothing once they are out is removed, as is each of ``launch_markers`` rlx
        made that is still empty, and each of ``own_files``. A file it cannot read or write is
        left as it is."""
        from aisquare.core import agents

        for name, defaults in self._launch_defaults.items():
            file = path.parent / name
            try:
                text = regular_files.read_regular(file).decode("utf-8")  # line ends as they are
                body = without_defaults(text, defaults)
                if body == text:
                    continue
                if not body.strip() and agents.made_here(file) and file.is_file():
                    file.unlink()
                    agents.record_made(file, False)
                else:
                    agents.write_settings_text(file, body.encode("utf-8"))
            except (OSError, UnicodeError, ValueError):
                continue
        for name in self._launch_markers:
            marker = path.parent / name
            try:
                if agents.made_here(marker) and marker.is_file() and not marker.stat().st_size:
                    marker.unlink()
                    agents.record_made(marker, False)
            except OSError:
                continue
        for name in self._own_files:
            with suppress(OSError):
                (path.parent / name).unlink(missing_ok=True)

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
            kept, added = _dumps(others), tables
        blocks = ["[[hooks]]\n" + _dumps(table) for table in added]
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
        return with_ask_rule(body, any(_asks(table) for table in tables))


def _asks(table: Mapping[str, Any]) -> bool:
    """Whether ``table`` is rlx's ``kimi-asks`` hook."""
    command = table.get("command")
    return (
        table.get("event") == "PreToolUse"
        and isinstance(command, str)
        and _ASKS_COMMAND.search(command) is not None
    )


def asks_matchers(text: str) -> list[str | None]:
    """The ``matcher`` of each of rlx's ``kimi-asks`` hooks in ``text`` (Kimi Code's
    ``config.toml``), ``None`` for one with none; ``[]`` for a file that holds no such hook,
    or is no TOML."""
    try:
        tables = _loads(text).get("hooks")
    except ValueError:
        return []
    if not isinstance(tables, list):
        return []
    return [t.get("matcher") for t in tables if isinstance(t, dict) and _asks(t)]


def with_asks_matcher(text: str, matcher: str) -> str:
    """``text`` with ``matcher`` in each of rlx's ``kimi-asks`` ``[[hooks]]`` tables that has
    another (one a release wrote that matched fewer tools), every other line as it was:
    that table is rlx's own, and its hook reads only the tools Kimi Code hands it. ``text``
    itself where each has it already, or where a table cannot be rewritten."""
    out: list[str] = []
    for is_block, part in _segments(text.splitlines(keepends=True)):
        table = _block_table(part) if is_block else None
        if table is None or not _asks(table) or table.get("matcher") == matcher:
            out.extend(part)
            continue
        ending = "\r\n" if part[0].endswith("\r\n") else "\n"
        line = _dumps({"matcher": matcher}).strip() + ending
        at = next((i for i, said in enumerate(part) if _MATCHER_LINE.match(said)), None)
        new = [*part[:1], line, *part[1:]] if at is None else [*part[:at], line, *part[at + 1 :]]
        if _block_table(new) != {**table, "matcher": matcher}:
            return text
        out.extend(new)
    return "".join(out)


def has_ask_rule(text: str) -> bool:
    """Whether ``text`` (Kimi Code's ``config.toml``) holds ``kimi_asks.ASK_RULE``."""
    permission = _loads(text).get("permission")
    rules = permission.get("rules") if isinstance(permission, dict) else None
    return isinstance(rules, list) and any(kimi_asks.is_ask_rule(rule) for rule in rules)


def with_ask_rule(text: str, wanted: bool) -> str:
    """``text`` with ``kimi_asks.ASK_RULE`` as a ``[[permission.rules]]`` table at its end when
    ``wanted``, else without each table of that rule; every other line as it was. ``text``
    as it was where that cannot be said (a ``[permission]`` whose ``rules`` is an inline
    array): rlx's hook then finds no rule, and refuses what it would have had asked."""
    if wanted == has_ask_rule(text):
        return text
    crlf = "\r\n" in text
    lines = text.replace("\r\n", "\n").splitlines(keepends=True)
    if wanted:
        body = "".join(lines).rstrip()
        body = (body + "\n\n" if body else "") + "[[permission.rules]]\n"
        body += _dumps(dict(kimi_asks.ASK_RULE))
    else:  # its end as the hooks' writer leaves one: the blank line before the rule goes too
        body = "".join(_without_ask_rules(lines)).rstrip()
        body = body + "\n" if body else ""
    if crlf:
        body = body.replace("\n", "\r\n")
    try:
        if has_ask_rule(body) != wanted or _without_rule(body) != _without_rule(text):
            return text
    except ValueError:
        return text
    return body


def _without_rule(text: str) -> dict[str, Any]:
    """``text``'s settings, without ``kimi_asks.ASK_RULE``'s tables."""
    data = _loads(text)
    permission = data.get("permission")
    if isinstance(permission, dict) and isinstance(permission.get("rules"), list):
        rules = [rule for rule in permission["rules"] if not kimi_asks.is_ask_rule(rule)]
        permission = {key: value for key, value in permission.items() if key != "rules"}
        data["permission"] = {**permission, **({"rules": rules} if rules else {})}
        if not data["permission"]:
            del data["permission"]
    return data


def _without_ask_rules(lines: list[str]) -> Iterable[str]:
    """``lines`` without each ``[[permission.rules]]`` block that holds the ask rule alone (a
    block: its header to the next header)."""
    block: list[str] = []
    for line in lines:
        if block and _ANY_HEADER.match(line):
            yield from _kept_rule_block(block)
            block = []
        if _RULES_HEADER.match(line):
            block = [line]
        elif block:
            block.append(line)
        else:
            yield line
    yield from _kept_rule_block(block)


def _kept_rule_block(block: list[str]) -> list[str]:
    try:
        permission = tomllib.loads("".join(block)).get("permission")
    except (tomllib.TOMLDecodeError, RecursionError):
        return block
    rules = permission.get("rules") if isinstance(permission, dict) else None
    ours = isinstance(rules, list) and len(rules) == 1 and kimi_asks.is_ask_rule(rules[0])
    return [] if ours else block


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
    for is_block, part in _segments(lines):
        if is_block:
            found = _block_table(part)
            if found is None or found not in wanted:
                continue
            wanted.remove(found)
        out.extend(part)
    return "".join(out), wanted


def _segments(lines: list[str]) -> Iterable[tuple[bool, list[str]]]:
    """``lines`` cut into runs: each ``[[hooks]]`` block (its header to the next header), and
    each run of other lines, in order."""
    part: list[str] = []
    is_block = False
    for line in lines:
        header = _HOOKS_HEADER.match(line)
        if header or (is_block and _ANY_HEADER.match(line)):
            if part:
                yield is_block, part
            part, is_block = [], bool(header)
        part.append(line)
    if part:
        yield is_block, part


def _block_table(block: list[str]) -> dict[str, Any] | None:
    """The one table a ``[[hooks]]`` block holds, or ``None`` for one it cannot be read as."""
    try:
        tables = tomllib.loads("".join(block)).get("hooks")
    except (tomllib.TOMLDecodeError, RecursionError):
        return None
    if not isinstance(tables, list) or len(tables) != 1 or not isinstance(tables[0], dict):
        return None
    return tables[0]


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


def with_defaults(
    text: str, defaults: Mapping[str, Any], *, mark: bool = False
) -> tuple[str, tuple[str, ...]]:
    """``text`` (a TOML file of Kimi Code's) with each top-level key of ``defaults`` it does
    not set, however it spells it (:func:`spellings`), each put before its first table so it stays
    top-level, and the keys the operator set (left as they are; a line of rlx's own from a launch
    before, which still reads so, is none of theirs). Where
    ``mark``, each line put in is marked rlx's (:data:`LAUNCH_MARK`) and put first in the file,
    where :func:`without_defaults` takes it out and leaves the file as it was, byte for byte. Its
    line ends are kept (``\\r\\n``). ``ValueError`` for a file that is no TOML."""
    data = _loads(text)
    there = [key for key in defaults if spellings(data, field(key))]
    ours = _launch_lines(text.splitlines(), defaults).values()
    kept = tuple(key for key in there if key not in ours)
    missing = {key: value for key, value in defaults.items() if key not in there}
    if not missing:
        return text, kept
    crlf = "\r\n" in text
    if mark:
        added = "".join(_marked(key, value) for key, value in missing.items())
        body = (added.replace("\n", "\r\n") if crlf else added) + text
        if _loads(body) != {**data, **missing}:
            raise ValueError("its top-level settings cannot be added to")
        return body, kept
    lines = text.replace("\r\n", "\n").splitlines(keepends=True)
    at = next((n for n, line in enumerate(lines) if _ANY_HEADER.match(line)), len(lines))
    head = "".join(lines[:at])
    if head and not head.endswith("\n"):
        head += "\n"
    added = "".join(f"{spelled(key, value)}\n" for key, value in missing.items())
    tail = "".join(lines[at:])
    body = head + added + ("\n" + tail if tail else "")
    if crlf:
        body = body.replace("\n", "\r\n")
    if _loads(body) != {**data, **missing}:
        raise ValueError("its top-level settings cannot be added to")
    return body, kept


def _marked(key: str, value: Any) -> str:
    """``key = value`` on a line of its own, marked rlx's (:data:`LAUNCH_MARK`)."""
    return f"{spelled(key, value)}  # {LAUNCH_MARK}\n"


def _launch_lines(lines: Sequence[str], defaults: Mapping[str, Any]) -> dict[int, str]:
    """Each of ``lines`` that a launch wrote and that still reads as it wrote it, marked and
    before the first table: its number, and the key of ``defaults`` it sets."""
    end = next((n for n, line in enumerate(lines) if _ANY_HEADER.match(line)), len(lines))
    ours = {_marked(key, value).strip(): key for key, value in defaults.items()}
    return {n: ours[line.strip()] for n, line in enumerate(lines[:end]) if line.strip() in ours}


def without_defaults(text: str, defaults: Mapping[str, Any]) -> str:
    """``text`` (a TOML file of Kimi Code's) without each of ``defaults``' lines that a launch
    wrote (:func:`with_defaults`) and that still reads as it wrote it, marked and before the
    first table: a line the operator wrote, or changed, is theirs and stays. ``ValueError``
    for a file that is no TOML, or one whose settings that would change otherwise."""
    data = _loads(text)
    lines = text.splitlines(keepends=True)  # each line's own end kept: the rest is byte for byte
    dropped = _launch_lines(lines, defaults)
    if not dropped:
        return text
    taken = set(dropped.values())
    body = "".join(line for n, line in enumerate(lines) if n not in dropped)
    if _loads(body) != {key: value for key, value in data.items() if key not in taken}:
        raise ValueError("its launch settings cannot be taken out alone")
    return body


def settings(text: str) -> dict[str, Any]:
    """``text`` (a TOML file of Kimi Code's) as its settings; ``{}`` for none. ``ValueError``
    for a file that is no TOML."""
    return _loads(text)


def spelled(key: str, value: Any) -> str:
    """``key = value`` as a TOML file spells it, on one line (``default_permission_mode =
    "auto"``): a table inline (``prompt_prediction = { enabled = false }``), so that it stands
    before the file's first table, and is found and taken out, as any other setting is."""
    if isinstance(value, Mapping):
        inside = ", ".join(spelled(name, item) for name, item in value.items())
        return f"{spelled(key, 0).removesuffix('0')}{{ {inside} }}"
    return _dumps({key: value}).strip()


#: What Kimi Code's TOML loaders camelize (2.9.0's ``snakeToCamel``, every one of them:
#: ``str.replaceAll(/_([a-z])/g, …)``): an underscore and the lowercase letter after it.
_SNAKE = re.compile(r"_([a-z])")


def field(key: str) -> str:
    """The setting Kimi Code reads a top-level ``key`` of its ``config.toml`` as: its
    ``snakeToCamel``, so ``default_permission_mode``, ``defaultPermissionMode``,
    ``default_permissionMode`` and ``defaultPermission_mode`` all set ``defaultPermissionMode``."""
    return _SNAKE.sub(lambda found: found.group(1).upper(), key)


def spellings(data: Mapping[str, Any], name: str) -> list[tuple[str, Any]]:
    """Each top-level key of ``data`` that Kimi Code reads as the setting ``name``, with its
    value, in the file's order: it reads them in that order, so the last one is the value it
    runs on."""
    return [(key, value) for key, value in data.items() if field(key) == name]


def with_value(text: str, key: str, value: Any, *, name: str | None = None) -> str:
    """``text`` (a TOML file of Kimi Code's) with ``key = value`` its one setting of ``name``
    (``key``'s own, :func:`field`, by default): the line of the first key that sets it
    replaced by ``key = value`` and each other's line taken out, else ``key = value`` put
    before its first table (:func:`with_defaults`); every other line as it was. ``ValueError``
    for a file that is no TOML, or one with a key of that setting not on a line of its own."""
    data = _loads(text)
    name = field(key) if name is None else name
    found = [spelt for spelt, _ in spellings(data, name)]
    if not found:
        return with_defaults(text, {key: value})[0]
    crlf = "\r\n" in text
    lines = text.replace("\r\n", "\n").splitlines(keepends=True)
    end = next((n for n, line in enumerate(lines) if _ANY_HEADER.match(line)), len(lines))
    at = [where for spelt in found if (where := _line_of(lines[:end], spelt)) is not None]
    if len(at) == len(found):
        for n, where in enumerate(at):
            lines[where] = _dumps({key: value}) if n == 0 else ""
    body = "".join(lines)
    if crlf:
        body = body.replace("\n", "\r\n")
    wanted = {spelt: kept for spelt, kept in data.items() if field(spelt) != name}
    try:
        kept = _loads(body) == {**wanted, key: value}
    except ValueError:  # a value over more than one line, its first replaced
        kept = False
    if not kept:
        raise ValueError(f"its {name} is not set on a line of its own that aisquare can set")
    return body


def _line_of(lines: list[str], key: str) -> int | None:
    """The one line of ``lines`` that sets the top-level ``key``, bare or quoted; ``None``
    for none, or more than one."""
    spelt = re.escape(key)
    sets = re.compile(rf"""^\s*(?:{spelt}|"{spelt}"|'{spelt}')\s*=""")
    found = [n for n, line in enumerate(lines) if sets.match(line)]
    return found[0] if len(found) == 1 else None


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
