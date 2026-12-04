"""Redaction set to "off" never sends a pasted key unnoticed (SH2).

With redaction off, a prompt is spooled for the explainability gateway as typed, and a
password or key pasted into it goes with it: ``core.redaction.redact`` returns the text
untouched at that level, by design ("someone who sets this has decided"). Only an explicit
opt-out gets there, but nothing said what it meant. The setting was changed in silence, and
the status and doctor rows read "insights leave this machine exactly as typed". And the offer
to ship at ``init``, its question and its receipt said "credentials redacted at
config.redaction.level" whatever the level: at the moment of consent, to someone whose
credentials were about to leave as typed.

The choice (option b of the task): ``off`` keeps doing what it says, and it is now said
plainly where it is set, where it is agreed to and where it is checked. The default level,
``standard``, spools exactly what it spooled before. A spool and an outbox only in the test's
own home.

Said whole (#8050 m1): the level governs more than shipping. A hand-over's brief to another
agent, whose vendor may be another company (``services.handoff``), and what goes to the CI
experiment (``services.ci_augment``, ``services.ci_recall``) leave as typed at ``off`` too,
and the words named only the gateway.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import typer
from typer.testing import CliRunner

from aisquare.cli import root as root_cli
from aisquare.cli.app import app
from aisquare.core import insights, outbox
from aisquare.core import program as prog
from aisquare.core.config import AppConfig, ExplainabilityTarget, load_config, save_config
from aisquare.core.redaction import MARKER
from aisquare.models import CheckStatus, RedactionLevel
from aisquare.services import explainability as explainability_service
from aisquare.services import explainability_ops as ops
from aisquare.services import hooks as hooks_service
from aisquare.services import lifecycle

# A prompt recorded in a directory nobody added (``tmp_path``), as the shipping tests record.
pytestmark = pytest.mark.usefixtures("project_capture")

PASTED_KEY = "ghp" + "_AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
"""A made-up GitHub token, of the shape ``tests/test_shipping_redaction`` plants (assembled so
no scanner takes it for a live one), pasted into a prompt. Not named a secret: CodeQL reads
such a name as real secret data, and its way into the spool as clear-text storage (#26)."""

PLAIN = (
    "as typed",
    "password, key or token",
    "explainability gateway",
    "CI experiment",
    "hand-over's brief",
    "another company's",
)
"""What the words for ``off`` must say: the text leaves unchanged, what that carries, and every
way out the level governs: shipping, the CI experiment and a hand-over to another agent, whose
vendor may be another company."""


def _configure(level: RedactionLevel, *, ship: bool = True) -> None:
    """A machine pointed at a deployment, so doctor shows its explainability section."""
    config = AppConfig()
    config.redaction.level = level
    config.explainability.ship = ship
    config.explainability.gateway_url = "https://gateway.example"
    config.explainability.targets = {
        config.explainability.target: ExplainabilityTarget(gateway_url="https://gateway.example")
    }
    save_config(config)
    insights.reset_cache()


@pytest.fixture(autouse=True)
def _fresh() -> None:
    insights.reset_cache()


def _says_plainly(text: str) -> None:
    flat = " ".join(text.split())
    for words in PLAIN:
        assert words in flat, (words, flat)
    assert "redaction.level" not in flat, "no setting's key in what a person reads (R13)"


# --- where it is checked: the doctor row and the status row ----------------------------------


@pytest.mark.parametrize("ship", [True, False], ids=["shipping", "not-shipping-yet"])
def test_with_redaction_off_the_doctor_says_a_pasted_key_leaves_as_typed(ship: bool) -> None:
    _configure(RedactionLevel.off, ship=ship)

    [row] = [check for check in ops.checks() if check.name == "explainability redaction"]

    _says_plainly(row.detail)
    # A decision, not a broken machine: said, never a red or amber line (the relax principle).
    assert row.status is CheckStatus.ok
    assert ("nothing is being shipped yet" in row.detail) is not ship


def test_with_redaction_off_the_status_says_it_beside_the_spool(runner: CliRunner) -> None:
    _configure(RedactionLevel.off)

    shown = runner.invoke(app, ["explainability", "status"], catch_exceptions=False).output

    [line] = [line for line in shown.splitlines() if line.startswith("redaction:")]
    _says_plainly(line)
    payload = json.loads(
        runner.invoke(app, ["--json", "explainability", "status"], catch_exceptions=False).output
    )
    assert payload["redaction"] == "off", "a script reads the level by its name"


# --- where it is read: asq's Explainability tab and Remote's card (#8050 n1) -----------------


def test_with_redaction_off_asq_s_explainability_tab_says_it() -> None:
    """The tab's status block as the tab draws it (``render_status``, the text its status
    ``Static`` shows): its ``redaction`` row says it whole, as the CLI's line does."""
    from aisquare.cli.ui.views.explainability import render_status, status_report

    _configure(RedactionLevel.off)

    shown = render_status(status_report()).plain
    [line] = [line for line in shown.splitlines() if line.startswith("redaction:")]
    _says_plainly(line)
    assert line.split(":", 1)[1].strip() == ops.redaction_summary(RedactionLevel.off), (
        "the whole sentence, as the CLI's line shows it"
    )


def test_with_redaction_off_remote_s_card_says_it() -> None:
    """Remote's explainability card carries the machine's policy
    (``remote_server._explainability_policy``): its ``redaction`` says it whole too."""
    from aisquare.services import remote_server

    _configure(RedactionLevel.off)

    policy = remote_server._explainability_policy()
    assert policy is not None
    _says_plainly(str(policy["redaction"]))


# --- where it is set ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "argv",
    [["config", "redaction", "off"], ["config", "set", "redaction.level", "off"]],
    ids=["redaction", "set"],
)
def test_turning_redaction_off_says_what_then_leaves_the_machine(
    runner: CliRunner, argv: list[str]
) -> None:
    result = runner.invoke(app, argv)

    assert result.exit_code == 0, result.output
    assert load_config().redaction.level is RedactionLevel.off
    assert "redaction.level = off" in result.stdout
    _says_plainly(result.stdout.split("redaction.level = off", 1)[1])
    assert "explainability gateway" in result.stdout
    # A script reading --json gets the value and nothing else.
    scripted = runner.invoke(app, ["--json", *argv])
    assert json.loads(scripted.stdout) == {"redaction.level": "off"}


@pytest.mark.parametrize("level", ["standard", "strict"])
def test_any_other_level_is_set_with_no_note(runner: CliRunner, level: str) -> None:
    result = runner.invoke(app, ["config", "redaction", level])

    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == f"redaction.level = {level}"


def test_the_other_levels_rows_read_as_they_did() -> None:
    """Only ``off``'s words changed; the default's and ``strict``'s are byte for byte."""
    assert ops.redaction_summary(RedactionLevel.standard) == (
        "standard — credentials are removed from insights leaving this machine "
        "(paths and hostnames are kept); local capture keeps what you typed"
    )
    assert ops.redaction_summary(RedactionLevel.strict) == (
        "strict — credentials plus identity (emails, home paths) are removed from "
        "insights leaving this machine; local capture keeps what you typed"
    )


# --- what is spooled: off as typed, the default as before ------------------------------------


def _spooled(isolated_home: Path) -> list[dict[str, object]]:
    assert outbox.root().is_relative_to(isolated_home), "the test's own home, never the real one"
    return [json.loads(path.read_text(encoding="utf-8")) for path in outbox.pending()]


def test_the_default_level_spools_what_it_spooled_before(
    isolated_home: Path, tmp_path: Path
) -> None:
    _configure(RedactionLevel.standard)
    hooks_service.capture_prompt(f"why does this fail?\n{PASTED_KEY}\nplease help", tmp_path)

    [record] = _spooled(isolated_home)
    assert record["text"] == f"why does this fail?\n{MARKER}\nplease help"
    assert set(record) == {
        "v", "kind", "at", "text", "run_key", "run_trace_id", "event_id", "session_id",
        "project_id", "event_kind", "task_id", "seq", "role",
    }  # fmt: skip
    assert record["kind"] == "prompt"


def test_off_still_spools_the_prompt_as_typed_as_it_says(
    isolated_home: Path, tmp_path: Path
) -> None:
    """The decision is kept, not overruled: what the words say is what happens."""
    _configure(RedactionLevel.off)
    typed = f"key is {PASTED_KEY}"

    hooks_service.capture_prompt(typed, tmp_path)

    [record] = _spooled(isolated_home)
    assert record["text"] == typed


# --- where it is agreed to: the offer at init, its question and its receipt ------------------

GATEWAY = "https://gateway.example"
WHAT = (
    "your prompts, board notes, task claims and session events (no file contents, no model traffic)"
)
WAS = f"{WHAT}, credentials redacted at config.redaction.level"
"""What the offer said at every level until SH2's fold (rc, e8a401a2)."""


def _offered(monkeypatch: pytest.MonkeyPatch) -> None:
    """The explainability step can be taken here (a gateway found, the extra installed), and
    the person at the terminal is asked."""
    monkeypatch.setattr(
        explainability_service,
        "shipping_offer",
        lambda: explainability_service.ShippingOffer(
            available=True, reason="", gateway_url=GATEWAY
        ),
    )
    monkeypatch.setattr(
        explainability_service,
        "configure_shipping",
        lambda: SimpleNamespace(configured=True, gateway_url=GATEWAY, reason=""),
    )
    terminal = SimpleNamespace(stdin=SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(root_cli, "sys", terminal)


def _said(where: str, monkeypatch: pytest.MonkeyPatch) -> str:
    """What ``init`` shows a person about shipping: the offer when it is not asked, the
    question at a terminal, the receipt once they said yes."""
    if where == "offer":
        [line] = lifecycle._explainability_step(None)
        return line
    if where == "receipt":
        [line] = lifecycle._explainability_step(True)
        return line
    asked: list[str] = []

    def confirm(text: str, default: bool = False) -> bool:
        asked.append(text)
        return False

    monkeypatch.setattr(typer, "confirm", confirm)
    assert root_cli._explainability_decision(None) is False
    [question] = asked
    return question


WHERE = ["offer", "question", "receipt"]


@pytest.mark.parametrize("where", WHERE)
def test_with_redaction_off_the_offer_to_ship_says_a_pasted_key_leaves_as_typed(
    monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    _configure(RedactionLevel.off, ship=False)
    _offered(monkeypatch)

    said = _said(where, monkeypatch)

    _says_plainly(said)
    assert "credentials redacted" not in said, "never promised where it is not done"
    assert WHAT in said


@pytest.mark.parametrize("level", [RedactionLevel.standard, RedactionLevel.strict])
@pytest.mark.parametrize("where", WHERE)
def test_at_any_other_level_the_offer_says_what_it_said_less_the_setting_s_key(
    monkeypatch: pytest.MonkeyPatch, where: str, level: RedactionLevel
) -> None:
    """Byte for byte as before, but for the key it ended on (R13): the level by its name."""
    _configure(level, ship=False)
    _offered(monkeypatch)
    now = WAS.replace("config.redaction.level", f"the {level.value} level")

    said = _said(where, monkeypatch)

    expected = {
        "offer": (
            f"Explainability: this machine can ship {now} to {GATEWAY}. "
            "Off until you ask for it" + prog.shell_advice(": aisquare init --explainability")
        ),
        "question": f"Ship {now} to the explainability gateway?",
        "receipt": (
            f"Explainability on: shipping {now} to {GATEWAY}."
            + prog.shell_advice(" Drain with: aisquare explainability ship")
        ),
    }
    assert said == expected[where]
