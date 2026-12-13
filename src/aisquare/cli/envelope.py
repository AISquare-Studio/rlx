"""The versioned JSON envelope: ``--json --schema-version 1`` (#7; handoff 0.11.0 3.1 and 7.2).

Under it, a command prints exactly one document, rlxd-proto's envelope, the one rlxd's
socket answers with (``rlxd/schemas/v1/envelope.json``)::

    {"schema_version": 1, "ok": true, "data": {...}}
    {"schema_version": 1, "ok": false,
     "error": {"code": "...", "message": "...", "hint": "...", "detail": ...}}

``ok: true`` carries ``data`` and no ``error``; ``ok: false`` carries ``error`` and no
``data``. ``message`` is never empty, ``hint`` and ``detail`` are left out rather than
``null``, and ``detail`` is a string or an object. The exit follows ``ok``: 0 when ok, 1 when
refused or failed, 2 on a usage error, 70 when not implemented, a command with no v1 form
among them. So ``doctor`` that ran exits 0 with its failing checks in ``data.checks``, where
its bare ``--json`` and its human form exit 1, as they always did; ``upgrade --check`` too.

Five commands have a v1 form, each with a schema generated from rlxd-proto
(``rlxd/schemas/v1/cli-<command>.json``): :data:`VERSIONED`. Their ``data`` is the payload
their bare ``--json`` prints, an object (``doctor``'s rows go in ``data.checks``, its fixes in
``data.fixes``). Every other command under ``--schema-version 1`` is refused before it runs,
``no_versioned_form`` with exit 70 (``cli.global_flags.require_versioned_form``), so an app
tells "no v1 form yet" from a refusal; but one with no ``--json`` form at all
(:func:`refuses_json`), which refuses itself, ``no_json_form`` with exit 1. Without
``--schema-version``, ``--json`` prints each command's bare payload, byte for byte as before.

This module holds the shapes and the marks only: it imports nothing of the CLI's, so
``cli.common.fail`` and ``cli.global_flags`` both build on it.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any, TypeVar

import typer

from aisquare.core.state import get_state

SCHEMA_VERSION = 1
"""The one schema version this rlx prints: every envelope's ``schema_version``."""

SUPPORTED: tuple[int, ...] = (SCHEMA_VERSION,)
"""The schema versions ``--schema-version`` takes."""

FLAG = "--schema-version"

UNSUPPORTED = "unsupported_schema_version"
"""The usage error of a ``--schema-version`` this rlx doesn't print (exit 2), its ``detail``
``{"given": "<what was given>", "supported": [1]}``, as rlxd's ``incompatible_protocol``
says ``detail.supported``."""

NO_VERSIONED_FORM = "no_versioned_form"
"""The refusal of a command with no ``--schema-version 1`` form yet: exit 70, not implemented,
as the envelope's exit codes have it, so an app tells it from a refusal (exit 1)."""

VERSIONED: tuple[str, ...] = ("accounts list", "board", "doctor", "fleet ls", "upgrade --check")
"""The commands with a v1 form, as a person types them: each one's function carries
:data:`VERSIONED_MARK` (:func:`versioned_command`)."""

VERSIONED_MARK = "aisquare_versioned_form"
"""Attribute of a command's function that has a v1 form: when, given its parsed params."""

REFUSES_JSON_MARK = "aisquare_refuses_json"
"""Attribute of a command's function that has no ``--json`` form and refuses it itself."""

Command = TypeVar("Command", bound=Callable[..., Any])


def given() -> bool:
    """Whether ``--schema-version`` was given, with any value: what is printed then for an
    error is a v1 envelope, the only one this rlx knows."""
    return get_state().schema_version is not None


def on() -> bool:
    """Whether this command's ``--json`` document is the v1 envelope."""
    state = get_state()
    return state.json_output and state.schema_version is not None


def ok(data: Mapping[str, Any]) -> dict[str, Any]:
    """The envelope of what worked."""
    return {"schema_version": SCHEMA_VERSION, "ok": True, "data": dict(data)}


def refused(
    code: str,
    message: str,
    *,
    hint: str | None = None,
    detail: str | Mapping[str, Any] | None = None,
    ref: str | None = None,
) -> dict[str, Any]:
    """The envelope of what was refused or failed: ``error {code, message, hint?, detail?}``,
    and ``ref`` beside them when ``fail`` names one (an extra field, which the schema allows
    and a reader may ignore). ``message`` is never empty: the code stands in for one."""
    error: dict[str, Any] = {"code": code, "message": message or code}
    if hint is not None:
        error["hint"] = hint
    if detail is not None:
        error["detail"] = dict(detail) if isinstance(detail, Mapping) else detail
    if ref is not None:
        error["ref"] = ref
    return {"schema_version": SCHEMA_VERSION, "ok": False, "error": error}


def echo(document: Mapping[str, Any]) -> None:
    """Prints one envelope, as one line."""
    typer.echo(json.dumps(document))


def emit(payload: Mapping[str, Any], *, separators: tuple[str, str] | None = None) -> None:
    """``--json``'s one document: ``payload`` bare, printed as it always was (``separators``
    as the command gave ``json.dumps`` before); under ``--schema-version 1``, its envelope.

    A stream of documents, as ``fleet ls --follow`` will print (#91), is one :func:`ok` per
    line: this is the one place a payload becomes a document."""
    if on():
        echo(ok(payload))
    else:
        typer.echo(json.dumps(payload, separators=separators))


def versioned_command(
    when: Callable[[Mapping[str, Any]], bool] | None = None,
) -> Callable[[Command], Command]:
    """Marks a command's function as one with a v1 form; with ``when``, only for the parsed
    params it holds for (``upgrade`` has one with ``--check`` alone)."""

    def mark(command: Command) -> Command:
        setattr(command, VERSIONED_MARK, when or (lambda _params: True))
        return command

    return mark


def refuses_json(command: Command) -> Command:
    """Marks a command's function as one with no ``--json`` form, which refuses ``--json``
    itself (``no_json_form``): under ``--schema-version 1`` it runs, and says so as an
    envelope, rather than being refused as one with no v1 form."""
    setattr(command, REFUSES_JSON_MARK, True)
    return command


def has_versioned_form(callback: Any, params: Mapping[str, Any]) -> bool:
    """Whether the command whose function is ``callback`` has a v1 form for ``params``."""
    when = getattr(callback, VERSIONED_MARK, None)
    return when is not None and bool(when(params))


def refuses_json_itself(callback: Any) -> bool:
    """Whether the command whose function is ``callback`` refuses ``--json`` itself."""
    return bool(getattr(callback, REFUSES_JSON_MARK, False))
