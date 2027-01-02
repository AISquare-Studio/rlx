"""opencode in the app's Settings and Spawn dialog: its switch, the question about a project's own
code with the answers taken back, and the line that it has no sandbox.

The dialog runs the real ``fleet.spawn`` over the fleet suite's in-memory tmux; Settings is the
shell's own page.
"""

from __future__ import annotations

import sys
from collections.abc import Awaitable, Callable, Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from rich.cells import cell_len
from textual.pilot import Pilot
from textual.widgets import Button, Checkbox, Collapsible, Label, Select, Static, Switch

from aisquare.cli.ui.project_code import (
    NOTHING_YET,
    ProjectAnswersScreen,
    ProjectCodeScreen,
    named,
    shown,
)
from aisquare.cli.ui.sidebar import SettingsRow
from aisquare.cli.ui.spawn import SpawnDialog
from aisquare.cli.ui.views.settings_captain import AgentToggle
from aisquare.core import experimental
from aisquare.core import tmux as tmux_core
from aisquare.core.agent_adapters import opencode_trust
from aisquare.core.agent_adapters.types import ProjectPart
from aisquare.core.config import load_config
from aisquare.core.tmux import Completed
from aisquare.models import ClaudeAccount, ProjectInfo
from aisquare.services import fleet, project_trust
from tests import test_ui_shell as shell
from tests.project_asks import WORK
from tests.test_fleet_service import (  # noqa: F401 — fixtures, by name
    FakeTmux,
    claude_on_path,
    clock,
    project,
    repo,
    tmux,
)
from tests.test_project_trust import AGENT, brings_code, person, slots  # noqa: F401 — fixtures
from tests.test_ui_spawn import Host, drive, note, settle
from tests.test_ui_spawn import shown as words
from tests.ui_workers import released, settle_page

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="its agents run in WSL2 there")
Page = Callable[[Pilot[None], AgentToggle], Awaitable[Any]]


@pytest.fixture(autouse=True)
def no_real_tmux(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Nothing here reaches a real tmux server."""
    ran: list[tuple[str, ...]] = []

    def record(argv: Sequence[str], stdin: bytes | None) -> Completed:
        ran.append(tuple(argv))
        return Completed(1, "", "no server running (a test addresses no real fleet)\n")

    monkeypatch.setattr(tmux_core, "_tmux", record)
    yield
    assert [argv for argv in ran if "-V" not in argv] == [], ran[:2]


# --- the Spawn dialog -----------------------------------------------------------------------------


def _on(accounts: list[ClaudeAccount]) -> dict[str, str]:
    """The dialog opened on opencode's first account."""
    return {"agent": AGENT, "account": str(accounts[0].slot)}


async def _press(pilot: Pilot[Any], selector: str) -> None:
    await released(pilot, pilot.app.screen.query_one(selector, Button))
    await pilot.click(selector)
    await settle(pilot)


async def _pressed_spawn(pilot: Pilot[None], dialog: SpawnDialog) -> ProjectCodeScreen:
    """*Spawn* in the project's own checkout: the question it opens."""
    dialog.query_one("#spawn-worktree", Switch).value = False
    await settle(pilot)
    await _press(pilot, "#spawn-submit")
    screen = pilot.app.screen
    assert isinstance(screen, ProjectCodeScreen), note(dialog, "#spawn-status")
    return screen


@pytest.mark.parametrize(
    ("way", "kept"), [("enter", False), ("#project-code-trust", True)], ids=["enter", "trust"]
)
def test_spawn_asks_once_and_starts_with_the_answer_kept(
    person: None,  # noqa: F811
    slots: list[ClaudeAccount],  # noqa: F811
    tmux: FakeTmux,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    way: str,
    kept: bool,
) -> None:
    """Enter starts without the project's code: the button that runs it is never the focused one."""
    brings_code(project.root)

    async def scenario(pilot: Pilot[None], host: Host, dialog: SpawnDialog) -> str:
        screen = await _pressed_spawn(pilot, dialog)
        assert not tmux.spawned
        said = " ".join(words(each) for each in screen.query(Static))
        if way == "enter":
            await pilot.press("enter")
            await settle(pilot)
        else:
            await _press(pilot, way)
        (receipt,) = host.results
        assert receipt is not None
        assert bool([n for n in receipt.notes if n.startswith("this project brings")]) is not kept
        return said

    said = drive(project, scenario, presets=_on(slots))
    assert "This project brings code of its own" in said
    assert "opencode runs it in every agent you start here:" in said
    assert ".opencode/plugins/deploy.js   a plugin" in said
    assert "an MCP server: npx db-mcp" in said
    assert set(project_trust.answers(AGENT).values()) == {kept}
    assert len(fleet.list_agents(project)) == 1


def test_cancel_starts_nothing_keeps_nothing_and_leaves_the_form(
    person: None,  # noqa: F811
    slots: list[ClaudeAccount],  # noqa: F811
    tmux: FakeTmux,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    brings_code(project.root)

    async def scenario(pilot: Pilot[None], host: Host, dialog: SpawnDialog) -> None:
        for leave in ("escape", "#project-code-cancel"):
            await _pressed_spawn(pilot, dialog)
            if leave == "escape":
                await pilot.press("escape")
                await settle(pilot)
            else:
                await _press(pilot, leave)
            assert pilot.app.screen is dialog and not host.results
            assert note(dialog, "#spawn-status") is None
            assert not dialog.query_one("#spawn-submit", Button).disabled

    drive(project, scenario, presets=_on(slots))
    assert not tmux.spawned and project_trust.answers(AGENT) == {}


def test_an_app_an_agent_opened_keeps_no_answer(
    slots: list[ClaudeAccount],  # noqa: F811
    tmux: FakeTmux,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brings_code(project.root)
    monkeypatch.setattr(project_trust, "_above", lambda: iter([{"AISQUARE_FLEET_AGENT": "f"}]))

    async def scenario(pilot: Pilot[None], host: Host, dialog: SpawnDialog) -> str | None:
        await _pressed_spawn(pilot, dialog)
        await _press(pilot, "#project-code-trust")
        assert not host.results
        return note(dialog, "#spawn-status")

    said = drive(project, scenario, presets=_on(slots))
    assert said is not None and "your answer was not kept" in said and "a person's" in said
    assert not tmux.spawned and project_trust.answers(AGENT) == {}


def test_the_question_fits_a_small_terminal_whatever_the_project_calls_its_code(
    project: ProjectInfo,  # noqa: F811
    slots: list[ClaudeAccount],  # noqa: F811
) -> None:
    """Its names are the project's: a long one, a new line and a control character in one move
    no button off the screen and add no line of their own."""
    names = [f"{at}\nTrusted already.\x1b[2J" + "x" * 300 for at in range(20)]
    parts = tuple(ProjectPart(name, "a plugin", runs=True) for name in names)

    async def scenario(pilot: Pilot[None], host: Host, dialog: SpawnDialog) -> str:
        screen = ProjectCodeScreen(project_trust.Question(AGENT, WORK, parts))
        await host.push_screen(screen)
        await settle(pilot)
        for button in screen.query(Button):
            assert screen.region.contains_region(button.region), button.id
        return words(screen.query_one("#project-code-parts", Static))

    listed = drive(project, scenario, size=(80, 24))
    assert len(listed.splitlines()) == len(names)
    assert "\x1b" not in listed and "0·Trusted al" in listed


def test_a_command_is_there_to_be_read_whole(
    project: ProjectInfo,  # noqa: F811
    slots: list[ClaudeAccount],  # noqa: F811
) -> None:
    """Under its name and over as many lines as it takes: its end says as much as its start."""
    command = "runs after an edit: " + " ".join(f"--option-{at}" for at in range(12)) + " && end"
    parts = (
        ProjectPart("formatter neat", command, runs=True),
        ProjectPart("a.js", "a plugin", True),
    )

    async def scenario(pilot: Pilot[None], host: Host, dialog: SpawnDialog) -> tuple[str, str]:
        screen = ProjectCodeScreen(project_trust.Question(AGENT, WORK, parts))
        await host.push_screen(screen)
        await settle(pilot)
        listing = screen.query_one("#project-code-parts", Static)
        assert listing.region.height == len(words(listing).splitlines()), "no line wraps again"
        return words(listing), words(screen.query(Static).first())

    listed, said = drive(project, scenario, size=(80, 24))
    name, *rows, plugin = listed.splitlines()
    assert name.strip() == "formatter neat" and plugin.split() == ["a.js", "a", "plugin"]
    assert "".join(rows).replace(" ", "") == command.replace(" ", "")
    assert "opencode runs it in every agent you start here" in said


def test_settings_alone_are_not_called_code(
    project: ProjectInfo,  # noqa: F811
    slots: list[ClaudeAccount],  # noqa: F811
) -> None:
    parts = (ProjectPart("opencode.json", "settings", runs=False),)

    async def scenario(pilot: Pilot[None], host: Host, dialog: SpawnDialog) -> str:
        await host.push_screen(ProjectCodeScreen(project_trust.Question(AGENT, WORK, parts)))
        await settle(pilot)
        buttons = [str(each.label) for each in host.screen.query(Button)]
        assert buttons == ["Start without them", "Trust this project", "Cancel"]
        return words(host.screen.query(Static).first())

    said = drive(project, scenario)
    assert "brings settings of its own" in said and "opencode follows them" in said


def test_the_dialog_says_that_opencode_has_no_sandbox(
    project: ProjectInfo,  # noqa: F811
    slots: list[ClaudeAccount],  # noqa: F811
) -> None:
    """Beside its account, where nobody has to open *Advanced* to read it; and of no other
    agent."""

    async def scenario(pilot: Pilot[None], host: Host, dialog: SpawnDialog) -> list[Any]:
        line = dialog.query_one("#spawn-agent-warns", Static)
        seen: list[Any] = [line.display]
        for agent in (AGENT, "codex"):  # as an account of its picked moves the field
            dialog.query_one("#spawn-agent", Select).value = agent
            await settle(pilot)
            seen.append((line.display, line.region.height, words(line)))
        assert dialog.query_one("#spawn-advanced", Collapsible).collapsed
        return seen

    unpicked, opencode, codex = drive(project, scenario)
    assert unpicked is False
    assert opencode == (True, 1, "opencode has no sandbox: its commands run with your rights.")
    assert codex == (False, 0, "")


def test_a_projects_name_is_one_plain_line() -> None:
    assert shown("deploy.js", 40) == "deploy.js"
    assert shown("a\tb\r\n\u202ec", 40) == "a·b···c"
    assert shown("x" * 50, 10) == "x" * 9 + "…"
    assert shown("漢" * 30, 10) == "漢漢漢漢…"


def test_a_long_name_or_path_keeps_its_end() -> None:
    assert named(".opencode/plugins/deploy.js", 40) == ".opencode/plugins/deploy.js"
    assert named("~/work/clients/acme/web-shop", 20) == "~/work…acme/web-shop"
    assert named("漢" * 30, 10) == "漢…漢漢漢"
    assert "\n" not in named("a\n" * 40, 12)


# --- Settings ▸ Experimental ----------------------------------------------------------------------


def _settings(scenario: Page, size: tuple[int, int] = (120, 40)) -> Any:
    async def body(pilot: Pilot[None]) -> Any:
        app = shell.fleet_app(pilot)
        await pilot.click(app.query_one(SettingsRow))
        await settle_page(app)
        await pilot.click("#hub-experimental")
        await settle_page(app)
        return await scenario(pilot, app.query_one(AgentToggle))

    return shell.drive(body, size=size)


def _box(toggle: AgentToggle) -> Checkbox:
    return toggle.query_one("#opencode-toggle", Checkbox)


def _projects_shown(toggle: AgentToggle) -> bool:
    return toggle.query_one("#opencode-projects-row").display


def test_the_box_turns_opencode_on_and_off_and_ctrl_z_takes_it_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(experimental.OPENCODE.env, raising=False)

    async def scenario(pilot: Pilot[None], toggle: AgentToggle) -> list[tuple[bool, bool, bool]]:
        seen = []

        def look() -> None:
            on = load_config().experimental.opencode
            assert experimental.agent_enabled(experimental.OPENCODE) is on
            seen.append((_box(toggle).value, on, _projects_shown(toggle)))

        look()
        _box(toggle).focus()
        _box(toggle).toggle()
        await settle_page(pilot.app)
        look()
        await pilot.press("ctrl+z")
        await settle_page(pilot.app)
        look()
        return seen

    assert _settings(scenario) == [(False,) * 3, (True,) * 3, (False,) * 3]


@pytest.mark.parametrize("value", ["1", "0"])
def test_a_variable_that_decides_greys_the_box_and_says_so(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv(experimental.OPENCODE.env, value)

    async def scenario(pilot: Pilot[None], toggle: AgentToggle) -> tuple[bool, bool, str]:
        said = words(toggle.query_one("#opencode-toggle-about", Static))
        return _box(toggle).value, _box(toggle).disabled, said

    on, disabled, said = _settings(scenario)
    assert on is (value == "1") and disabled
    assert experimental.OPENCODE.env in said and f"opencode {'on' if on else 'off'}" in said


def test_a_refusal_in_the_app_names_the_box(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("aisquare.core.program._in_app", True)
    said = experimental.agent_off(experimental.OPENCODE)
    assert said.endswith("turn it on in Settings ▸ App settings ▸ Experimental")
    boxless = experimental.AgentSwitch("AISQUARE_EXPERIMENTAL_MADE_UP", "the made-up agent")
    assert experimental.agent_off(boxless).endswith("[experimental] made_up = true in config.toml")


def test_the_agents_rows_are_whole_at_80x24(slots: list[ClaudeAccount]) -> None:  # noqa: F811
    async def scenario(pilot: Pilot[None], toggle: AgentToggle) -> None:
        toggle.scroll_visible(animate=False, immediate=True)
        await settle_page(pilot.app)
        port = pilot.app.query_one("#agent-settings").region
        for row in ("#opencode-toggle-row", "#opencode-projects-row"):
            assert port.contains_region(toggle.query_one(row).region), row

    _settings(scenario, size=(80, 24))


def test_an_answer_is_taken_back_in_settings(
    slots: list[ClaudeAccount],  # noqa: F811
    tmp_path: Path,
) -> None:
    trust = opencode_trust.PROJECTS
    trust.grant(slots[0], "/work/shop")
    trust.refuse(slots[1], "/work/blog")

    async def scenario(pilot: Pilot[None], toggle: AgentToggle) -> list[str]:
        app = pilot.app
        toggle.query_one("#opencode-projects", Button).press()
        await settle_page(app)
        screen = app.screen
        assert isinstance(screen, ProjectAnswersScreen)

        def rows() -> str:
            return " ".join(
                words(each) for each in screen.query("#project-answers Static").results(Static)
            )

        seen = [rows()]
        for _ in range(2):
            await pilot.click("#project-answer-0")
            await settle_page(app)
            seen.append(rows())
        await pilot.press("escape")
        await settle_page(app)
        assert app.screen is not screen
        return seen

    both, one, none = _settings(scenario)
    assert both == "/work/blog starts without /work/shop trusted"
    assert one == "/work/shop trusted"
    assert none == NOTHING_YET
    assert project_trust.answers(AGENT) == {}


def test_a_deep_projects_row_says_which_it_is(
    slots: list[ClaudeAccount],  # noqa: F811
) -> None:
    """At 80x24 too, with its answer beside it; the whole path is its tooltip."""
    deep = f"/work/{'clients/' * 8}web-shop"
    opencode_trust.PROJECTS.refuse(slots[0], deep)

    async def scenario(pilot: Pilot[None], toggle: AgentToggle) -> tuple[str, str]:
        toggle.query_one("#opencode-projects", Button).press()
        await settle_page(pilot.app)
        row = pilot.app.screen.query_one(".project-answer")
        folder = row.query(Label).first()
        assert cell_len(words(folder)) < folder.size.width, "a space before its answer"
        return words(folder), str(row.tooltip)

    folder, whole = _settings(scenario, size=(80, 24))
    assert folder.startswith("/work/") and folder.endswith("/web-shop")
    assert whole == deep


def test_a_record_that_cannot_be_written_is_said_in_the_list(
    slots: list[ClaudeAccount],  # noqa: F811
) -> None:
    opencode_trust.PROJECTS.grant(slots[1], "/work/shop")
    (slots[0].config_dir / opencode_trust.FILE).write_text("[1]", encoding="utf-8")

    async def scenario(pilot: Pilot[None], toggle: AgentToggle) -> str:
        toggle.query_one("#opencode-projects", Button).press()
        await settle_page(pilot.app)
        await pilot.click("#project-answer-0")
        await settle_page(pilot.app)
        return words(pilot.app.screen.query_one("#project-answers-status", Static))

    assert "it was not taken back everywhere" in _settings(scenario)
    assert project_trust.answers(AGENT) == {}
