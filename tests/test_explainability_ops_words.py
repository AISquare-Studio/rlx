"""What ``services/explainability_ops.py`` says where the app or the phone shows it (#84; R13).

From #83's sweep (coder #5302), 31 sentences in the module named a flag or a command. Each
was traced to where it is shown (coder #5346):

- ``ops.checks()``'s rows go to the CLI's ``explainability doctor`` and to the phone's lane
  verdict (``remote_server._lane_verdict``), which shows the details of the rows that fail.
  The details that named a flag (``(add --live …)``, ``its own checks run under --live``,
  ``'init --explainability' will decline …``, the SDK's install line) go through
  ``prog.detail_advice``: the phone and the app say rlx's words, a shell the same text.
- ``routing_sources`` goes to the Doctor's ``anthropic routing`` row, whose fix names the
  command (``aisquare team bind <role> --unset …``): the app shows ``ui_way`` in its place.
- The fixes (``_check_config``'s ``--from-env``, ``--key-env``, ``--project``, ``--target``;
  ``_check_native``'s ``init --explainability``; ``_ingest_check``'s ``register``) name a
  command, as does a proxy's remediation; ``apply_fixes`` and ``install_sdk`` are
  ``explainability doctor --fix``'s alone. ``tests/test_service_words_the_app_shows.py``
  sweeps the module and holds each, with why.

Two of ``services/explainability.py``'s sentences, which the phone and the app show (the
manager's decisions on #84, #5415 and #5462): the phone's explainability card and asq's Ship
action say where the extra goes, never the install line, which the shell's are byte for byte.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app as cli_app
from aisquare.cli.ui.views.doctor import names_a_command, render_checks, ui_way
from aisquare.cli.ui.views.explainability import ship_spool
from aisquare.core import outbox
from aisquare.core import program as prog
from aisquare.core.config import ExplainabilityTarget, load_config, save_config
from aisquare.models import CheckStatus, DoctorCheck
from aisquare.services import diagnostics, remote_server
from aisquare.services import explainability as explainability_service
from aisquare.services import explainability_ops as ops
from tests.remote_kit_helpers import make_client
from tests.test_explainability_routing import FakeServer, _profile
from tests.test_remote_explainability import PASSWORD, fleet_home, runtime  # noqa: F401 - fixtures
from tests.test_service_words_the_app_shows import SAID

GATEWAY = "https://stg-gateway.example"


@pytest.fixture(autouse=True)
def probed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """No test here asks a real port: the proxy's row of ``ops.checks()`` probes its
    ``/health`` (``127.0.0.1:9090`` by default), here a refusal (tester #5440; the manager's
    #5462). What was asked is kept, for a test to see the probe was this one."""
    asked: list[str] = []

    def refused(url: str) -> explainability_service.ProxyProbe:
        asked.append(url)
        return explainability_service.ProxyProbe(False, "connection refused")

    monkeypatch.setattr(ops, "probe_proxy", refused)
    return asked


@pytest.fixture
def shown(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[str, Callable[[], Any]], Any]]:
    """``shown(where, make)``: what ``make`` gives at a shell, in the app's Doctor (the ``doctor
    --json`` asq runs, ``IN_APP_ENV``) or on the phone (``prog.for_the_phone``)."""

    def run(where: str, make: Callable[[], Any]) -> Any:
        monkeypatch.delenv(prog.IN_APP_ENV, raising=False)
        if where == "app":
            monkeypatch.setenv(prog.IN_APP_ENV, "1")
        if where == "phone":
            with prog.for_the_phone():
                return make()
        try:
            return make()
        finally:
            monkeypatch.delenv(prog.IN_APP_ENV, raising=False)

    yield run


def _configure(*, enabled: bool, key: bool = True, monkeypatch: pytest.MonkeyPatch) -> None:
    config = load_config()
    config.explainability.enabled = enabled
    config.explainability.target = "stg"
    config.explainability.targets["stg"] = ExplainabilityTarget(gateway_url=GATEWAY)
    save_config(config)
    if key:
        monkeypatch.setenv("EXPLAINABILITY_API_KEY", "wk-test")
    else:
        monkeypatch.delenv("EXPLAINABILITY_API_KEY", raising=False)


def _row(rows: list[DoctorCheck], name: str) -> DoctorCheck:
    return next(row for row in rows if row.name == name)


def _says_nothing_of_the_shell(*texts: str) -> None:
    said = [text for text in texts if any(pattern.search(text) for pattern in SAID)]
    assert said == [], said


# --- the details the phone and the app may show, both ways ---------------------------------------


@pytest.mark.parametrize("where", ["app", "phone"])
def test_the_switch_row_names_no_live_flag_in_the_app_or_on_the_phone(
    where: str,
    monkeypatch: pytest.MonkeyPatch,
    shown: Callable[[str, Callable[[], Any]], Any],
    fake_home: Path,
) -> None:
    _configure(enabled=True, monkeypatch=monkeypatch)
    monkeypatch.setattr(ops, "sdk_presence", lambda: ops.SdkPresence(True, None, "1.2.0", False))

    shell = _row(shown("shell", ops.checks), "explainability").detail
    there = _row(shown(where, ops.checks), "explainability").detail

    assert shell.endswith(" (add --live for the gateway round-trip)"), shell
    assert there == shell.removesuffix(" (add --live for the gateway round-trip)"), there
    _says_nothing_of_the_shell(there)


@pytest.mark.parametrize("where", ["app", "phone"])
def test_the_sdk_row_names_no_live_flag_in_the_app_or_on_the_phone(
    where: str,
    monkeypatch: pytest.MonkeyPatch,
    shown: Callable[[str, Callable[[], Any]], Any],
    fake_home: Path,
) -> None:
    _configure(enabled=True, monkeypatch=monkeypatch)
    monkeypatch.setattr(ops, "sdk_presence", lambda: ops.SdkPresence(True, None, "1.2.0", False))

    shell = _row(shown("shell", ops.checks), "explainability sdk").detail
    there = _row(shown(where, ops.checks), "explainability sdk").detail

    assert shell == "SDK 1.2.0 (importable) — its own checks run under --live"
    assert there == "SDK 1.2.0 (importable)"


@pytest.mark.parametrize("where", ["app", "phone"])
def test_a_console_script_only_sdk_names_no_init_flag_in_the_app_or_on_the_phone(
    where: str,
    monkeypatch: pytest.MonkeyPatch,
    shown: Callable[[str, Callable[[], Any]], Any],
    fake_home: Path,
) -> None:
    _configure(enabled=True, monkeypatch=monkeypatch)
    presence = ops.SdkPresence(False, "/usr/local/bin/explainability", "1.2.0", False)
    monkeypatch.setattr(ops, "sdk_presence", lambda: presence)

    shell = _row(shown("shell", ops.checks), "explainability sdk").detail
    there = _row(shown(where, ops.checks), "explainability sdk").detail

    assert shell.endswith(
        "rlx cannot ship its own insights as spans, and 'init --explainability' will decline to "
        "turn shipping on"
    ), shell
    assert there == shell.replace("'init --explainability' will decline", "rlx will decline"), there
    _says_nothing_of_the_shell(there)


@pytest.mark.parametrize("where", ["app", "phone"])
def test_a_missing_sdk_names_no_install_line_in_the_app_or_on_the_phone(
    where: str,
    monkeypatch: pytest.MonkeyPatch,
    shown: Callable[[str, Callable[[], Any]], Any],
    fake_home: Path,
) -> None:
    # The green row an untouched machine's `--live` doctor shows (the one way to it): asked of
    # the row itself, as neither the phone nor the app ever runs `--live`.
    monkeypatch.setattr(ops, "sdk_presence", lambda: ops.SdkPresence(False, None, None, False))

    def row() -> DoctorCheck:
        return ops._check_sdk(on=False, live=False, deployable=False)

    shell = shown("shell", row).detail
    there = shown(where, row).detail

    said = (
        "SDK not installed — the proxy lane still traces model traffic, but rlx cannot ship "
        "its own insights as spans"
    )
    assert shell.startswith(f"{said} ("), shell
    assert there == said, there


# --- the phone's lane verdict ------------------------------------------------------------------


def test_the_phone_s_lane_verdict_names_no_flag_or_command(
    monkeypatch: pytest.MonkeyPatch, fake_home: Path, probed: list[str]
) -> None:
    """The phone's card says the details of the rows that fail (``_lane_verdict``), worked out
    where the Remote's gate answers the phone (``for_the_phone``), as the service's process
    does with no app up. Tracing on with no key, an SDK that cannot import, and a proxy that
    does not answer (stubbed: no port is probed, reviewer #5417): the rows that fail say what
    is wrong, never a flag or a command, and the key's row says where rlx runs, where the
    CLI's doctor says this shell."""
    _configure(enabled=True, key=False, monkeypatch=monkeypatch)
    presence = ops.SdkPresence(False, "/usr/local/bin/explainability", "1.2.0", False)
    monkeypatch.setattr(ops, "sdk_presence", lambda: presence)
    monkeypatch.setattr(remote_server, "_doctor_cache", None)

    with prog.for_the_phone():
        verdict = remote_server._lane_verdict(None)
    shell = [row for row in ops.checks() if row.status is CheckStatus.fail]

    assert verdict.red, "the premise: a row fails"
    _says_nothing_of_the_shell(*verdict.red)
    assert prog.in_app() is False, "the service's process: no app up"
    [key_row] = [line for line in verdict.red if line.startswith("explainability config: ")]
    assert key_row.endswith("is not set where rlx runs"), key_row
    [shell_key] = [row for row in shell if row.name == "explainability config"]
    assert shell_key.detail.endswith("is not set in this shell"), shell_key.detail
    assert probed, "the proxy was asked, of the stub alone"


# --- the Doctor's anthropic routing row ---------------------------------------------------------


def test_the_routing_row_s_fix_is_the_shell_s_and_the_app_says_its_own_way(
    monkeypatch: pytest.MonkeyPatch, fake_home: Path
) -> None:
    """A role's preset that still points at a proxy of ours tracing no longer uses: the
    ``anthropic routing`` row warns, and its fix is the shell's (``aisquare explainability
    reset``), which the app's Doctor says as ``ui_way``. The row's detail names where, never a
    command or a binding; a binding's own ``team bind … --unset`` fix is
    ``explainability reset``'s, at a shell, and never in the row."""
    from tests.test_explainability_routing import PROXY
    from tests.test_explainability_routing import _configure as _traced_once

    _traced_once(enabled=False)
    config = load_config()
    config.team.profiles["coder"] = _profile()
    config.team.profiles["coder"].env["ANTHROPIC_BASE_URL"] = PROXY
    save_config(config)

    monkeypatch.delenv(prog.IN_APP_ENV, raising=False)
    shell = diagnostics._check_anthropic_routing(server=FakeServer(running=False))
    [binding] = [
        s
        for s in ops.routing_sources(server=FakeServer(running=False), env={})
        if s.kind == "binding"
    ]
    monkeypatch.setenv(prog.IN_APP_ENV, "1")
    app = diagnostics._check_anthropic_routing(server=FakeServer(running=False))

    assert shell.status is CheckStatus.warn and shell.fix == ops.reset_command(), shell
    assert "team bind coder --unset ANTHROPIC_BASE_URL" in binding.fix, binding.fix
    assert names_a_command(shell.fix), "never shown as it is"
    assert app.fix == shell.fix, "the manager is handed the shell's fix whole"
    _says_nothing_of_the_shell(app.detail, ui_way(app, {}) or "", render_checks([app]).plain)
    assert "--unset" not in shell.detail + (shell.fix or ""), "the binding's fix is not the row's"


# --- the phone's explainability card (the manager's decision on #84, #5415) -----------------------


def test_the_phone_s_card_names_no_install_command_from_a_server_started_the_service_way(
    fleet_home: str,  # noqa: F811
    runtime: remote_server.Runtime,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The card said 'explainability SDK not installed (pip install --upgrade
    "aisquare-cli[explainability]")' on a person's page. Asked of a server built as the rlx
    service builds it (no app up: the gate answers the phone), it says where the extra goes.
    The card is only ever a phone's (the Remote's own sentences ask no process, which
    tests/test_remote_phone_words.py holds), so it says so however it is asked; the CLI's
    hint, install_hint, is byte for byte what it was."""
    monkeypatch.setattr(ops, "sdk_presence", lambda: ops.SdkPresence(False, None, None, False))
    monkeypatch.setattr(ops, "checks", lambda *a, **k: [])
    monkeypatch.setattr(remote_server, "_doctor_cache", None)
    app = remote_server.build_app(runtime, sources=remote_server.live_sources(), dist_dir=tmp_path)
    with make_client(app) as client:
        unlocked = client.post(f"/r/{runtime.token}/api/unlock", json={"password": PASSWORD})
        assert unlocked.status_code == 200
        card = client.get(f"/r/{runtime.token}/api/explainability/coder-1").json()

    assert prog.in_app() is False, "the service's process: no app up"
    said = f"explainability SDK not installed ({explainability_service.INSTALL_WORDS})"
    assert card["reason"] == said, card
    _says_nothing_of_the_shell(card["reason"])
    assert "pip" not in card["reason"]
    assert remote_server.live_sources().explainability("coder-1", None)["reason"] == said
    assert explainability_service.install_hint() in (
        explainability_service.INSTALL_HINT,
        explainability_service.EDITABLE_INSTALL_HINT,
    ), "the CLI's hint, unchanged"
    assert (
        explainability_service.INSTALL_HINT
        == 'pip install --upgrade "aisquare-cli[explainability]"'
    )


# --- asq's Ship action (the manager's decision on #84, #5462) ------------------------------------


@pytest.mark.parametrize("editable", [False, True], ids=["installed", "editable"])
def test_the_app_s_ship_action_names_no_install_line_and_the_cli_s_is_byte_for_byte(
    editable: bool, monkeypatch: pytest.MonkeyPatch, fake_home: Path
) -> None:
    """asq's Ship button shows ``ship_once``'s reason as is (``ship_spool``, in a thread worker
    of the app's). With shipping set up and the extra missing that reason said the shell's
    install line, ``pip install --upgrade "aisquare-cli[explainability]"`` (or the editable
    checkout's ``pip uninstall`` recovery), on a person's page. asq says where the extra goes;
    ``explainability ship`` says, and ``--json`` carries, the text it always did."""
    config = load_config()
    config.explainability.ship = True
    config.explainability.target = "stg"
    config.explainability.targets["stg"] = ExplainabilityTarget(gateway_url=GATEWAY)
    save_config(config)
    monkeypatch.setenv("EXPLAINABILITY_API_KEY", "wk-test")
    monkeypatch.setattr(explainability_service, "sdk_available", lambda: False)
    monkeypatch.setattr(explainability_service, "running_editable", lambda: editable)
    buffered = [Path("one.json"), Path("two.json")]
    monkeypatch.setattr(outbox, "pending", lambda limit=None: buffered)
    said = "explainability extra not installed, 2 buffered — "
    hint = explainability_service.install_hint(editable=editable)

    printed = CliRunner().invoke(cli_app, ["explainability", "ship"], catch_exceptions=False)
    carried = CliRunner().invoke(
        cli_app, ["--json", "explainability", "ship"], catch_exceptions=False
    )
    prog.enter_app()
    try:
        with ThreadPoolExecutor(1) as worker:
            notice = worker.submit(ship_spool).result()
    finally:
        prog.leave_app()

    assert printed.exit_code == 0, printed.output
    assert printed.output == f"{said}{hint}\n"
    assert json.loads(carried.output)["reason"] == f"{said}{hint}", carried.output
    assert notice.message == f"{said}{explainability_service.INSTALL_WORDS}", notice
    assert notice.severity == "warning"
    _says_nothing_of_the_shell(notice.message)
    assert "pip" not in notice.message
    assert not names_a_command(notice.message)
    assert "pip " in hint, "the premise: the shell's names its pip line"
