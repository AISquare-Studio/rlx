"""Kimi Code and Amazon Ergo accounts ship as beta in 0.10.5 (the owner, 2026-12-15).

A label only, the agents' own (``types.stage_mark``, which Codex wore in 0.10.0): each kind's
row of ``claude_provider.PROVIDERS`` says ``release_stage="beta"``, and wherever a person
chooses or sees the kind its name reads `` (beta)``: the Accounts page's add menu (dim, after
the name), the account's row (``beta`` under its name, where ``disabled`` goes, and what beta
means on hover), Spawn's account list, its default and its target picker (each names a slot
by its kind, ``Amazon Ergo (beta)``, as the add menu does) and ``accounts add --kimi`` /
``--ergo``'s help; App settings' preset account and ``rlx accounts`` in
tests/test_kimi_slots.py, on a real slot. Claude Code's and Codex's read as they did
(tests/test_release_stage.py).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console
from rich.text import Text
from textual.pilot import Pilot
from textual.widgets import Button, OptionList
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.cli.ui.account_menus import ERGO, KIMI_KEY
from aisquare.cli.ui.attach import account_text, bind_text
from aisquare.cli.ui.spawn import account_choice, default_account_label
from aisquare.core import claude_accounts as core
from aisquare.core import experimental
from aisquare.core.agent_adapters import claude_provider, registered
from aisquare.core.agent_adapters.types import stage_mark
from aisquare.core.config import RoleLaunchProfile
from aisquare.models import (
    AccountProvider,
    AccountsOverview,
    ClaudeAccount,
    ClaudeAccountStatus,
    ClaudeIdentity,
)
from aisquare.services import claude_accounts as accounts_service
from tests.test_ui_accounts import (  # noqa: F401 - the two fixtures guard every test here
    _status,
    drive,
    fleet_app,
    no_network,
    no_real_tmux,
    open_accounts,
    painted,
    row,
    settle,
)
from tests.test_ui_accounts_every_agent import CLAUDE_ONE, INSTALLS, _kimi, table_text
from tests.ui_workers import settle_until

MARK = " (beta)"
MEANS = "it works, it is new, and it may change"
"""What beta is for a person: the row's hover says it, as the CHANGELOG does."""


def _ergo(slot: int, *, alias: str | None = None, disabled: bool = False) -> ClaudeAccountStatus:
    """An Amazon Ergo slot as ``describe`` reads one: ``Amazon Bedrock key`` for its login, its
    place for the organisation, ``Amazon Ergo · pay per token`` for its plan."""
    account = ClaudeAccount(
        slot=slot,
        config_dir=Path(f"/h/.aisquare/claude-accounts/{slot}"),
        managed=True,
        alias=alias,
        disabled=disabled,
    )
    return ClaudeAccountStatus(
        account=account,
        label=core.label(account),
        identity=ClaudeIdentity(
            email="Amazon Bedrock key",
            organization="Amazon Ergo · us-west-2 · global profile (Bedrock)",
        ),
        signed_in=True,
        subscription="Amazon Ergo · pay per token",
        hooks_installed=True,
        provider=AccountProvider(
            name="ergo",
            region="us-west-2",
            base_url="https://bedrock-runtime.us-west-2.amazonaws.com",
            model="global.amazon.ergo-1.0",
        ),
    )


def _unsigned(status: ClaudeAccountStatus) -> ClaudeAccountStatus:
    """``status`` signed in as no one: a provider slot whose login cannot be read."""
    return status.model_copy(update={"identity": None, "signed_in": False})


MACHINE = AccountsOverview(
    claude=INSTALLS[core.AGENT],
    accounts=[_status(1, "me@example.com"), _kimi(4), _ergo(5), _ergo(6, disabled=True)],
    installs=INSTALLS,
)
"""A Claude Code account, a Kimi Code one, an Amazon Ergo one and a disabled Ergo one."""


@pytest.fixture
def native_kimi_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Native Kimi Code off, as 0.10.5 ships: a picker names a Kimi-key slot ``Kimi Code
    (beta)``. Beside native Kimi Code (on), ``Kimi Code key (beta)``
    (:func:`test_beside_native_kimi_code_every_picker_names_a_kimi_key_slot_by_its_key`)."""
    monkeypatch.setenv(experimental.KIMI_ENV, "0")


@pytest.fixture(autouse=True)
def one_reading(no_network: dict[str, Any]) -> None:  # noqa: F811
    """Every account's usage reads alike: what is under test is the name, not the figures."""
    no_network["usage"] = lambda account: CLAUDE_ONE


def test_kimi_code_and_amazon_ergo_are_beta_by_the_agents_own_mark() -> None:
    """Both kinds on another provider's key are beta; the agents stay stable; one mark."""
    stages = {name: row.release_stage for name, row in claude_provider.PROVIDERS.items()}
    assert stages == {"kimi": "beta", "ergo": "beta"}
    for each in claude_provider.PROVIDERS.values():
        assert each.stage_mark == stage_mark(each) == MARK
        assert claude_provider.provider_stage_mark(each.name) == MARK
    assert claude_provider.provider_stage_mark(None) == ""  # an Anthropic slot's
    assert claude_provider.provider_stage_mark("no-such-provider") == ""
    # The agents stay stable but native Kimi Code and opencode, experimental, switch or not.
    marks = {adapter.id: stage_mark(adapter) for adapter in registered()}
    behind = " (experimental)"
    assert marks == {"claude-code": "", "codex": "", "kimi": behind, "opencode": behind}


def test_the_add_menu_marks_kimi_and_ergo_beta_dim_after_the_name() -> None:
    """The ▾ beside *+ Add*: Kimi Code's and Amazon Ergo's entries read ``(beta)`` after the
    name, dim, the agents' entries no mark; the button's own words stay the name's."""

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        view = await open_accounts(pilot)
        await pilot.click("#accounts-add-kinds")
        await settle(app)
        options = app.screen.query_one("#accounts-add-options", OptionList)
        prompts = {}
        for index in range(options.option_count):
            option = options.get_option_at_index(index)
            assert isinstance(option.prompt, Text)
            prompts[option.id] = option.prompt
        await pilot.press("escape")
        await settle(app)
        return {"prompts": prompts, "button": str(view.query_one("#claude-add", Button).label)}

    seen = drive(go, overview=MACHINE)
    prompts: dict[str, Text] = seen["prompts"]
    # The Kimi-key entry's id is KIMI_KEY beside native Kimi Code's "kimi" (KM1); no native
    # Kimi Code is installed here, so it reads by its 0.10.5 name.
    assert "Kimi Code (beta)  " in prompts[KIMI_KEY].plain, prompts[KIMI_KEY].plain
    assert "Amazon Ergo (beta)  " in prompts[ERGO].plain, prompts[ERGO].plain
    for kind in (KIMI_KEY, ERGO):
        line = prompts[kind]
        at = line.plain.index(MARK)
        dim = [span for span in line.spans if span.start <= at and span.end >= at + len(MARK)]
        assert any("dim" in str(span.style) for span in dim), (kind, line.spans)
    assert "(beta)" not in prompts[core.AGENT].plain and "(beta)" not in prompts["codex"].plain
    assert seen["button"] == "+ Add Claude Code account"


def test_a_kimi_and_an_ergo_row_say_beta_under_the_name_and_what_it_means_on_hover() -> None:
    """Each Kimi Code and Amazon Ergo row says ``beta`` on its name's second line, dim, after
    ``disabled`` where it is disabled; a Claude Code row says nothing there. The name's hover
    says what beta means."""

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        await pilot.resize_terminal(160, 40)
        view = await open_accounts(pilot)
        await settle_until(app, lambda: painted(view, 1, 4, 5, 6))
        await pilot.wait_for_scheduled_animations()
        names = {slot: row(view, slot).cell("name") for slot in (1, 4, 5, 6)}
        return {
            "table": table_text(view),
            "tips": {slot: str(cell.tooltip) for slot, cell in names.items()},
            "under": {
                slot: str(cell.visual.plain).split("\n")[1:]  # type: ignore[attr-defined]
                for slot, cell in names.items()
            },
        }

    seen = drive(go, overview=MACHINE)
    assert seen["under"] == {1: [], 4: ["beta"], 5: ["beta"], 6: ["disabled · beta"]}, seen
    lines = seen["table"].splitlines()
    assert "Amazon Bedrock key" not in seen["table"], seen["table"]  # its kind, not its key
    for name, under in (("Kimi Code key", "beta"), ("Amazon Ergo", "beta")):
        at = next(i for i, line in enumerate(lines) if name in line)
        column = lines[at].index(name)
        assert lines[at + 1][column:].startswith(under), (name, lines[at : at + 2])
    tips = seen["tips"]
    assert tips[4].endswith(f"\nKimi Code is in beta: {MEANS}"), tips[4]
    assert tips[5].endswith(f"\nAmazon Ergo is in beta: {MEANS}"), tips[5]
    assert "beta" not in tips[1], tips[1]


def test_spawns_account_list_names_a_beta_kind_as_the_add_menu_does(native_kimi_off: None) -> None:
    """Spawn's account list names a provider slot by its kind in the add menu's words, with
    its mark (``Amazon Ergo (beta)``: Ergo is the beta part, not the Bedrock key it signs in
    with); a Claude Code account's as it was."""
    assert account_choice(_status(2, "two@example.com")) == "2 · two@example.com"
    assert account_choice(_kimi(4)) == "4 · Kimi Code (beta)"
    assert account_choice(_ergo(5, alias="aws")) == "5 · aws · Amazon Ergo (beta)"
    assert account_choice(_unsigned(_ergo(7))) == "7 · not signed in"


def test_spawns_default_line_names_a_beta_kind_as_its_list_does(native_kimi_off: None) -> None:
    """The Account field's no-account option, ``(default: headroom · …)``, names a provider
    slot as Spawn's list does; its alias when it has one, as before."""

    def default(status: ClaudeAccountStatus) -> str:
        choice = accounts_service.AccountChoice(status.account, "headroom")
        return default_account_label(
            accounts_service.LaunchDefault(choice), "coder", None, [status]
        )

    assert default(_ergo(5)) == "(default: headroom · Amazon Ergo (beta))"
    assert default(_kimi(4)) == "(default: headroom · Kimi Code (beta))"
    assert default(_ergo(6, alias="aws")) == "(default: headroom · aws)"
    assert default(_status(2, "two@example.com")) == "(default: headroom · two@example.com)"
    # one signed in as no one by its number, never by a kind it cannot be told to run on yet
    assert default(_unsigned(_ergo(7))) == "(default: headroom · account 7)"
    assert default(_unsigned(_kimi(8))) == "(default: headroom · account 8)"


def test_the_target_picker_names_a_beta_kind_as_the_add_menu_does(native_kimi_off: None) -> None:
    """Spawn's *Pick…* (and a bind's account list) names a provider slot by its kind with its
    mark, once: Ergo's plan, ``Amazon Ergo · pay per token``, does not say the kind again."""
    assert account_text(_ergo(5)) == "5 · Amazon Ergo (beta) · pay per token"
    assert account_text(_ergo(5, alias="aws")) == "5 · aws · Amazon Ergo (beta) · pay per token"
    assert account_text(_kimi(4)) == "4 · Kimi Code (beta) · Kimi Ultra"
    # a Kimi slot with no tier read yet: its plan is the kind alone, said once
    assert account_text(_kimi(4, tier=claude_provider.LABEL)) == "4 · Kimi Code (beta)"
    assert account_text(_status(2, "two@example.com")).startswith("2 · two@example.com · ")
    # one signed in as no one says so, never its kind (RP3c tester, seq 12455, N1)
    for unsigned in (_unsigned(_ergo(7)), _unsigned(_kimi(8))):
        said = account_text(unsigned)
        assert said.startswith(f"{unsigned.account.slot} · not signed in"), said
        assert MARK not in said, said


def test_a_bind_row_names_a_beta_kind_as_the_add_menu_does(native_kimi_off: None) -> None:
    """A bind's row in *Pick…* (``bind_text``) names the account it launches on as the
    picker does: a provider slot by its kind with its mark, never ``Amazon Bedrock key``."""
    statuses = [
        _status(2, "two@example.com"),
        _kimi(4),
        _ergo(5),
        _ergo(6, alias="aws"),
        _unsigned(_ergo(7)),
        _unsigned(_kimi(8)),
    ]

    def row(account: str) -> str:
        return bind_text("coder", RoleLaunchProfile(account=account), statuses)

    assert row("5") == "coder · claude · Amazon Ergo (beta)"
    assert row("4") == "coder · claude · Kimi Code (beta)"
    assert row("aws") == "coder · claude · aws · Amazon Ergo (beta)"
    assert row("2") == "coder · claude · two@example.com"
    # one signed in as no one by its number, as a plain one is (RP3c tester, seq 12455, N1)
    assert row("7") == "coder · claude · account 7"
    assert row("8") == "coder · claude · account 8"


def test_app_settings_names_a_provider_slot_signed_in_as_no_one_as_not_signed_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """App settings' preset account select names a provider slot by its kind only while it is
    signed in (tests/test_kimi_slots.py, on a real slot); one signed in as no one reads ``not
    signed in``, as a plain one does, never ``Amazon Ergo (beta)`` (RP3c tester, seq 12455)."""
    from types import SimpleNamespace

    from aisquare.cli.ui.views import app_settings

    ergo = ClaudeAccount(slot=7, config_dir=Path("/h/.aisquare/claude-accounts/7"), managed=True)
    monkeypatch.setattr(core, "identity", lambda account, env=None: None)
    monkeypatch.setattr(
        claude_provider,
        "provider_of",
        lambda account: SimpleNamespace(spec=claude_provider.ERGO_ROW) if account is ergo else None,
    )
    shown = {value: label.plain for label, value in app_settings.account_options([ergo], None)}
    assert shown["7"] == "7 · not signed in", shown


def test_rlx_accounts_names_each_kind_as_the_add_menu_does_its_mark_dim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``rlx accounts``: a provider slot's row names its kind as the add menu does, ``Kimi Code
    (beta)``, never ``Kimi (beta)``, the mark dim after the name; the line that says a slot is
    out of automatic selection names the kind with its mark too (RP3c tester, seq 12455)."""
    from aisquare.cli import accounts as accounts_cli

    console = Console(
        record=True, width=240, force_terminal=True, color_system="standard", highlight=False
    )
    monkeypatch.setattr(accounts_cli, "stdout_console", lambda: console)
    accounts_cli._emit_overview(MACHINE, with_usage=False)
    plain = console.export_text(clear=False)
    styled = console.export_text(styles=True)
    rows = {
        slot: next(line for line in plain.splitlines() if line.startswith(f"{slot} "))
        for slot in (4, 5)
    }
    assert "Kimi Code (beta) · global · k3.1-pro" in rows[4], rows[4]
    assert "Amazon Ergo (beta) · us-west-2 · global.amazon.ergo-1.0" in rows[5], rows[5]
    assert "Kimi (beta)" not in plain, plain
    assert plain.count("Ergo (beta)") == plain.count("Amazon Ergo (beta)"), plain
    for kind in ("Kimi Code", "Amazon Ergo"):  # the name in the row's ink, the mark dim
        assert f"{kind}\x1b[2m (beta)\x1b[0m" in styled, styled
    said = " ".join(plain.split())
    # The slot's kind as pickers name it: Kimi Code key (beta) beside native Kimi Code (KM1).
    kind = claude_provider.KIMI_ROW.shown
    assert f"account 4 on {kind} is out of automatic selection until you opt it in:" in said, said
    assert "account 5 on Amazon Ergo (beta) is out of automatic selection until you opt it in:" in (
        said
    ), said
    assert "(Kimi) is out" not in said and "(Ergo) is out" not in said


def test_an_unaliased_ergo_row_on_the_accounts_page_is_named_amazon_ergo() -> None:
    """The Accounts page names an unaliased Ergo row by its kind, ``Amazon Ergo``, as the add
    menu does, ``beta`` under it; never ``Amazon Bedrock key``, the key it signs in with (RP3c
    tester, seq 12455). An alias stays first, its login's words after it; a Kimi row's login
    says its kind already; a Claude Code row is its email."""
    from aisquare.cli.ui.views.accounts import name_text

    assert name_text(_ergo(5)).plain == "Amazon Ergo\nbeta"
    assert name_text(_ergo(6, disabled=True)).plain == "Amazon Ergo\ndisabled · beta"
    assert name_text(_ergo(6, alias="aws")).plain == "aws Amazon Bedrock key\nbeta"
    assert name_text(_kimi(4)).plain == "Kimi Code key\nbeta"
    assert name_text(_status(1, "me@example.com")).plain == "me@example.com"
    assert name_text(_unsigned(_ergo(7))).plain == "account 7\nbeta"


def test_every_surface_names_an_unaliased_ergo_account_as_the_accounts_page_does() -> None:
    """``display_name`` and ``display_labels`` name an unaliased Ergo account ``Amazon Ergo``,
    as the Accounts page does: the agent header and the board read ``display_labels``, *Move
    to* reads ``display_name``, and they said ``Amazon Bedrock key`` while the page said
    ``Amazon Ergo`` (reviewer-fu2, round 1, NIT 5)."""
    statuses = [
        _ergo(5),
        _ergo(6, alias="aws"),
        _kimi(4),
        _status(1, "me@example.com"),
        _unsigned(_ergo(7)),
    ]
    assert accounts_service.display_labels(statuses) == {
        5: "Amazon Ergo",
        6: "aws",
        4: "Kimi Code key",
        1: "me@example.com",
        7: "account 7",
    }
    ergo = statuses[0]
    assert accounts_service.display_name(ergo.account, ergo.identity) == "Amazon Ergo"
    by_key = accounts_service.display_labels_by_account(statuses)
    assert by_key[accounts_service.account_key(ergo.account)] == "Amazon Ergo"


def test_beside_native_kimi_code_every_picker_names_a_kimi_key_slot_by_its_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With native Kimi Code on, ``Kimi Code`` is the agent's name, whose logins Spawn's list
    and the target picker list too: a Claude Code slot on a Kimi key reads ``Kimi Code key
    (beta)`` there (its login's word, as rc/kimi-cli named it, with RP3c's mark), as the add
    menu tells the two apart. Ergo's and a Claude Code account's as off (the tester's
    merge-in point, KM1)."""
    monkeypatch.setenv(experimental.KIMI_ENV, "1")
    assert account_choice(_kimi(4)) == "4 · Kimi Code key (beta)"
    assert account_choice(_ergo(5, alias="aws")) == "5 · aws · Amazon Ergo (beta)"
    choice = accounts_service.AccountChoice(_kimi(4).account, "headroom")
    default = default_account_label(
        accounts_service.LaunchDefault(choice), "coder", None, [_kimi(4)]
    )
    assert default == "(default: headroom · Kimi Code key (beta))"
    assert account_text(_kimi(4)) == "4 · Kimi Code key (beta) · Kimi Ultra"
    assert account_text(_kimi(4, tier=claude_provider.LABEL)) == "4 · Kimi Code key (beta)"
    row = bind_text("coder", RoleLaunchProfile(account="4"), [_kimi(4)])
    assert row == "coder · claude · Kimi Code key (beta)"
    assert claude_provider.ERGO_ROW.shown == "Amazon Ergo (beta)"


def test_accounts_add_help_opens_kimi_and_ergo_with_their_beta_mark(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``rlx accounts add --help``: ``--kimi`` and ``--ergo`` each open with the kind's name
    and its mark; ``--agent`` names no mark (tests/test_release_stage.py)."""
    import typer.rich_utils

    monkeypatch.setattr(
        typer.rich_utils,
        "_get_rich_console",
        lambda stderr=False: Console(
            width=240, color_system=None, force_terminal=False, highlight=False, stderr=stderr
        ),
    )
    result = CliRunner().invoke(app, ["accounts", "add", "--help"])
    assert result.exit_code == 0, result.output
    rows = {  # each flag's own row in the options box, not the intro that names it
        flag: next(line for line in result.output.splitlines() if f"│ {flag} " in line)
        for flag in ("--kimi", "--ergo", "--agent")
    }
    opens = r"{flag}\s+(?:<bool>\s+)?{kind} \(beta\): a Claude Code account"
    assert re.search(opens.format(flag="--kimi", kind="Kimi Code"), rows["--kimi"]), rows
    assert re.search(opens.format(flag="--ergo", kind="Amazon Ergo"), rows["--ergo"]), rows
    assert MARK not in rows["--agent"], rows["--agent"]
    # its text names the flags as a person types them, never in literal double backquotes
    # (RP3c tester, seq 12455: ``--kimi`` makes a Claude Code slot...)
    assert "``" not in result.output, result.output
    said = " ".join(result.output.split())
    assert "Either way the slot's hooks are connected after. --kimi makes a Claude Code" in said
