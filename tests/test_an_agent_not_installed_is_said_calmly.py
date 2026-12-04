"""An agent that is not installed is said calmly (AC5 of #6762).

"Codex is not installed", and its Claude Code twin, were bold red on the Accounts page and in
``accounts list``: an alarm for what is a fact to read, on a machine that may never use Codex.
They are now in the page's own ink (the theme's text colour) and the terminal's, with no mark.
The words stay, and the page still names no command to type (R13: its install page instead).

Hidden until used was the other choice; the Codex line already is (``agent_section_shown``, and
``accounts list``'s own rule): it shows only once Codex is installed or has an account. Claude
Code's line is the one rlx cannot work without, so it stays, said plainly.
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
from textual.widgets import Static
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


def _painted(widget: Static) -> list[tuple[str, Style]]:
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
    """Neither agent installed, and a Codex account (signed out) so the Codex section shows."""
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
    """On rc c21edfec both titles were bold red, on either theme."""

    async def go(pilot: Pilot[None]) -> dict[str, list[tuple[str, Style]]]:
        app = fleet_app(pilot)
        view = await open_accounts(pilot)
        app.theme = theme
        await settle(app)
        return {
            agent: _painted(view.query_one(f"#{agent}-title", Static))
            for agent in ("claude", CODEX)
        }

    painted = drive(go, overview=_not_installed())

    claude = "".join(text for text, _ in painted["claude"])
    codex = "".join(text for text, _ in painted[CODEX])
    assert "Claude Code is not installed" in claude and "is not installed" in codex, painted
    # Where to install each from, never a command to type (R13, ruled Q1).
    assert core.INSTALL_COMMAND not in claude
    assert core.kind(CODEX).install_command not in codex
    for agent, runs in painted.items():
        assert runs, agent
        assert not [text for text, style in runs if style.bold], (agent, runs)
        assert not [text for text, style in runs if _red(style)], (agent, runs)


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
