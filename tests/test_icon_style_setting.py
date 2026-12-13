"""IC1, addendum 4: the person picks the look of the app's marks, ``[ui] icons``.

``outline`` (set B), ``solid`` (A), ``symbols`` (C, the default since CF1; Outline was until
then) or ``bar`` (D); a value this release does not know, or none, is the default, with no
error, and a file that names one keeps it. App settings ▸ Display has its
*Icons* row, each choice named with a few of its own marks, saved as the other Display
settings are (ctrl+z takes it back). The switch is live, by the theme's path: every drawer
reads ``cli.ui.icons`` as it draws, so after a switch nothing shows the set drawn before.

The no-stale test switches to each real set, and to a probe set whose every mark is new, the
state marks too (the four real sets share those: a switch among them alone could not see a
stale one).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widgets import Button, OptionList, Select, Static, TabbedContent

from aisquare.cli.ui import icons
from aisquare.cli.ui.board import BoardPanel
from aisquare.cli.ui.sidebar import (
    AgentSelected,
    AppSettingsSelected,
    CardChips,
    GroupHeader,
    ProjectTitle,
    SettingsRow,
    SettingsSelected,
)
from aisquare.cli.ui.views import app_settings as app_settings_mod
from aisquare.cli.ui.views.agent import InfoLine
from aisquare.cli.ui.views.app_settings import (
    DISPLAY_TAB,
    ICON_SAMPLE,
    ICONS_CHOICE,
    icon_style_prompt,
)
from aisquare.cli.ui.views.project import TeamStrip
from aisquare.core import config as config_mod
from aisquare.core import paths
from aisquare.core.config import DEFAULT_ICON_STYLE, ICON_STYLES, UiSettings, load_config
from aisquare.core.store import store_session
from aisquare.services import project_groups as groups_service
from aisquare.services import settings as settings_service
from tests import conftest, toast_log
from tests.test_icons import EXPORTS
from tests.test_the_bell_says_what_needs_you import _alphas_board
from tests.test_the_bell_says_what_needs_you import alpha_needs_you as _alpha_needs_you
from tests.test_the_bell_says_what_needs_you import now as _now
from tests.test_ui_shell import (
    Script,
    card_for,
    composited_text,
    drive,
    fleet_app,
    row_for,
    seed,
    settle,
    shown,
    status,
)
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script

#: Re-exported so pytest collects them here (the guards are autouse there, and here).
no_real_tmux = _no_real_tmux
script = _script
alpha_needs_you = _alpha_needs_you
now = _now  # alpha_needs_you's own time, read as each test starts (#766)


@pytest.fixture(autouse=True)
def drawn_set_put_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """The app applies the person's pick to ``icons``' module globals (``icons.draw_style``), as a
    theme is the app's: the set drawn before each test is put back after it."""
    for name in (*EXPORTS, "SETTINGS_NAME", "ACTIVE", "_applied"):
        monkeypatch.setattr(icons, name, getattr(icons, name))  # restored at teardown


def _write_config(ui_lines: str) -> Path:
    """A config file at this test's home with ``[ui]`` holding ``ui_lines`` and silence on
    (``bell = false``): a value read back off it says the file was read, not passed over."""
    config = paths.config_path()
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(
        f"config_version = {config_mod.CONFIG_VERSION}\n\n[ui]\nbell = false\n{ui_lines}\n",
        encoding="utf-8",
    )
    return config


# --- the setting --------------------------------------------------------------------------


@pytest.mark.parametrize("style", ICON_STYLES)
def test_each_style_the_file_names_is_the_one_read(style: str) -> None:
    _write_config(f'icons = "{style}"')
    assert load_config().ui.icons == style
    assert settings_service.ui_settings().icons == style
    assert UiSettings(icons=style).icons == style


@pytest.mark.parametrize(
    "written",
    ['icons = "sparkly"', 'icons = "Outline"', 'icons = "B"', 'icons = ""', "icons = 3", ""],
    ids=["unknown", "capitalised", "set-letter", "empty", "a-number", "missing"],
)
def test_an_unknown_or_missing_style_is_the_default_with_no_error(written: str) -> None:
    """A typo, a later release's style, or none: the default, and the rest of the file read."""
    _write_config(written)
    ui = load_config().ui
    assert ui.icons == DEFAULT_ICON_STYLE and ui.bell is False


def test_a_fresh_home_draws_symbols(tmp_path: Path, script: Script) -> None:
    """The owner's pick for 0.10.4 (CF1, 2026-12-09): Symbols, set C, in a home with no file, a
    new install's; Outline, set B, was. (Flipping the one word to try another set fails this
    test alone, on purpose.)"""
    assert not paths.config_path().exists()
    assert DEFAULT_ICON_STYLE == "symbols" and icons.STYLES[DEFAULT_ICON_STYLE] == "C"
    assert load_config().ui.icons == "symbols" and UiSettings().icons == "symbols"
    seed(tmp_path, ("prj_alpha", "alpha", None))
    script["prj_alpha"] = [status("prj_alpha", "coder-1", "coder", "working")]

    async def go(pilot: Pilot[None]) -> tuple[str, str, str]:
        app = fleet_app(pilot)
        await settle(app)
        row, footer = shown(row_for(app, "agt_alpha_coder-1")), shown(app.query_one(SettingsRow))
        return icons.active_style(), row, footer

    active, row, footer = drive(go)
    symbols = icons.SETS["C"]
    assert active == "symbols"
    assert row.lstrip().startswith(f"{symbols.roles['coder']} coder-1"), row
    assert footer.startswith(f"{symbols.settings} Settings"), footer
    assert not paths.config_path().exists(), "drawing the default writes nothing"


def test_a_file_that_names_outline_keeps_it_through_an_unrelated_save(
    tmp_path: Path, script: Script
) -> None:
    """CF1: a home whose file sets ``icons`` keeps its own set when the default moves on, and a
    save of another setting keeps the key, so it is still theirs after."""
    config = _write_config('icons = "outline"')
    settings_service.set_display_choice("bell", True)  # an unrelated save, to the default
    assert tomllib.loads(config.read_text(encoding="utf-8"))["ui"] == {
        "bell": True,
        "icons": "outline",
    }
    seed(tmp_path, ("prj_alpha", "alpha", None))
    script["prj_alpha"] = [status("prj_alpha", "coder-1", "coder", "working")]

    async def go(pilot: Pilot[None]) -> tuple[str, str]:
        app = fleet_app(pilot)
        await settle(app)
        return icons.active_style(), shown(row_for(app, "agt_alpha_coder-1"))

    active, row = drive(go)
    assert active == "outline"
    assert row.lstrip().startswith(f"{icons.SETS['B'].roles['coder']} coder-1"), row


def test_saving_a_style_writes_it_and_keeps_the_rest_and_an_unknown_one_writes_nothing() -> None:
    config = _write_config("")
    for style in ICON_STYLES:
        assert settings_service.set_icon_style(style).icons == style
        saved = tomllib.loads(config.read_text(encoding="utf-8"))["ui"]
        # Every choice is written, the default's own included (CF1): it is the person's, and
        # stays theirs if a later release changes the default.
        assert (saved["icons"], saved["bell"]) == (style, False)
        assert load_config().ui.icons == style
    before = config.read_bytes()
    with pytest.raises(ValueError, match="sparkly"):
        settings_service.set_icon_style("sparkly")
    assert config.read_bytes() == before


def test_each_choice_is_named_and_shows_a_few_of_its_own_marks() -> None:
    """R13: what the row names is what the app will draw: each choice's name, the default's
    said, and its own manager, coder, tester and reviewer marks."""
    names = {style: icon_style_prompt(style).plain for style in ICON_STYLES}
    named = dict(zip(ICON_STYLES, ["Outline", "Solid", "Symbols", "Colour bar"], strict=True))
    named[DEFAULT_ICON_STYLE] += " (default)"
    assert [name.split("  ")[0] for name in names.values()] == list(named.values())
    for style, prompt in names.items():
        own = icons.SETS[icons.STYLES[style]]
        assert prompt.split("  ")[1].split() == [own.roles[role] for role in ICON_SAMPLE], style
        assert ("(default)" in prompt) is (style == DEFAULT_ICON_STYLE)


def test_a_drawn_mark_reads_no_setting_and_board_w_applies_it_as_it_starts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A mark read at a module's import (a test's table of chips) read the config there, at the
    suite's collection, before a test's home is its own: the full suite's real-home guard
    caught it. ``watch.role_icon`` reads the set drawn; ``board -w`` (``watch.run_watch``)
    applies the person's as it starts, as the shell does."""
    from aisquare.cli import watch

    reads: list[str] = []
    real = settings_service.ui_settings

    def counted() -> UiSettings:
        reads.append("read")
        return real()

    monkeypatch.setattr(settings_service, "ui_settings", counted)
    monkeypatch.setattr(icons, "_applied", False)  # as a fresh command's process
    assert watch.role_icon("coder") == icons.ROLE_ICON["coder"] and reads == []
    style = next(s for s in ICON_STYLES if s != DEFAULT_ICON_STYLE)
    settings_service.set_icon_style(style)
    drew: list[str] = []
    monkeypatch.setattr(watch, "_run_tui", lambda *_a, **_k: drew.append(icons.active_style()))
    watch.run_watch(1.0)
    assert drew == [style] and reads == ["read"]
    assert watch.role_icon("coder") == icons.SETS[icons.STYLES[style]].roles["coder"]


_IMPORT_EVERY_CLI_MODULE = r"""
import importlib, json, os, pkgutil, sys


def spelt(path):
    return os.path.normcase(os.path.abspath(path))


real = [spelt(top) for top in json.loads(sys.argv[1])]
named = ("HOME", "USERPROFILE", "AISQUARE_HOME", "RLX_HOME")
watched = real + [spelt(os.environ[name]) for name in named if name in os.environ]
seen = []


def hook(event, args):
    if event not in ("open", "os.scandir", "os.listdir", "os.mkdir") or not args:
        return
    try:
        path = spelt(os.fsdecode(os.fspath(args[0])))
    except TypeError:  # a file descriptor
        return
    if any(path == top or path.startswith(top + os.sep) for top in watched):
        seen.append([event, path])
        raise PermissionError(f"a home read at import: {path}")


refused = []
for top in real:  # the hook itself, called: it refuses each of them (no event, no read)
    try:
        hook("open", (os.path.join(top, "config.toml"), "r", 0))
    except PermissionError:
        refused.append(top)
seen.clear()
sys.addaudithook(hook)
import aisquare.cli

failed = []
for info in pkgutil.walk_packages(aisquare.cli.__path__, "aisquare.cli."):
    try:
        importlib.import_module(info.name)
    except Exception as exc:  # noqa: BLE001
        failed.append([info.name, repr(exc)])
imported = sorted(name for name in sys.modules if name.startswith("aisquare.cli"))
at_import = list(seen)
from aisquare.services import settings as settings_service

try:  # the control: a read of the setting is seen
    settings_service.ui_settings()
except Exception:  # noqa: BLE001
    pass
print(json.dumps({"seen": at_import, "control": seen[len(at_import):], "failed": failed,
                  "imported": imported, "real": real, "refused": refused}))
"""
"""Every module under ``aisquare.cli`` imported in a fresh interpreter, each home watched by an
audit hook that records and refuses any read of it; then, as its control, the setting read.
The developer's own homes come in as its one argument (:func:`developers_homes`)."""


def developers_homes() -> list[str]:
    """The developer's own rlx homes, ``.rlx`` and ``.aisquare``, under each name the run
    knows the developer's home by: as the run found it (``Path.home``: ``HOME``, or
    ``USERPROFILE`` on Windows), the ``USERPROFILE`` it found, and the user database's
    (``paths.account_home``, none on Windows); and the home the shell named, if it named one.
    Read here, in the suite, and handed to the child, which read the user database with
    ``pwd`` before: Windows has none (IC1 CI 47914407418, shards 3 and 4)."""
    tops = {conftest._DEVELOPERS_HOME, paths.account_home()}
    if conftest._DEVELOPERS_USERPROFILE:
        tops.add(Path(conftest._DEVELOPERS_USERPROFILE))
    homes = {str(home) for top in tops if top for home in paths.default_homes(user_home=top)}
    if conftest.SHELL_HOME:
        homes.add(conftest.SHELL_HOME)
    return sorted(homes)


@pytest.mark.parametrize("homes", ["named", "unset"])
def test_importing_every_cli_module_reads_no_config_file(tmp_path: Path, homes: str) -> None:
    """Addendum 6, G3: no module reads the config, or anything else of a home, as it is
    imported: a mark read at an import read the person's setting from the config, at the
    suite's collection, before a test's home was its own. The homes named (as the suite runs)
    or not set at all (the default home, under ``HOME``, and ``USERPROFILE`` on Windows); the
    developer's own homes are watched too (:func:`developers_homes`), and the hook refuses each
    of them. The home holds a config naming a set, so a read of it would be seen: the control,
    the setting read after the imports, is."""
    home = tmp_path / "home"
    config = home / ".rlx" / "config.toml"  # the config path of both: the control reads it
    config.parent.mkdir(parents=True)
    config.write_text(
        f'config_version = {config_mod.CONFIG_VERSION}\n\n[ui]\nicons = "solid"\n',
        encoding="utf-8",
    )
    before = sorted(home.rglob("*"))
    env = {
        "PATH": os.environ.get("PATH", ""),
        # Windows: asyncio's _overlapped opens a socket at import, which needs SYSTEMROOT
        # (tests/test_remote_stays_off_the_hook_path.py); the home is USERPROFILE's there too.
        **{name: os.environ[name] for name in ("SYSTEMROOT",) if name in os.environ},
        **dict.fromkeys(conftest.USER_HOME_VARS, str(home)),
        "PYTHONDONTWRITEBYTECODE": "1",
        **(
            {"AISQUARE_HOME": str(config.parent), "RLX_HOME": str(config.parent)}
            if homes == "named"
            else {}
        ),
    }
    real = developers_homes()
    done = subprocess.run(
        [sys.executable, "-I", "-B", "-c", _IMPORT_EVERY_CLI_MODULE, json.dumps(real)],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    seen = json.loads(done.stdout.strip().splitlines()[-1])
    assert seen["failed"] == [], seen["failed"]
    assert len(seen["imported"]) > 50, "the premise: every cli module imported"
    assert len(real) >= 2 and seen["refused"] == seen["real"], "the developer's homes refused"
    assert seen["seen"] == [], "a home read as a module was imported"
    config_seen = ["open", os.path.normcase(str(config))]
    assert config_seen in seen["control"], "the control: a read of it is seen"
    assert sorted(home.rglob("*")) == before, "nothing made under the home"


def test_the_phone_pages_marks_are_the_same_in_every_set() -> None:
    """The phone page is a file served as it is, so it cannot follow the setting. Its badges
    draw the exited and paused marks (tests/test_remote_page.py ties them to the sidebar's),
    which every set shares: no pick can make the page disagree with the app."""
    assert len({s.exited for s in icons.SETS.values()}) == 1
    assert len({s.paused for s in icons.SETS.values()}) == 1


# --- App settings ▸ Display ▸ Icons, in the running app -----------------------------------


async def _display_tab(pilot: Pilot[None]) -> Select[str]:
    app = fleet_app(pilot)
    app.post_message(AppSettingsSelected())
    await settle(app)
    app.query_one("#app-settings-tabs", TabbedContent).active = DISPLAY_TAB
    await settle(app)
    return app.query_one(f"#{ICONS_CHOICE}", Select)


def test_choosing_each_set_saves_it_draws_it_at_once_and_ctrl_z_puts_the_one_before_back(
    tmp_path: Path, script: Script
) -> None:
    seed(tmp_path, ("prj_alpha", "alpha", None))
    script["prj_alpha"] = [status("prj_alpha", "coder-1", "coder", "working")]
    order = [*(s for s in ICON_STYLES if s != DEFAULT_ICON_STYLE), DEFAULT_ICON_STYLE]

    def drawn(app: Any) -> tuple[str, str]:
        return shown(row_for(app, "agt_alpha_coder-1")), shown(app.query_one(SettingsRow))

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        told = toast_log.record(app)
        select = await _display_tab(pilot)
        seen: dict[str, Any] = {"first": (select.value, icons.active_style())}
        for style in order:
            select.focus()
            select.value = style
            await settle(app)
            row, footer = drawn(app)
            seen[style] = (load_config().ui.icons, icons.active_style(), row, footer)
            label = select.query_one("SelectCurrent #label", Static)
            seen[f"{style} closed"] = (composited_text(app, label).strip(), label.region.height)
        seen["told"] = list(told)
        select.focus()
        await pilot.press("ctrl+z")
        await settle(app)
        row, footer = drawn(app)
        seen["undone"] = (load_config().ui.icons, icons.active_style(), select.value, row, footer)
        seen["told after"] = list(told)
        return seen

    seen = drive(go)
    assert seen["first"] == (DEFAULT_ICON_STYLE, DEFAULT_ICON_STYLE)
    for style in order:
        own = icons.SETS[icons.STYLES[style]]
        file, active, row, footer = seen[style]
        assert (file, active) == (style, style), style
        assert row.lstrip().startswith(f"{own.roles['coder']} coder-1"), (style, row)
        assert footer.startswith(f"{own.settings} Settings"), (style, footer)
        # The closed select shows the whole choice on its one row (a narrower one wrapped
        # Outline's last mark onto a second).
        assert seen[f"{style} closed"] == (icon_style_prompt(style).plain, 1), style
    assert [t for t in seen["told"] if t.startswith("Saved Icons")] == [
        f"Saved Icons: {icons.STYLE_NAMES[style]} · Undo: ctrl+z" for style in order
    ]
    before = order[-2]  # ctrl+z: the last choice taken back, the one before it drawn
    own = icons.SETS[icons.STYLES[before]]
    file, active, value, row, footer = seen["undone"]
    assert (file, active, value) == (before, before, before)
    assert row.lstrip().startswith(f"{own.roles['coder']} coder-1"), row
    assert footer.startswith(f"{own.settings} Settings"), footer
    assert seen["told after"][-1] == f"Undone: Icons: {icons.STYLE_NAMES[order[-1]]}"


def test_a_new_app_starts_in_the_set_the_file_names(tmp_path: Path, script: Script) -> None:
    seed(tmp_path, ("prj_alpha", "alpha", None))
    script["prj_alpha"] = [status("prj_alpha", "manager", "manager", "working")]
    style = next(s for s in ICON_STYLES if s != DEFAULT_ICON_STYLE)
    settings_service.set_icon_style(style)
    own = icons.SETS[icons.STYLES[style]]

    async def go(pilot: Pilot[None]) -> tuple[str, str, Any]:
        app = fleet_app(pilot)
        await settle(app)
        select = await _display_tab(pilot)
        return icons.active_style(), shown(row_for(app, "agt_alpha_manager")), select.value

    active, row, value = drive(go)
    assert (active, value) == (style, style)
    assert row.lstrip().startswith(f"{own.roles['manager']} manager"), row


# --- nothing stale after a switch ---------------------------------------------------------

#: A set no release draws, every mark new: the state marks too, which the four real sets share.
PROBE = icons.IconSet(
    name="Probe",
    roles=dict(zip(icons.SETS["B"].roles, "αβγδεζηθι", strict=True)),
    custom="κ",
    group="ϖ",
    project="μ",
    exited="φ",
    limited="ξ",
    paused="π",
    suspended="ς",
    not_moved="ψ",
    done="χ",
    settings="ω",
    sound_on="τ",
    sound_off="ϑ",
    power_saver="ϟ",
    pinned="ϗ",
)


@pytest.fixture
def probe_set(monkeypatch: pytest.MonkeyPatch) -> None:
    """``probe``, a fifth choice for this test: on the Icons row, in the file, and drawn."""
    real = {
        mark
        for each in icons.SETS.values()
        for mark in (*each.roles.values(), *each[2:])
        if isinstance(mark, str)
    }
    probe = {*PROBE.roles.values(), *PROBE[2:]}
    assert not probe & real, "the premise: no probe mark is a real set's"
    styles = (*ICON_STYLES, "probe")
    monkeypatch.setitem(icons.SETS, "P", PROBE)
    monkeypatch.setitem(icons.STYLES, "probe", "P")
    monkeypatch.setitem(icons.STYLE_NAMES, "probe", "Probe")
    for module in (config_mod, settings_service, app_settings_mod):
        monkeypatch.setattr(module, "ICON_STYLES", styles)


def _prompts(feed: OptionList) -> list[str]:
    out: list[str] = []
    for index in range(feed.option_count):
        prompt = feed.get_option_at_index(index).prompt
        out.append(getattr(prompt, "plain", None) or str(prompt))
    return out


@pytest.mark.usefixtures("alpha_needs_you", "probe_set")
@pytest.mark.parametrize("style", [*(s for s in ICON_STYLES if s != DEFAULT_ICON_STYLE), "probe"])
def test_after_a_switch_no_drawer_shows_the_set_drawn_before(
    tmp_path: Path, script: Script, style: str
) -> None:
    """Alpha: a manager, ``coder-1`` waiting on the person, and a paused, an exited and a limited
    agent; beta in a group. Every view that draws a mark is opened first (the agent view, the
    project's Manager tab and Board, its Settings, the Settings hub), then the set is switched on
    App settings ▸ Display. The sidebar is read at once, with no fleet tick between; each view
    as the person goes back to it. Each draws the new set's marks and none of the old."""
    script["prj_alpha"] = [
        *script["prj_alpha"],
        status("prj_alpha", "coder-2", "coder", "paused", minute=2),
        status("prj_alpha", "tester-1", "tester", "exited", minute=3, exit_status=0),
        status("prj_alpha", "reviewer-1", "reviewer", "limited", minute=4),
    ]
    with store_session() as store:
        groups_service.create_group(store, "tools", ["prj_beta"])
    old = icons.ACTIVE
    new = icons.SETS[icons.STYLES[style]]

    def rows(app: Any) -> dict[str, str]:
        return {
            label: shown(row_for(app, f"agt_alpha_{label}"))
            for label in ("manager", "coder-1", "coder-2", "tester-1", "reviewer-1")
        }

    def sidebar(app: Any) -> dict[str, str]:
        return {
            **rows(app),
            "alpha": shown(card_for(app, "prj_alpha").query_one(ProjectTitle)),
            "alpha chips": shown(card_for(app, "prj_alpha").query_one(CardChips)),
            "tools": shown(app.sidebar.query_one(GroupHeader)),
            "footer": shown(app.query_one(SettingsRow)),
        }

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        await settle(app)
        app.post_message(AgentSelected("prj_alpha", "agt_alpha_coder-1"))
        await settle(app)
        board: BoardPanel = await _alphas_board(pilot)
        tabs = app.query_one("#project-prj_alpha", TabbedContent)
        tabs.active = "tab-settings"
        await settle(app)
        app.post_message(SettingsSelected())
        await settle(app)
        seen: dict[str, Any] = {"before": sidebar(app)}
        select = await _display_tab(pilot)
        select.focus()
        select.value = style
        await settle(app)
        seen["drawn"] = icons.active_style()
        seen["sidebar"] = sidebar(app)  # at once: no tick, no view change
        project = app.query_one("#project-prj_alpha")
        seen["pause"] = str(project.query_one("#pause-agents", Button).label)
        tabs.active = "tab-board"
        await settle(app)
        seen["team"] = shown(board.query_one("#sessions", Static))
        seen["feed"] = _prompts(board.query_one("#feed", OptionList))
        tabs.active = "tab-manager"
        await settle(app)
        seen["manager header"] = shown(project.query_one("#manager-header", InfoLine))
        seen["team line"] = shown(project.query_one("#team-strip", TeamStrip))
        app.post_message(AgentSelected("prj_alpha", "agt_alpha_coder-1"))
        await settle(app)
        seen["agent header"] = shown(app.query_one("#agent-header", InfoLine))
        app.post_message(SettingsSelected())
        await settle(app)
        seen["hub"] = shown(app.query_one("#settings-title", Static))
        return seen

    seen = drive(go)
    assert seen["drawn"] == style

    def holds(where: str, text: str, kind: str) -> None:
        mark, was = getattr(new, kind), getattr(old, kind)
        if mark:
            assert mark in text, f"{where}: {kind} {mark!r} not drawn: {text!r}"
        if was and was != mark:
            assert was not in text, f"{where}: the old {kind} {was!r} still drawn: {text!r}"

    def holds_role(where: str, text: str, role: str) -> None:
        mark, was = new.roles[role], old.roles[role]
        assert mark in text, f"{where}: {role} {mark!r} not drawn: {text!r}"
        if was != mark:
            assert was not in text, f"{where}: the old {role} {was!r} still drawn: {text!r}"

    before, after = seen["before"], seen["sidebar"]
    assert before["manager"].lstrip().startswith(old.roles["manager"]), "the premise"
    for label, role in [
        ("manager", "manager"),
        ("coder-1", "coder"),
        ("coder-2", "coder"),
        ("tester-1", "tester"),
        ("reviewer-1", "reviewer"),
    ]:
        holds_role(f"sidebar row {label}", after[label], role)
    holds("sidebar row coder-2", after["coder-2"], "paused")
    holds("sidebar row tester-1", after["tester-1"], "exited")
    holds("sidebar row reviewer-1", after["reviewer-1"], "limited")
    holds("alpha's card", after["alpha"], "project")
    holds("alpha's card chips", after["alpha chips"], "limited")
    holds("the tools group", after["tools"], "group")
    fold, header = after["tools"].lstrip().split(" ", 1)  # ▾ or ▸, then the header
    assert fold in "▾▸" and header.startswith(icons.with_icon(new.group, "tools")), header
    holds("the footer", after["footer"], "settings")
    holds("Settings' Pause agents", seen["pause"], "paused")
    for role in ("manager", "coder"):
        holds_role("the Board's team block", seen["team"], role)
    assert seen["feed"], "the premise: the manager's question in the Stream"
    holds_role("the Board's Stream", "\n".join(seen["feed"]), "manager")
    holds_role("the Manager tab's header", seen["manager header"], "manager")
    holds_role("the project's team line", seen["team line"], "coder")
    holds_role("the agent view's header", seen["agent header"], "coder")
    holds("the Settings hub", seen["hub"], "settings")
