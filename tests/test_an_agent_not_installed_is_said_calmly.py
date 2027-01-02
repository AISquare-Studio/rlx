"""An agent that is not installed is said calmly (AC5 of #6762).

"Codex is not installed", and its Claude Code twin, were bold red on the Accounts page and in
``accounts list``: an alarm for what is a fact to read, on a machine that may never use Codex.
They are now in the page's own ink (the theme's text colour) and the terminal's, with no mark.
The words stay, and the page still names no command to type (R13: its install page instead).

Hidden until used was the other choice, and the page's Codex line was (``accounts list``'s
still is: it shows only once Codex is installed or has an account). Since #106 the page says it
in *+ Add account*'s ▾ instead, where every agent is listed, installed or not, dim beside the
installed ones and never in an alarm's colours.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from rich.style import Style
from rich.text import Text
from textual.geometry import Region
from textual.pilot import Pilot
from textual.widget import Widget
from textual.widgets import OptionList
from typer.testing import CliRunner

from aisquare.cli.app import app as cli_app
from aisquare.core import claude_accounts as core
from aisquare.core.agent_adapters import stage_mark_of
from aisquare.models import AccountsOverview, ClaudeInstall
from tests.test_ui_accounts import _overview, _status, drive, fleet_app, open_accounts
from tests.test_ui_accounts import no_real_tmux as _no_real_tmux
from tests.test_ui_codex_accounts import CODEX, _codex_status
from tests.test_ui_shell import settle

#: Re-exported so pytest collects it here (the guard is autouse there, and here).
no_real_tmux = _no_real_tmux

_REAL_WHICH: Callable[..., str | None] = shutil.which


def _red(style: Style) -> bool:
    """Whether ``style`` draws its text red: the terminal's red, or a colour whose red stands
    well above its green and blue (Textual's error red, ``#ba3c5b`` and the like)."""
    colour = style.color
    if colour is None:
        return False
    if colour.name in ("red", "bright_red"):
        return True
    red, green, blue = colour.get_truecolor()
    return red >= 150 and red - max(green, blue) >= 60


def _painted(widget: Widget) -> list[tuple[str, Style]]:
    """The widget's words as the screen draws them, each run with its style: the theme's
    colours and the widget's CSS applied."""
    strips = widget.render_lines(Region(0, 0, widget.size.width, widget.size.height))
    return [
        (segment.text, segment.style)
        for strip in strips
        for segment in strip
        if segment.text.strip() and segment.style is not None
    ]


def _not_installed() -> AccountsOverview:
    """Neither agent installed, and a Codex account (signed out)."""
    overview = _overview(_status(1, None, signed_in=False), installed=False)
    return overview.model_copy(
        update={
            "accounts": [*overview.accounts, _codex_status(2, None)],
            "installs": {
                core.AGENT: ClaudeInstall(installed=False),
                CODEX: ClaudeInstall(installed=False),
            },
        }
    )


@pytest.mark.parametrize("theme", ["textual-dark", "textual-light"])
def test_the_page_says_an_agent_is_not_installed_in_its_own_ink(theme: str) -> None:
    """On rc c21edfec both section titles were bold red, on either theme; since #106 the add
    menu says it, each entry's words neither bold nor red."""

    async def go(pilot: Pilot[None]) -> list[tuple[str, Style]]:
        app = fleet_app(pilot)
        await open_accounts(pilot)
        app.theme = theme
        await settle(app)
        await pilot.click("#accounts-add-kinds")
        await settle(app)
        options = app.screen.query_one("#accounts-add-options", OptionList)
        options.highlighted = None  # the cursor's own bold row is no alarm: none is drawn
        await settle(app)
        return _painted(options)

    runs = drive(go, overview=_not_installed())

    said = "".join(text for text, _ in runs)
    assert all(name in said for name in ("Claude Code", "Codex", "Kimi Code")), runs
    assert said.count("not installed") == 3, runs
    # Where to install each from, never a command to type (R13, ruled Q1).
    assert "install it from https://code.claude.com/docs/en/setup" in said
    assert "install it from https://developers.openai.com/codex/cli" in said
    assert "install it from https://www.kimi.com/code" in said
    assert core.INSTALL_COMMAND not in said
    assert core.kind(CODEX).install_command not in said
    assert not [text for text, style in runs if style.bold], runs
    assert not [text for text, style in runs if _red(style)], runs


def test_accounts_list_says_an_agent_is_not_installed_with_no_colour_and_no_mark(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In a terminal that takes colour, ``accounts list`` draws the two lines with none: the
    terminal's own ink, dark or light. On rc c21edfec each was "✗ … is not installed" in bold
    red. The command to install each stays: a terminal is where it is typed."""
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name, *a, **k: None if name in ("claude", "codex") else _REAL_WHICH(name, *a, **k),
    )
    core.create_account(CODEX)  # an account of Codex's: its line shows

    result = CliRunner().invoke(
        cli_app,
        ["accounts", "list"],
        env={"FORCE_COLOR": "1", "TERM": "xterm-256color", "COLUMNS": "200"},
    )

    assert result.exit_code == 0, result.output
    lines = {
        Text.from_ansi(each).plain: Text.from_ansi(each)
        for each in result.stdout.splitlines()
        if "is not installed" in each
    }
    assert sorted(lines) == sorted(
        [
            f"Claude Code is not installed — install it: {core.INSTALL_COMMAND}  "
            f"(or: {core.INSTALL_ALTERNATIVE})",
            f"{core.agent_label(CODEX)}{stage_mark_of(CODEX)} is not installed — install it: "
            f"{core.kind(CODEX).install_command}",
        ]
    ), list(lines)
    for plain, text in lines.items():
        assert not text.spans and not text.style, (plain, text.spans)
    # The control: colour was on, so a style would have shown (the table's bold header).
    header = [Text.from_ansi(each) for each in result.stdout.splitlines() if "signed in as" in each]
    assert header and any(Style.parse(str(span.style)).bold for span in header[0].spans), header


def _yellow(style: Style) -> bool:
    """Whether ``style`` draws its text yellow or amber, as a warning's tone did (the
    terminal's yellow, or a colour whose red and green stand well above its blue)."""
    colour = style.color
    if colour is None:
        return False
    if colour.name in ("yellow", "bright_yellow"):
        return True
    red, green, blue = colour.get_truecolor()
    return min(red, green) >= 120 and min(red, green) - blue >= 60


@pytest.mark.parametrize("theme", ["textual-dark", "textual-light"])
def test_adding_an_account_whose_agent_is_not_installed_says_so_calmly(theme: str) -> None:
    """K1R of #824, MINOR 4: *+ Add account* with Claude Code not installed makes nothing and
    says how to install it in the page's own dim ink: at #824's head it was the yellow of a
    warning (RELAX, AC5 of #6762), never bold or red either."""

    async def go(pilot: Pilot[None]) -> list[tuple[str, Style]]:
        app = fleet_app(pilot)
        view = await open_accounts(pilot)
        app.theme = theme
        await settle(app)
        await pilot.click("#claude-add")
        await settle(app)
        return _painted(view.query_one("#accounts-notice"))

    runs = drive(go, overview=_not_installed())

    said = "".join(text for text, _ in runs)
    assert said.startswith("Claude Code is not installed — "), runs
    assert not [text for text, style in runs if _yellow(style)], runs
    assert not [text for text, style in runs if style.bold or _red(style)], runs
