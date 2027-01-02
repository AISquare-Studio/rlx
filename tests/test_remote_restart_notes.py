"""PL7: the phone shows a restart's notes, and says a refusal is settled on the machine.

Remote's page dropped the notes ``fleet restart`` returns, which the app toasts one by one:
the account it chose, what the launch could not keep. A refusal that a Restart or a Switch
from the phone met named a page of asq's that the phone does not have: "choose one in
Settings ▸ App settings ▸ Agent settings ▸ Advanced ▸ Roles". Now:

- ``api/agent/restart`` answers the receipt's notes in the phone's words. The page draws
  them once (a failure its toast says is not said again), beside the row the restart
  started, in the agent's view and on the Fleet tab, until another row holds the label.
  ``tests/js/remote_restart_notes.js`` is fed the real handler's body. A Switch's answer
  carries its notes as a restart's does, and the page draws them the same (#8211).
- Every sentence built for the phone (``program.for_the_phone``) says each of asq's places
  as rlx's, on the machine, and so does one of rlx's board lines on the Board tab
  (``core.places``: each place named once, beside the phone's words for it).
- asq's words and the CLI's are byte for byte rc's.
"""

from __future__ import annotations

import ast
import dataclasses
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from aisquare.cli.ui import icons
from aisquare.core import harness
from aisquare.core import program as prog
from aisquare.core.agent_adapters import get_adapter
from aisquare.core.agent_adapters.types import PRESETS_IN_SETTINGS, PermissionIntent
from aisquare.core.config import FleetRoleSettings
from aisquare.core.places import ON_THE_MACHINE, on_the_machine
from aisquare.models import ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services.fleet import FleetError, RestartReceipt, SwitchReceipt
from tests.test_remote_actions import (  # noqa: F401 - fixtures, by name
    LABEL,
    PINNED,
    FakeNeeds,
    Phone,
    Receipts,
    _row,
    clock,
    log,
    needs,
    pane,
    phone,
    project,
    receipts,
    runtime,
)
from tests.test_remote_page import _node_report

NOTES_HARNESS = Path(__file__).resolve().parent / "js" / "remote_restart_notes.js"
SRC = Path(__file__).resolve().parents[1] / "src" / "aisquare"
CODEX = get_adapter("codex")

ACCOUNT_NOTE = "accounts: slot 2 has the most headroom left"
CLAIMS = "claims: 1 claim could not be released (database is locked)"
LEGACY_SHELL = (
    "Legacy fleet extra_args apply only to Claude Code; use "
    "fleet.roles.coder.agent_args.codex for native arguments"
)
LEGACY_APP = (
    "the coder role's legacy extra args apply only to Claude Code; give Codex its own args in "
    f"the coder preset, in {PRESETS_IN_SETTINGS}"
)
"""The note ``fleet._launch_binary`` toasts at every Codex spawn and restart of a role with
legacy extra args, in the CLI's and asq's words."""


def _restart_noting(monkeypatch: pytest.MonkeyPatch, done: RestartReceipt) -> None:
    """``fleet.restart``, scripted: the dialog guard first, as the fleet asks it, then a
    receipt whose notes are built in the call, as the fleet builds them: an account's note,
    the legacy-args note, a failure (also among ``failures``), and the account's note again."""

    def restart(*args: Any, **kwargs: Any) -> RestartReceipt:
        kwargs["before_stop"]()
        legacy = prog.shell_advice(LEGACY_SHELL, app=LEGACY_APP)
        return RestartReceipt(
            replaced=done.replaced,
            started=done.started,
            resumed=True,
            was_running=True,
            tmux_session=done.tmux_session,
            notes=[ACCOUNT_NOTE, legacy, CLAIMS, ACCOUNT_NOTE],
            failures=[CLAIMS],
        )

    monkeypatch.setattr(fleet_service, "restart", restart)


def test_a_restart_from_the_phone_answers_its_notes_and_the_page_draws_them_beside_the_agent(
    phone: Phone,  # noqa: F811
    needs: FakeNeeds,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    receipts: Receipts,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _row(project)
    _restart_noting(monkeypatch, receipts.restart)
    legacy_on_the_phone = (
        "the coder role's legacy extra args apply only to Claude Code; give Codex its own args "
        "in the coder preset, in rlx's presets on the machine"
    )

    response = phone.post("agent/restart", **PINNED)

    assert response.status_code == 200, response.text
    answer = response.json()
    assert answer["notes"] == [ACCOUNT_NOTE, legacy_on_the_phone, CLAIMS, ACCOUNT_NOTE]
    assert answer["failures"] == [CLAIMS]
    assert (answer["started"]["id"], answer["replaced"]["id"]) == ("agt_two", "agt_one")
    report = _node_report(NOTES_HARNESS, env={"ASQ_RESTART_ANSWER": json.dumps(answer)})
    view = report["agentView"]
    beside = ["From its launch:", ACCOUNT_NOTE, legacy_on_the_phone]
    assert view["before"] == []
    assert view["answered"]["noted"] == [], "nothing beside the row the fleet still names"
    assert view["answered"]["toasts"] == [f"Restarted {LABEL}, but not all of it: {CLAIMS}"]
    assert view["started"] == [beside], "each note once; the failure is the toast's"
    assert view["again"] == [beside], "drawn once over three more fleet frames, not once each"
    assert view["tab"] == [f"row {LABEL}", "notes: " + " | ".join(beside)]
    assert view["later"] == [f"row {LABEL}"], "another row under the label: not its notes"
    assert report["ledger"]["noted"] == [beside], "an answer the ledger brings back too"


SWITCH_NOTE = "headroom: slot 2 has the most left"


def test_a_switch_from_the_phone_answers_its_notes_and_the_page_draws_them_as_a_restart_s(
    phone: Phone,  # noqa: F811
    needs: FakeNeeds,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    receipts: Receipts,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Switch answers its receipt's notes as a Restart does (Remote's switch handler), and the
    page dropped them (#8211, MINOR 2): a switch at a usage limit is the phone's common case.
    They are drawn as a restart's are, from the sheet's answer and from the ledger's."""
    _row(project)

    def switch(*args: Any, **kwargs: Any) -> SwitchReceipt:
        kwargs["before_stop"]()
        notes = [SWITCH_NOTE, "resumed its transcript", SWITCH_NOTE]
        return dataclasses.replace(receipts.switch, notes=notes)

    monkeypatch.setattr(fleet_service, "switch", switch)

    response = phone.post("agent/switch", **PINNED)

    assert response.status_code == 200, response.text
    answer = response.json()
    assert answer["notes"] == [SWITCH_NOTE, "resumed its transcript", SWITCH_NOTE]
    assert (answer["started"]["id"], answer["stopped"]["id"]) == ("agt_two", "agt_one")
    env = {"ASQ_RESTART_ANSWER": json.dumps(answer), "ASQ_ACTION": "switch"}
    report = _node_report(NOTES_HARNESS, env=env)
    view = report["agentView"]
    beside = ["From its launch:", SWITCH_NOTE, "resumed its transcript"]
    assert view["answered"]["toasts"] == [f"Switched {LABEL}"]
    assert view["answered"]["noted"] == [], "nothing beside the row the fleet still names"
    assert view["started"] == view["again"] == [beside], "each note once, drawn once"
    assert view["tab"] == [f"row {LABEL}", "notes: " + " | ".join(beside)]
    assert view["later"] == [f"row {LABEL}"], "another row under the label: not its notes"
    assert report["ledger"]["noted"] == [beside], "an answer the ledger brings back too"


def test_the_notes_are_the_app_s_words_in_the_app_and_the_shell_s_at_a_shell() -> None:
    """asq toasts the receipt's notes as rc did, and the CLI prints them as rc did."""
    assert prog.shell_advice(LEGACY_SHELL, app=LEGACY_APP) == LEGACY_SHELL
    prog.enter_app()
    try:
        app = prog.shell_advice(LEGACY_SHELL, app=LEGACY_APP)
    finally:
        prog.leave_app()
    assert app == (
        "the coder role's legacy extra args apply only to Claude Code; give Codex its own args in "
        "the coder preset, in Settings ▸ App settings ▸ Agent settings ▸ Advanced ▸ Presets"
    )


def _raises(error: Exception) -> None:
    raise error


REFUSALS: dict[str, tuple[Callable[[], object], str, str, str]] = {
    # Codex's clash of a role's permission with its sandbox: auto review runs only in
    # workspace-write.
    "full-auto": (
        lambda: CODEX.permission_args(PermissionIntent.parse("full:auto"), "coder", []),
        "Codex reviews approvals automatically only in the workspace-write sandbox; use "
        "full:ask or full:never",
        "Codex reviews approvals automatically only in the workspace-write sandbox; choose "
        "full:ask or full:never as the role's permission in Settings ▸ App settings ▸ Agent "
        "settings ▸ Advanced ▸ Roles",
        "Codex reviews approvals automatically only in the workspace-write sandbox; choose "
        "full:ask or full:never as the role's permission in rlx's role settings on the machine",
    ),
    "approve-for-me-beside-a-sandbox": (
        lambda: CODEX.fleet_args(
            "coder", "coder-1", None, sandbox="read-only", approve_for_me=True
        ),
        "Codex --approve-for-me reviews approvals in the workspace-write sandbox and cannot run "
        "with --sandbox read-only; set fleet.roles.coder.approve_for_me = false to use it",
        "Codex's approve for me reviews approvals only in the workspace-write sandbox, so it "
        "cannot run with the read-only sandbox: turn approve for me off for coder, or choose "
        "another sandbox and approval, in Settings ▸ App settings ▸ Agent settings ▸ Advanced ▸ "
        "Roles",
        "Codex's approve for me reviews approvals only in the workspace-write sandbox, so it "
        "cannot run with the read-only sandbox: turn approve for me off for coder, or choose "
        "another sandbox and approval, in rlx's role settings on the machine",
    ),
    "a-permission-it-cannot-read": (
        lambda: fleet_service._permission_intent(
            "coder", FleetRoleSettings(permission="bogus"), None, native_given=False
        ),
        "fleet.roles.coder.permission: permission intent must be WRITE:APPROVALS with WRITE one "
        "of read_only, workspace, full and APPROVALS one of ask, auto, never, not 'bogus'",
        "the coder role's permission (bogus) cannot be read: choose one in Settings ▸ App "
        "settings ▸ Agent settings ▸ Advanced ▸ Roles",
        "the coder role's permission (bogus) cannot be read: choose one in rlx's role settings "
        "on the machine",
    ),
    "a-binary-not-on-path": (
        lambda: _raises(
            fleet_service._not_on_path(
                harness.BinaryResolution(binary="claude-x", source="config"), bin_flag=False
            )
        ),
        "'claude-x' is not on your PATH (chosen by: config) — install it, or change the role's "
        "binding",
        "'claude-x' is not on your PATH (the role's preset) — install it, or change the role's "
        "preset in Settings ▸ App settings",
        "'claude-x' is not on your PATH (the role's preset) — install it, or change the role's "
        "preset in rlx's settings on the machine",
    ),
}
"""Refusals a restart from the phone can meet as it replays the launch, each built by the
fleet's or the agent's own code: its build, then rc's words at a shell and in asq, then the
phone's."""


def _refused(build: Callable[[], object]) -> str:
    with pytest.raises((ValueError, FleetError)) as refused:
        build()
    return str(refused.value)


@pytest.mark.parametrize("name", sorted(REFUSALS))
def test_a_refusal_a_restart_from_the_phone_meets_says_it_is_settled_on_the_machine(
    phone: Phone,  # noqa: F811
    needs: FakeNeeds,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    build, _shell, _app, on_the_phone = REFUSALS[name]

    def restart(*args: Any, **kwargs: Any) -> RestartReceipt:
        try:
            build()
        except ValueError as exc:  # as the fleet raises a launch's refusal (`_permission_flags`)
            raise FleetError(str(exc)) from exc
        raise AssertionError("the refusal's premise: it refuses")

    _row(project)
    monkeypatch.setattr(fleet_service, "restart", restart)

    response = phone.post("agent/restart", **PINNED)

    said = response.json()["message"]
    assert response.status_code >= 400 and said == on_the_phone
    assert "on the machine" in said
    assert "▸" not in said and "Settings" not in said, "no page of asq's"


def test_the_refusal_of_an_install_the_sandbox_writes_says_rlx_s_agent_setup_on_the_phone(
    phone: Phone,  # noqa: F811
    needs: FakeNeeds,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A Restart or a Switch from the phone can meet the refusal of an rlx install the launch's
    sandbox may write (``store_broker._remedy``, raised by fleet's
    ``_refuse_an_install_the_sandbox_writes``). It named Welcome's agent step, a screen of
    asq's (#8211, MINOR 1). The phone says rlx's agent setup on the machine; asq's words are
    rc's."""
    from aisquare.core.agent_adapters.types import SandboxWrites
    from aisquare.services import store_broker

    temporary = tmp_path.resolve()
    writes = SandboxWrites(writable=(temporary,), temporary=(temporary,))

    def restart(*args: Any, **kwargs: Any) -> RestartReceipt:
        raise FleetError(store_broker._remedy(temporary / "rlx-install", writes))

    _row(project)
    monkeypatch.setattr(fleet_service, "restart", restart)

    response = phone.post("agent/restart", **PINNED)
    prog.enter_app()
    try:
        in_asq = store_broker._remedy(temporary / "rlx-install", writes)
    finally:
        prog.leave_app()

    assert in_asq == (
        f"reinstall rlx outside {temporary}, which every such sandbox may write, with rlx's "
        "installer, connect the agent's hooks with that install (Connect, on Welcome's agent "
        "step), then launch again"
    )
    said = response.json()["message"]
    assert response.status_code >= 400
    assert said == in_asq.replace(
        "Connect, on Welcome's agent step", "rlx's agent setup on the machine"
    )
    assert "Welcome" not in said


@pytest.mark.parametrize("name", sorted(REFUSALS))
def test_the_refusal_s_words_in_asq_and_at_a_shell_are_rc_s(name: str) -> None:
    build, shell, app, _phone = REFUSALS[name]
    assert _refused(build) == shell
    prog.enter_app()
    try:
        assert _refused(build) == app
    finally:
        prog.leave_app()


def test_the_phone_s_words_for_each_place_name_no_page_and_say_them_once() -> None:
    for _place, words in ON_THE_MACHINE:
        assert words.endswith(" on the machine") and "▸" not in words, words
        assert not any(other.search(words) for other, _ in ON_THE_MACHINE), words
    sentence = (
        "choose one in Settings ▸ App settings ▸ Agent settings ▸ Advanced ▸ Roles; or the "
        "preset in Settings ▸ App settings; add one on the Accounts page"
    )
    said = on_the_machine(sentence)
    assert said == (
        "choose one in rlx's role settings on the machine; or the preset in rlx's settings on "
        "the machine; add one in rlx's accounts on the machine"
    )
    assert on_the_machine(said) == said
    # A tab of App settings the table does not name stays whole, never half said.
    tray = "name one in App settings ▸ User preferences ▸ Tray"
    deeper = f"{icons.SETTINGS_NAME} ▸ App settings ▸ User preferences ▸ Advanced ▸ Ask again"
    assert (on_the_machine(tray), on_the_machine(deeper)) == (tray, deeper)


ASQ_PLACE = re.compile(r"(?<!System )Settings ▸|App settings|Accounts page|Spawn dialog|Welcome")
"""A page of asq's a sentence names (macOS's own System Settings aside). Remote's own
sentences name its page on the machine as ``rlx's Settings > Remote control, on the machine``
(``remote_server.REMOTE_CONTROL``), as they did."""

NOT_ON_THE_PHONE: dict[str, str] = {
    "services/diagnostics.py::_experimental_check": "a doctor row; the phone shows none",
    "services/service_tray.py::why_no_tray": "the tray's",
    "services/tray.py::terminal_argv": "the tray's Open rlx",
    "core/experimental.py::<module>": "what an agent's box in Settings says; in no refusal",
    "core/experimental.py::remote_off": "the CLI's refusal while Remote is off: a phone is "
    "served only while it is on",
    "core/spawn.py::<module>": "a seam's description (test_spawn_seams), not a sentence",
    "services/diagnostics.py::_coders_missed": "the Doctor's claude-code row; the phone shows none",
    "services/share/state.py::why_not": "why the share card may not be offered (SHR1): read by "
    "asq's own offer; the phone shows none",
    "services/star.py::why_not": "why the GitHub star ask may not show (ST1): said by `star "
    "status` and read by asq's own ask; the phone shows none",
}
"""The sentences of ``services`` and ``core`` naming a page of asq's that the phone's words
would keep, each with why the phone never gets it (PL7, objective 3)."""


def _sentences(path: Path) -> list[tuple[str, str]]:
    """``(function, text)`` of each string ``path`` holds but its docstrings."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    owner: dict[int, str] = {}
    for function in ast.walk(tree):
        if isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
            for node in ast.walk(function):
                owner.setdefault(id(node), function.name)
    return [
        (owner.get(id(node), "<module>"), node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs
    ]


def test_every_place_of_asq_s_a_shared_sentence_names_is_said_on_the_machine_or_listed() -> None:
    """Each string of ``services`` and ``core`` naming a page of asq's: the place table says
    it on the machine, or :data:`NOT_ON_THE_PHONE` says why the phone never gets it.

    A sentence reaches the phone through ``program.shell_advice`` (a refusal or a note built
    for it) or the board relay (``remote_server.remote_board_text``), and both say it with
    ``places.on_the_machine``. This holds the table to every place a sentence spells: a new
    one, or a new spelling, is said on the machine or listed here."""
    kept: dict[str, list[str]] = {}
    for path in sorted([*(SRC / "services").rglob("*.py"), *(SRC / "core").rglob("*.py")]):
        where = path.relative_to(SRC).as_posix()
        if where == "core/places.py":
            continue
        for function, text in _sentences(path):
            if ASQ_PLACE.search(on_the_machine(text)):
                kept.setdefault(f"{where}::{function}", []).append(text)
    assert sorted(kept) == sorted(NOT_ON_THE_PHONE), {
        key: texts for key, texts in kept.items() if key not in NOT_ON_THE_PHONE
    }


def test_the_sweep_catches_what_it_is_for(tmp_path: Path) -> None:
    source = tmp_path / "refusal.py"
    source.write_text(
        '"""A module naming Settings ▸ App settings in its docstring."""\n'
        "def refuse():\n"
        '    """And in a function\'s: the Spawn dialog."""\n'
        '    said = "turn it on in App settings ▸ User preferences ▸ Tray"\n'
        '    ok = "choose one in Settings ▸ App settings ▸ Agent settings ▸ Advanced ▸ Roles"\n'
        '    mac = "turned off in System Settings ▸ General ▸ Login Items"\n'
        "    return said, ok, mac\n",
        encoding="utf-8",
    )
    kept = [
        (function, text)
        for function, text in _sentences(source)
        if ASQ_PLACE.search(on_the_machine(text))
    ]
    assert kept == [("refuse", "turn it on in App settings ▸ User preferences ▸ Tray")]


def test_a_board_line_of_rlx_s_says_on_the_phone_where_on_the_machine() -> None:
    """The Board tab shows rlx's own lines (``remote_board_text``): a captain's hand-over
    refused while the captain is off said asq's Settings page."""
    from aisquare.core import experimental
    from aisquare.services import remote_server

    stored = f"captain: not switched — {experimental.captain_off()}"
    shown = remote_server.remote_board_text("handover_failed", stored)
    assert shown == (
        "captain: not switched — the captain is experimental; turn it on in rlx's experimental "
        "settings on the machine"
    )
