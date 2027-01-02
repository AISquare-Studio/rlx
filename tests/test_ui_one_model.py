"""One model for every agent on the Accounts page (UM1): the rows, what a click saves, its Undo,
and what the Spawn dialog and the settings page say while it is on. What it does to the fleet:
tests/test_one_model.py."""

from __future__ import annotations

import asyncio
import tomllib
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widgets import Button, Checkbox, Input, Select, Static
from typer.testing import CliRunner

from aisquare.cli.app import app as cli
from aisquare.cli.ui import one_model_block
from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.one_model_block import (
    ANOTHER,
    AgainButton,
    ModelField,
    OneModelBlock,
    OneModelRow,
)
from aisquare.cli.ui.spawn import SpawnDialog
from aisquare.cli.ui.views.accounts import AccountsView
from aisquare.cli.ui.views.app_settings import UiSettingsChanged
from aisquare.core import experimental
from aisquare.core.config import load_config
from aisquare.core.orchestrator import FLEET_AGENT_ENV_VAR
from aisquare.core.paths import config_path
from aisquare.models import AccountsOverview, ClaudeAccountStatus, FleetAgent, ProjectInfo
from aisquare.services import model_memory, one_model
from aisquare.services import settings as settings_service
from tests import test_the_spawn_dialog_opens_on_the_owners_last_model as dialog_suite
from tests import test_ui_spawn as spawn_suite
from tests.test_ui_accounts import (  # noqa: F401 - fixtures, by name
    _arranged,
    _overview,
    _status,
    no_network,
    no_real_tmux,
    open_accounts,
    settle,
)
from tests.test_ui_app_settings import AppHost
from tests.test_ui_spawn import UNTOUCHED, Host, SpawnRecorder, drive, select, submit
from tests.test_ui_spawn import settle as dialog_settle

spawns = spawn_suite.spawns
teammates = spawn_suite.teammates
git_project = spawn_suite.git_project

CLAUDE = "claude-code"


def _other(agent: str, slot: int) -> ClaudeAccountStatus:
    status = _status(slot, f"{agent}@example.com", subscription=None)
    account = status.account.model_copy(update={"agent": agent})
    return status.model_copy(update={"account": account})


ONE = _overview(_status(1, "you@example.com"))
THREE = _overview(_status(1, "you@example.com"), _other("codex", 6), _other("kimi", 7))


def _on_the_page(
    frame: AccountsOverview,
    body: Callable[[Pilot[None], AccountsView, OneModelBlock], Awaitable[None]],
    *,
    size: tuple[int, int] = (150, 45),
) -> None:
    async def go() -> None:
        app = FleetApp(refresh_seconds=3600, doctor=lambda: [], accounts=lambda: frame)
        async with app.run_test(size=size) as pilot:
            await settle(app)
            view = await open_accounts(pilot)
            await settle(app)
            await body(pilot, view, view.query_one(OneModelBlock))

    asyncio.run(go())


def _said(widget: Static) -> str:
    return str(getattr(widget.visual, "plain", ""))


def _row(block: OneModelBlock, agent: str = CLAUDE) -> OneModelRow:
    return block.query_one(f"#one-model-{agent}", OneModelRow)


def _held(agent: str = CLAUDE) -> tuple[bool, str | None, str | None] | None:
    found = load_config().agents.one_model.get(agent)
    return (found.on, found.model, found.effort) if found is not None else None


def test_with_one_provider_it_is_one_row_unticked_at_the_latest_opus(
    no_network: dict[str, Any],  # noqa: F811
) -> None:
    async def body(pilot: Pilot[None], view: AccountsView, block: OneModelBlock) -> None:
        (row,) = block.query(OneModelRow)
        box = row.query_one(Checkbox)
        assert (str(box.label), box.value) == ("One model for every agent", False)
        model, effort = row.query(Select)
        assert (model.value, effort.value) == ("opus", "high")
        assert _said(row.query_one(".one-model-said", Static)) == one_model.OFF_LINE
        assert not block.query("#one-model-title")
        assert _held() is None, "looking saves nothing"

    _on_the_page(ONE, body)


def test_with_several_providers_each_has_a_row_and_a_tick(
    no_network: dict[str, Any],  # noqa: F811
) -> None:
    async def body(pilot: Pilot[None], view: AccountsView, block: OneModelBlock) -> None:
        rows = list(block.query(OneModelRow))
        assert [str(row.query_one(Checkbox).label) for row in rows] == [
            "Claude Code",
            "Codex",
            "Kimi Code",
        ]
        title = block.query_one("#one-model-title", Static)
        assert _said(title) == "One model for every agent  unticked: each role uses its own model"
        shown = [row.query_one(".one-model-said").display for row in rows]
        assert shown == [False] * 3, "an unticked one says it in the title"
        assert [row.query_one(".one-model-effort").display for row in rows] == [True, True, False]
        for row in rows:
            row.query_one(Checkbox).value = True
            await settle(view.app)  # type: ignore[arg-type]
        assert _said(title) == "One model for every agent"
        assert _held("codex") == (True, "recommended", "medium")
        assert _held("kimi") == (True, "kimi-code/k3.1-pro", None)

    _on_the_page(THREE, body)


def test_an_account_of_another_agent_brings_its_row_while_the_page_is_open(
    no_network: dict[str, Any],  # noqa: F811
) -> None:
    async def body(pilot: Pilot[None], view: AccountsView, block: OneModelBlock) -> None:
        app = view.app
        assert isinstance(app, FleetApp)
        for kinds in (("claude-code", "codex", "kimi"), ("codex",), (), ("claude-code", "codex")):
            block.read_rows_again(kinds)
            await settle(app)
            assert [row.row.agent for row in block.query(OneModelRow)] == list(kinds)
            assert block.display and len(block.query("#one-model-title")) == (len(kinds) > 1)

    _on_the_page(ONE, body)


def test_an_agent_whose_accounts_have_models_of_their_own_is_said_to_keep_them(
    no_network: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(experimental.OPENCODE.env, "1")

    async def body(pilot: Pilot[None], view: AccountsView, block: OneModelBlock) -> None:
        app = view.app
        assert isinstance(app, FleetApp)
        apart = block.query_one("#one-model-apart", Static)
        assert [row.row.agent for row in block.query(OneModelRow)] == [CLAUDE]
        assert not apart.display, "each agent runs its own while nothing is ticked"
        _row(block).query_one(Checkbox).value = True
        await settle(app)
        assert (apart.display, _said(apart)) == (True, "opencode agents keep their own models.")
        block.read_rows_again((CLAUDE,))
        await settle(app)
        assert not apart.display, "with no account of such an agent signed in"

    _on_the_page(_overview(_status(1, "you@example.com"), _other("opencode", 8)), body)


def test_a_click_saves_at_once_and_undo_takes_the_whole_of_it_back(
    no_network: dict[str, Any],  # noqa: F811
) -> None:
    before = config_path().read_text() if config_path().exists() else ""

    async def body(pilot: Pilot[None], view: AccountsView, block: OneModelBlock) -> None:
        app = view.app
        assert isinstance(app, FleetApp)
        await pilot.click(_row(block).query_one(Checkbox))
        await settle(app)
        assert _held() == (True, "opus", "high")
        assert [change.what for change in view.changes] == [
            "one model for every agent: Opus (latest) at high effort"
        ]
        said = _said(_row(block).query_one(".one-model-said", Static))
        assert said == "No agent is running. The next ones start on it."
        view.action_undo_change()
        await settle(app)
        assert _held() is None, "never set, as before the click"
        assert not _row(block).query_one(Checkbox).value

    _on_the_page(ONE, body)
    after = config_path().read_text() if config_path().exists() else ""
    assert "one_model" not in after and "one_model" not in before


def test_a_model_and_an_effort_are_saved_as_they_are_picked(
    no_network: dict[str, Any],  # noqa: F811
) -> None:
    async def body(pilot: Pilot[None], view: AccountsView, block: OneModelBlock) -> None:
        app = view.app
        assert isinstance(app, FleetApp)
        row = _row(block)
        row.query_one(Checkbox).value = True
        await settle(app)
        model, effort = row.query(Select)
        model.value = "claude-sonnet-5-6"
        await settle(app)
        effort.value = one_model_block.DEFAULT_EFFORT
        await settle(app)
        assert _held() == (True, "claude-sonnet-5-6", None)
        view.action_undo_change()
        await settle(app)
        assert _held() == (True, "claude-sonnet-5-6", "high") and effort.value == "high"
        view.action_undo_change()
        await settle(app)
        assert _held() == (True, "opus", "high") and model.value == "opus"

    _on_the_page(ONE, body)


def test_another_model_is_typed_where_the_list_was(
    no_network: dict[str, Any],  # noqa: F811
) -> None:
    async def body(pilot: Pilot[None], view: AccountsView, block: OneModelBlock) -> None:
        app = view.app
        assert isinstance(app, FleetApp)
        row = _row(block)
        row.query_one(Checkbox).value = True
        await settle(app)
        model = row.query(Select).first()

        async def asked(typed: str, key: str) -> None:
            model.value = ANOTHER
            await settle(app)
            field = row.query_one(ModelField)
            assert field.has_focus and not model.display
            await pilot.press(*typed)
            await pilot.press(key)
            await settle(app)

        await asked("claude-opus-4-9", "enter")
        assert _held() == (True, "claude-opus-4-9", "high")
        assert not row.query(ModelField) and model.display and model.has_focus
        assert model.value == "claude-opus-4-9", "and it is in the list now"
        await asked("fable", "escape")
        assert _held() == (True, "claude-opus-4-9", "high") and model.display
        await asked("", "enter")
        assert _held() == (True, "claude-opus-4-9", "high") and model.display
        await asked("--dangerous", "enter")
        assert _held() == (True, "claude-opus-4-9", "high"), "no name of a model"
        assert row.query_one(ModelField).value == "--dangerous", "left to correct"

    _on_the_page(ONE, body)


def test_a_file_that_cannot_be_written_leaves_the_row_as_it_was(
    no_network: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuses(*args: Any, **kwargs: Any) -> Any:
        raise OSError("read-only file system")

    async def body(pilot: Pilot[None], view: AccountsView, block: OneModelBlock) -> None:
        app = view.app
        assert isinstance(app, FleetApp)
        monkeypatch.setattr(settings_service, "set_one_model", refuses)
        box = _row(block).query_one(Checkbox)
        box.value = True
        await settle(app)
        assert box.value is False and view.changes == []
        assert any("read-only file system" in note.message for note in app._notifications)

    _on_the_page(ONE, body)


def test_a_click_in_an_rlx_opened_in_an_agents_shell_changes_nothing(
    no_network: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The choice is the person's: the row goes back, and says why."""
    monkeypatch.setenv(FLEET_AGENT_ENV_VAR, "agt_an_agent")

    async def body(pilot: Pilot[None], view: AccountsView, block: OneModelBlock) -> None:
        app = view.app
        assert isinstance(app, FleetApp)
        await pilot.click(_row(block).query_one(Checkbox))
        await settle(app)
        assert _row(block).query_one(Checkbox).value is False and _held() is None
        [said] = [each.message for each in app._notifications]
        assert "the one model for every agent is the owner's switch" in said

    _on_the_page(ONE, body)


def test_the_agents_that_wait_are_looked_for_when_a_click_can_no_longer_be_undone(
    no_network: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    looked: list[bool] = []
    monkeypatch.setattr(one_model, "UNDO_SECONDS", 0.2)
    monkeypatch.setattr(one_model, "switch_waiting", lambda: looked.append(True))

    async def body(pilot: Pilot[None], view: AccountsView, block: OneModelBlock) -> None:
        app = view.app
        assert isinstance(app, FleetApp)
        _row(block).query_one(Checkbox).value = True
        await settle(app)
        for _ in range(40):
            await pilot.pause(0.1)
            if looked:
                break
        assert looked == [True]

    _on_the_page(ONE, body)


@pytest.mark.parametrize("frame", [ONE, THREE], ids=["one", "three"])
@pytest.mark.parametrize("width", [80, 100, 120, 190])
def test_a_row_fits_the_page_at_every_width(
    no_network: dict[str, Any],  # noqa: F811
    frame: AccountsOverview,
    width: int,
) -> None:
    async def body(pilot: Pilot[None], view: AccountsView, block: OneModelBlock) -> None:
        for row in block.query(OneModelRow):
            for control in (*row.query(Checkbox), *row.query(Select)):
                if control.display:
                    assert control.region.right <= block.region.right, (width, control)
                    assert control.region.width >= 8

    _on_the_page(frame, body, size=(width, 45))


def test_its_line_names_an_agent_as_the_agents_row_does(
    no_network: dict[str, Any],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In the theme the person picked, and at once in another picked while the page is open."""
    agent = FleetAgent(
        id="agt_1",
        project_id="prj_1",
        label="coder-1",
        role="coder",
        pane_id="%1",
        tmux_socket="rlx-tests-none",
        cwd=tmp_path,
        created_at=datetime.now(tz=UTC),
    )
    read = one_model.read_rows

    def rows(signed_in: Any, *, called: Callable[[FleetAgent], str]) -> tuple[one_model.Row, ...]:
        line = f"{called(agent)} waits: it is in plan mode."
        return tuple(replace(row, line=line) for row in read(signed_in, called=called))

    monkeypatch.setattr(one_model, "read_rows", rows)

    async def body(pilot: Pilot[None], view: AccountsView, block: OneModelBlock) -> None:
        app = view.app
        assert isinstance(app, FleetApp)
        said = _row(block).query_one(".one-model-said", Static)
        for theme, called in (("family", "Kid 1"), ("plain", "coder-1")):
            app.post_message(UiSettingsChanged(settings_service.set_names(theme)))
            await settle(app)
            assert _said(said) == f"{called} waits: it is in plan mode."

    _on_the_page(ONE, body)


# --- an account that could not run the choice ----------------------------------------------------

TWO_ACCOUNTS = ((1, "plain claude"), (2, "a second account with a rather long name"))


def _cannot(monkeypatch: pytest.MonkeyPatch, *slots: tuple[int, str]) -> list[tuple[int, str]]:
    """``slots``' accounts may be tried again, until they are; the list says which still may."""
    left, read = list(slots), one_model.read_rows

    def rows(signed_in: Any, **called: Any) -> tuple[one_model.Row, ...]:
        return tuple(
            replace(row, again=tuple(left)) if row.agent == CLAUDE else row
            for row in read(signed_in, **called)
        )

    def tried(agent: str, slot: int) -> None:
        assert agent == CLAUDE
        left[:] = [one for one in left if one[0] != slot]

    monkeypatch.setattr(one_model, "read_rows", rows)
    monkeypatch.setattr(one_model, "try_again", tried)
    return left


def _again(block: OneModelBlock) -> list[str]:
    buttons = [one for one in block.query(AgainButton) if one.region.area]
    return [str(button.label) for button in buttons]


def test_try_again_has_one_account_asked_again_and_goes(
    no_network: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    left, looked = _cannot(monkeypatch, *TWO_ACCOUNTS), list[bool]()
    monkeypatch.setattr(one_model, "switch_waiting", lambda: looked.append(True))
    _tick()

    async def body(pilot: Pilot[None], view: AccountsView, block: OneModelBlock) -> None:
        app = view.app
        assert isinstance(app, FleetApp)
        assert _again(block) == [f"Try again on {name}" for _, name in TWO_ACCOUNTS]
        looked.clear()
        second = block.query(AgainButton).last()
        second.focus()
        await pilot.press("enter")
        await settle(app)
        assert left == [TWO_ACCOUNTS[0]] and _again(block) == ["Try again"]
        assert looked, "the agents that wait there already are looked for at once"
        assert block.query_one(Checkbox).has_focus, "and the next key is the row's"
        assert await pilot.click(block.query_one(AgainButton))
        await settle(app)
        assert left == [] and _again(block) == []
        assert _held() == (True, "opus", "high"), "the choice is as it was"

    _on_the_page(ONE, body)


def test_there_is_no_try_again_where_every_account_runs_the_choice_or_it_is_off(
    no_network: dict[str, Any],  # noqa: F811
) -> None:
    async def body(pilot: Pilot[None], view: AccountsView, block: OneModelBlock) -> None:
        assert not block.query(AgainButton)
        assert not block.query_one(".one-model-again").display

    _on_the_page(ONE, body)
    _tick()
    _on_the_page(ONE, body)


def test_an_agent_s_shell_has_nothing_tried_again(
    no_network: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _tick()
    left = _cannot(monkeypatch, TWO_ACCOUNTS[0])
    monkeypatch.setenv(FLEET_AGENT_ENV_VAR, "agt_an_agent")

    async def body(pilot: Pilot[None], view: AccountsView, block: OneModelBlock) -> None:
        app = view.app
        assert isinstance(app, FleetApp)
        await pilot.click(block.query_one(AgainButton))
        await settle(app)
        assert left and _again(block) == ["Try again"]
        [said] = [each.message for each in app._notifications]
        assert "the one model for every agent is the owner's switch" in said

    _on_the_page(ONE, body)


@pytest.mark.parametrize("width", [80, 100, 190])
def test_try_again_fits_the_page(
    no_network: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    width: int,
) -> None:
    _cannot(monkeypatch, *TWO_ACCOUNTS)
    _tick()

    async def body(pilot: Pilot[None], view: AccountsView, block: OneModelBlock) -> None:
        buttons = list(block.query(Button))
        assert len(buttons) == 2
        said = block.query_one(".one-model-said").region
        tops = [button.region.y for button in buttons]
        assert tops == [said.bottom, said.bottom + 1], "each on a line of its own, below"
        for button in buttons:
            assert button.region.right <= block.region.right
            whole = button.region.width >= len(str(button.label))
            assert whole or width == 80, "only a long name is cut, and only on a narrow page"

    _on_the_page(ONE, body, size=(width, 45))


# --- what the other pages say while it is on -----------------------------------------------------


def _tick(on: bool = True) -> None:
    settings_service.set_one_model(CLAUDE, on=on, model="opus", effort="high")


def test_the_spawn_dialog_shows_the_choice_over_pins_and_the_last_pick(
    git_project: ProjectInfo,
    spawns: SpawnRecorder,
) -> None:
    model_memory.remember(model="sonnet", effort="low")
    dialog_suite._pin_reviewer()
    _tick()

    async def scenario(pilot: Pilot[None], host: Host, dialog: SpawnDialog) -> list[Any]:
        seen: list[Any] = [
            dialog_suite.fields(dialog),
            dialog.query_one("#spawn-model", Input).placeholder,
        ]
        select(dialog, "role").value = "reviewer"
        await pilot.pause()
        seen.append(dialog_suite.fields(dialog))
        submit(dialog).press()
        await dialog_settle(pilot)
        return seen

    opened, blank, reviewer = drive(git_project, scenario)
    assert opened == reviewer == ("opus", "high")
    assert blank == "(one model for every agent: opus)"
    assert spawns.calls == [(git_project.id, "reviewer", UNTOUCHED)], "shown is not named"


def test_a_model_changed_in_the_spawn_dialog_is_sent_for_that_agent(
    git_project: ProjectInfo,
    spawns: SpawnRecorder,
) -> None:
    _tick()

    async def scenario(pilot: Pilot[None], host: Host, dialog: SpawnDialog) -> None:
        dialog.query_one("#spawn-model", Input).value = "haiku"
        await pilot.pause()
        submit(dialog).press()
        await dialog_settle(pilot)

    drive(git_project, scenario)
    assert spawns.calls == [(git_project.id, "coder", {**UNTOUCHED, "model": "haiku"})]


def test_the_settings_page_says_a_roles_own_model_is_kept_and_not_used() -> None:
    assert one_model.settings_line() == ""
    _tick()
    assert one_model.settings_line() == (
        "One model for every agent is on (Accounts): Claude Code runs Opus (latest) at high "
        "effort. A role's own model is kept here and not used until you untick it."
    )

    async def go() -> tuple[bool, str]:
        host = AppHost()
        async with host.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            line = host.query_one("#settings-one-model", Static)
            return line.has_class("shown"), _said(line)

    shown, said = asyncio.run(go())
    assert shown and said == one_model.settings_line()
    _tick(on=False)
    assert one_model.settings_line() == ""


def test_the_harness_command_says_where_a_fleet_agents_model_comes_from() -> None:
    _tick()
    done = CliRunner().invoke(cli, ["--json", "team", "harness"])
    assert done.exit_code == 0, done.output
    assert '"shared"' in done.output


# --- the file ------------------------------------------------------------------------------------


def test_what_this_rlx_does_not_know_of_the_setting_stays_in_the_file() -> None:
    """Another agent's row, or a later rlx's key, through a save by this one."""
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(
        'config_version = 3\n[agents.one_model.later-agent]\non = true\nmodel = "x/y"\n'
        "sooner = 3\n",
        encoding="utf-8",
    )
    _tick()
    held = tomllib.loads(config_path().read_text(encoding="utf-8"))["agents"]["one_model"]
    assert held["later-agent"] == {"on": True, "model": "x/y", "sooner": 3}
    assert held[CLAUDE] == {"on": True, "model": "opus", "effort": "high"}
    assert one_model.any_on() and one_model.settings_line().count("runs") == 1


def test_the_models_own_effort_takes_the_key_out() -> None:
    _tick()
    settings_service.set_one_model(CLAUDE, on=True, model="opus", effort=None)
    held = tomllib.loads(config_path().read_text(encoding="utf-8"))["agents"]["one_model"]
    assert held[CLAUDE] == {"on": True, "model": "opus"}
    assert _held() == (True, "opus", None)


@pytest.mark.parametrize("name", ["", "  ", "--model", "a b", "x" * 101, "$(id)", "a;b"])
def test_what_is_no_models_name_is_refused(name: str) -> None:
    with pytest.raises(ValueError, match="a model's name is"):
        settings_service.set_one_model(CLAUDE, on=True, model=name, effort=None)
    assert _held() is None
