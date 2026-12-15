"""#7, handoff 0.11.0 3.1 (A1 and A2): ``--json --schema-version 1``'s envelope.

Five commands have a v1 form: ``accounts list``, ``board``, ``upgrade --check``, ``doctor`` and
``fleet ls``. Each prints one envelope, ``{schema_version: 1, ok, data | error}``, valid against
its schema, ``rlxd/schemas/v1/cli-<command>.json``, generated from rlxd-proto (``cli.rs``), and
its ``data`` is its bare ``--json`` payload (``doctor``'s rows are ``data.checks``, its fixes
``data.fixes``). Without ``--schema-version`` each prints the bytes it printed before the
envelope existed: tests/cli_envelope_fixtures.py stubs their services with fixed models, and
tests/fixtures/cli_envelope/ holds what rc/0.11.0 57a091ed printed on them, and
``fleet-ls.json`` since #88 its three keys more: ``spawn_host``, each row's ``host`` and its
``agent.pty_id``.

Every usage error under the flag is one envelope with exit 2, an unsupported version is
``unsupported_schema_version``, the flag without ``--json`` is a usage error, and a command
with no v1 form is refused before it runs (``no_versioned_form``) unless it refuses
``--json`` itself (``accounts add``: ``no_json_form``). Schemas are checked with the dev
extra's ``jsonschema``.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from typer.testing import CliRunner, Result

from aisquare.cli import envelope
from aisquare.cli.app import app
from tests import cli_envelope_fixtures as fx
from tests.cli_tree import all_nodes
from tests.rendered import plain

SCHEMAS = Path(__file__).resolve().parents[1] / "rlxd" / "schemas" / "v1"

V1 = ("--json", "--schema-version", "1")

EXIT = {"accounts-list": 0, "board": 0, "upgrade-check": 0, "doctor": 1, "fleet-ls": 0}
"""Each command's bare exit on the fixtures: ``doctor``'s has a failing check. Under
``--schema-version 1`` the exit follows ``ok``: 0 for each."""


@pytest.fixture(autouse=True)
def work_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setenv("NO_COLOR", "1")
    return work


def _rlx(*argv: str) -> Result:
    return CliRunner().invoke(app, list(argv))


def _schema(name: str) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((SCHEMAS / name).read_text(encoding="utf-8"))
    return loaded


def _problems(document: Any, schema_name: str) -> list[str]:
    schema = _schema(schema_name)
    validator = jsonschema.validators.validator_for(schema)(schema)
    return [error.message for error in validator.iter_errors(document)]


def _valid(document: Any, schema_name: str) -> None:
    assert _problems(document, schema_name) == [], (schema_name, document)


def _one_document(stdout: str) -> dict[str, Any]:
    """``stdout`` as exactly one JSON document, on one line."""
    lines = stdout.splitlines()
    assert len(lines) == 1, stdout
    document: dict[str, Any] = json.loads(lines[0])
    return document


def _bare_data(name: str) -> dict[str, Any]:
    """What ``name``'s envelope must carry as ``data``: its bare payload, as the golden has it."""
    payload = json.loads(fx.golden(name))
    if name == "doctor":
        return {"checks": payload, "fixes": []}
    assert isinstance(payload, dict)
    return payload


# --- compatibility: bare --json is the old bytes ------------------------------------------


@pytest.mark.parametrize("name", [*fx.COMMANDS, "doctor-fix"])
def test_bare_json_prints_the_bytes_it_printed_before_the_envelope(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    command = "doctor" if name == "doctor-fix" else name
    fx.STUBS[command](monkeypatch)
    words = (*fx.COMMANDS[command], "--fix") if name == "doctor-fix" else fx.COMMANDS[command]

    result = _rlx("--json", *words)

    assert result.stdout == fx.golden(name)
    assert result.exit_code == EXIT[command], result.output


# --- the five envelopes --------------------------------------------------------------------


@pytest.mark.parametrize("name", list(fx.COMMANDS))
def test_each_versioned_command_prints_one_valid_envelope_of_its_bare_payload(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    fx.STUBS[name](monkeypatch)

    result = _rlx(*V1, *fx.COMMANDS[name])

    document = _one_document(result.stdout)
    _valid(document, f"cli-{name}.json")
    assert document == {"schema_version": 1, "ok": True, "data": _bare_data(name)}
    assert result.exit_code == 0, result.output  # doctor's failing check is data, not exit 1


def _set(path: tuple[Any, ...], value: Any) -> Callable[[dict[str, Any]], None]:
    def corrupt(document: dict[str, Any]) -> None:
        node: Any = document
        for step in path[:-1]:
            node = node[step]
        node[path[-1]] = value

    return corrupt


def _drop(path: tuple[Any, ...]) -> Callable[[dict[str, Any]], None]:
    def corrupt(document: dict[str, Any]) -> None:
        node: Any = document
        for step in path[:-1]:
            node = node[step]
        del node[path[-1]]

    return corrupt


CORRUPTIONS: list[tuple[str, str, Callable[[dict[str, Any]], None]]] = [
    ("accounts-list", "a seventh keychain code", _set(("data", "accounts", 0, "keychain"), "open")),
    ("accounts-list", "no installs", _drop(("data", "installs"))),
    ("board", "a task title that is a number", _set(("data", "tasks", 0, "title"), 7)),
    ("board", "an update with no text", _drop(("data", "events", 0, "payload", "text"))),
    ("upgrade-check", "no ptys", _drop(("data", "ptys"))),
    ("upgrade-check", "update_available as text", _set(("data", "update_available"), "yes")),
    ("doctor", "fixes as text", _set(("data", "fixes"), "made the home")),
    ("doctor", "a status of its own", _set(("data", "checks", 0, "status"), "fine")),
    ("fleet-ls", "an agent with no id", _set(("data", "agents", 0, "agent", "id"), None)),
    ("fleet-ls", "held as null", _set(("data", "agents", 0, "held"), None)),
    ("fleet-ls", "schema version 2", _set(("schema_version",), 2)),
    ("fleet-ls", "an error beside the data", _set(("error",), {"code": "x", "message": "y"})),
]
"""A copy of each command's valid envelope, broken one way: each must fail its schema."""


@pytest.mark.parametrize(
    ("name", "how", "corrupt"), CORRUPTIONS, ids=[f"{n}: {how}" for n, how, _ in CORRUPTIONS]
)
def test_a_corrupted_copy_of_an_envelope_fails_its_schema(
    name: str, how: str, corrupt: Callable[[dict[str, Any]], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    fx.STUBS[name](monkeypatch)
    document = _one_document(_rlx(*V1, *fx.COMMANDS[name]).stdout)
    _valid(document, f"cli-{name}.json")
    broken = copy.deepcopy(document)

    corrupt(broken)

    assert _problems(broken, f"cli-{name}.json"), (how, broken)


def test_doctor_fix_prints_exactly_one_document_with_the_fixes_in_its_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fx.stub_doctor(monkeypatch)

    result = _rlx(*V1, "doctor", "--fix")

    assert "fix:" not in result.stdout
    document = json.loads(result.stdout)  # the whole of stdout is one document
    _valid(document, "cli-doctor.json")
    assert document["ok"] is not None
    assert document["data"]["fixes"] == fx.FIXES
    assert document["data"]["checks"] == json.loads(fx.golden("doctor"))
    assert result.exit_code == 0, result.output


def test_the_flag_after_the_command_is_the_same_envelope(monkeypatch: pytest.MonkeyPatch) -> None:
    fx.stub_accounts_list(monkeypatch)
    leading = _rlx(*V1, "accounts", "list")

    trailing = _rlx("accounts", "list", "--json", "--schema-version", "1")
    between = _rlx("--json", "accounts", "list", "--schema-version=1")

    assert trailing.exit_code == between.exit_code == leading.exit_code == 0
    assert trailing.stdout == between.stdout == leading.stdout
    assert _one_document(leading.stdout)["ok"] is True


# --- errors ---------------------------------------------------------------------------------


def test_accounts_add_is_one_envelope_refusing_with_no_json_form() -> None:
    result = _rlx(*V1, "accounts", "add")

    assert result.exit_code == 1, result.output
    document = _one_document(result.stdout)
    _valid(document, "envelope.json")
    assert document["ok"] is False
    assert document["error"]["code"] == "no_json_form"
    assert len(document["error"]["message"]) > 0


def test_a_failure_of_a_versioned_command_carries_its_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``fail``'s bare object leaves ``message`` out; the envelope's error has it."""
    from aisquare.cli import fleet as fleet_cli
    from aisquare.services import fleet as fleet_service

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise fleet_service.NoSuchProject("no project matches 'nope'")

    monkeypatch.setattr(fleet_cli, "_project", lambda _ref: fx.PROJECT)
    monkeypatch.setattr(fleet_service, "list_agents", refuse)

    result = _rlx(*V1, "fleet", "ls", "-P", "nope")

    assert result.exit_code == 1, result.output
    document = _one_document(result.stdout)
    _valid(document, "cli-fleet-ls.json")
    assert document["error"] == {
        "code": "not_found",
        "message": "no project matches 'nope'",
        "detail": "no project matches 'nope'",
    }
    bare = json.loads(_rlx("--json", "fleet", "ls", "-P", "nope").stdout)
    assert bare == {"error": "not_found", "detail": "no project matches 'nope'"}


USAGE_ERRORS: list[tuple[list[str], str]] = [
    ([*V1, "nosuchcmd"], "unknown_command"),
    (["--json", "--schema-version=1", "nosuchcmd"], "unknown_command"),
    (["--schema-version", "1", "--json", "nosuchcmd"], "unknown_command"),
    ([*V1, "accounts", "lisst"], "unknown_command"),
    ([*V1, "--no-such-option", "board"], "usage"),
    ([*V1, "board", "--no-such-option"], "usage"),
    ([*V1, "board", "--watch"], "usage"),
    (list(V1), "usage"),
]


@pytest.mark.parametrize(("argv", "code"), USAGE_ERRORS, ids=[" ".join(a) for a, _ in USAGE_ERRORS])
def test_every_usage_error_is_one_envelope_with_exit_2(argv: list[str], code: str) -> None:
    result = _rlx(*argv)

    assert result.exit_code == 2, result.output
    document = _one_document(result.stdout)
    _valid(document, "envelope.json")
    assert document["ok"] is False
    assert document["error"]["code"] == code
    assert document["error"]["message"]


def test_an_unknown_command_names_the_nearest_ones() -> None:
    error = _one_document(_rlx(*V1, "accounts", "lisst").stdout)["error"]

    assert error["detail"]["given"] == "lisst"
    assert error["detail"]["group"] == "accounts"
    assert "list" in error["detail"]["did_you_mean"]
    assert "'list'" in error["hint"]


@pytest.mark.parametrize(
    ("argv", "given"),
    [
        ([*V1[:2], "2", "board"], "2"),
        (["--json", "board", "--schema-version", "2"], "2"),
        (["--json", "--schema-version=x", "doctor"], "x"),
    ],
    ids=["leading 2", "trailing 2", "not a number"],
)
def test_an_unsupported_version_is_its_named_usage_error(
    argv: list[str], given: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    fx.stub_board(monkeypatch)
    fx.stub_doctor(monkeypatch)

    result = _rlx(*argv)

    assert result.exit_code == 2, result.output
    document = _one_document(result.stdout)
    _valid(document, "envelope.json")
    error = document["error"]
    assert error["code"] == envelope.UNSUPPORTED == "unsupported_schema_version"
    assert error["detail"]["supported"] == [1]
    assert error["detail"]["given"] == given
    assert "--schema-version" in error["message"]


def _never(*_args: Any, **_kwargs: Any) -> Any:
    raise AssertionError("the command ran")


def test_the_flag_without_json_is_a_usage_error_and_runs_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aisquare.services import team as team_service

    monkeypatch.setattr(team_service, "board_data", _never)

    result = _rlx("--schema-version", "1", "board")

    assert result.exit_code == 2, result.output
    assert result.stdout == ""
    # Drawn with styles where a terminal is forced (CI): plain() takes the escape codes out of
    # `--schema-version` and undoes the panel's wrapping.
    assert "--schema-version goes with --json" in plain(result.stderr)


def test_a_command_with_no_v1_form_is_refused_before_it_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aisquare.cli import fleet as fleet_cli
    from aisquare.services import fleet as fleet_service
    from aisquare.services import lifecycle as lifecycle_service

    monkeypatch.setattr(fleet_service, "list_agents", _never)
    monkeypatch.setattr(fleet_cli, "_project", lambda _ref: fx.PROJECT)
    monkeypatch.setattr(lifecycle_service, "upgrade_plan", _never)

    for words, command in [
        (["fleet", "status"], "fleet status"),
        (["upgrade"], "upgrade"),
        (["config", "list"], "config list"),
    ]:
        result = _rlx(*V1, *words)

        assert result.exit_code == 70, (words, result.output)  # not implemented: not refused
        document = _one_document(result.stdout)
        _valid(document, "envelope.json")
        assert document["error"]["code"] == "no_versioned_form", document
        assert document["error"]["detail"] == {
            "command": command,
            "versioned": ["accounts list", "board", "doctor", "fleet ls", "upgrade --check"],
        }


def test_the_commands_marked_with_a_v1_form_are_the_five_and_each_has_its_schema() -> None:
    marked = {
        " ".join(path)
        for path, command in all_nodes()
        if getattr(getattr(command, "callback", None), envelope.VERSIONED_MARK, None)
    }

    assert marked == {"accounts list", "board", "doctor", "fleet ls", "upgrade"}
    assert {name.removesuffix(" --check") for name in envelope.VERSIONED} == marked
    for name in fx.COMMANDS:
        assert (SCHEMAS / f"cli-{name}.json").is_file(), name


# --- the real commands, on the test's home ------------------------------------------------


def test_accounts_list_and_doctor_on_the_tests_own_home_are_valid_envelopes() -> None:
    """Not stubbed: the services read the test's temp home and its fake Keychain."""
    for words, name in [(["accounts", "list"], "accounts-list"), (["doctor"], "doctor")]:
        result = _rlx(*V1, *words)

        document = _one_document(result.stdout)
        _valid(document, f"cli-{name}.json")
        assert document["ok"] is True, document
        assert result.exit_code == 0, result.output
        bare = json.loads(_rlx("--json", *words).stdout)
        expected = {"checks": bare, "fixes": []} if name == "doctor" else bare
        assert document["data"] == expected
