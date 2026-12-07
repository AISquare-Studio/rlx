"""UP1: the first start after an update into 0.10.3 says once to restart the agents.

0.10.3 reads a file a board command names (``task add --detail-file``) only inside the tree the
agent's launch named, and an agent 0.10.2.1 started has none: every one running across the
update fails that command until it is restarted. The in-app update reattaches agents, it does
not relaunch them, and nothing said so (RR1, board seq 8633, MAJOR 1). Now every asq a person
opens records the release it runs, and the first one after an update into the rule says, once,
in words, to restart them: all at once, or one by one, managers first. A calm toast: never the
bell, never the needs-you lane. An update between two releases that both have the rule says
nothing.

The release that runs is ``updates.__version__``, set per test: rc still says 0.10.2.1 until
the release bump. The store is the suite's own isolated one.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from textual.app import App
from textual.widgets._toast import Toast

from aisquare.cli.ui import app as ui_app
from aisquare.cli.ui import icons
from aisquare.cli.ui.app import FleetApp
from aisquare.core.store import store_session
from aisquare.services import updates
from tests.test_ui_shell import Script, no_real_tmux, script, seed, status  # noqa: F401
from tests.ui_workers import settle_page

THE_RULE = "0.10.3"


def _runs(monkeypatch: pytest.MonkeyPatch, version: str) -> None:
    monkeypatch.setattr(updates, "__version__", version)


def _recorded() -> str | None:
    with store_session() as store:
        return store.ui_state(updates.STARTED_KEY)


def _record(version: str) -> None:
    with store_session() as store:
        store.set_ui_state(updates.STARTED_KEY, version)


# --- the rule ---------------------------------------------------------------------------------


@pytest.mark.parametrize("before", [None, "0.10.2.1", "0.10.2", "0.9.2"])
def test_an_update_into_the_rule_says_it_once_and_never_again(
    monkeypatch: pytest.MonkeyPatch, before: str | None
) -> None:
    """0.10.2.1 records no start (``None``); a release before the rule that this code ran as
    records its own. Either way the first start of 0.10.3 with agents running says it, and the
    next start does not."""
    if before is not None:
        _record(before)
    _runs(monkeypatch, THE_RULE)

    first = updates.restart_after_update(True)
    second = updates.restart_after_update(True)

    assert (first, second) == (True, False)
    assert _recorded() == THE_RULE


@pytest.mark.parametrize(
    ("before", "now"),
    [("0.10.3", "0.10.4"), ("0.10.3", "0.10.3.1"), ("0.10.3rc1", "0.10.3"), ("0.10.4", "0.10.3")],
)
def test_an_update_between_two_releases_with_the_rule_says_nothing(
    monkeypatch: pytest.MonkeyPatch, before: str, now: str
) -> None:
    _record(before)
    _runs(monkeypatch, now)

    assert updates.restart_after_update(True) is False
    assert _recorded() == now, "the start records the release it runs"


def test_with_no_agent_running_nothing_is_said_and_the_update_is_still_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No agent runs at the first start: none needs a restart, and one started after it is the
    new release's, so a later start with agents says nothing either."""
    _runs(monkeypatch, THE_RULE)

    assert updates.restart_after_update(False) is False
    assert _recorded() == THE_RULE
    assert updates.restart_after_update(True) is False


def test_a_release_before_the_rule_says_nothing_until_the_update_into_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _runs(monkeypatch, "0.10.2.1")
    assert updates.restart_after_update(True) is False
    assert _recorded() == "0.10.2.1"

    _runs(monkeypatch, THE_RULE)
    assert updates.restart_after_update(True) is True


def test_a_store_that_will_not_answer_says_nothing_and_never_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unreadable() -> object:
        raise OSError("database is locked")

    _runs(monkeypatch, THE_RULE)
    monkeypatch.setattr(updates, "store_session", unreadable)

    assert updates.restart_after_update(True) is False


# --- the app ----------------------------------------------------------------------------------


def _team(tmp_path: Path, scripted: Script, *, alive: bool = True) -> None:
    """A project with a manager and a coder that an earlier release started."""
    seed(tmp_path, ("prj_a", "a", "able-ant"))
    scripted["prj_a"] = [
        status("prj_a", "manager", "manager", "waiting" if alive else "exited"),
        status("prj_a", "coder-1", "coder", "working" if alive else "exited"),
    ]


def _start(scope: frozenset[str] | None = None) -> list[tuple[str, str]]:
    """One asq start with the production check, as ``run_ui`` builds it: the toasts it shows,
    each with its severity. ``scope``: the projects ``ui --project``/``--group`` lists."""

    async def run() -> list[tuple[str, str]]:
        app = FleetApp(
            refresh_seconds=3600,
            doctor=lambda: [],
            restart_check=updates.restart_after_update,
            scope=scope,
        )
        async with app.run_test(size=(140, 40), notifications=True) as pilot:
            await settle_page(app)
            await pilot.pause()
            return [
                (
                    toast.render().plain,
                    next(c for c in ("-information", "-warning", "-error") if toast.has_class(c)),
                )
                for toast in app.screen.query(Toast)
            ]

    return asyncio.run(run())


def test_the_first_start_after_the_update_says_it_calmly_once_and_never_rings(
    tmp_path: Path,
    script: Script,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """From 0.10.2.1, which records no start, to 0.10.3 with a manager and a coder running: one
    information toast, in words (no command, R13), and no bell. The next start says nothing."""
    rang: list[str] = []
    monkeypatch.setattr(App, "bell", lambda _app: rang.append("bell"))
    _runs(monkeypatch, THE_RULE)

    _team(tmp_path, script)

    first = _start()
    again = _start()

    assert (ui_app.RESTART_AFTER_UPDATE, "-information") in first, first
    assert [toast for toast, _ in again if toast == ui_app.RESTART_AFTER_UPDATE] == []
    assert rang == []
    words = ui_app.RESTART_AFTER_UPDATE
    assert f"Restart all… under {icons.SETTINGS_NAME} does every one" in words
    # One by one, managers first; Restart all brings each manager back last (UP1 review, NIT 1).
    assert "each agent's Restart, managers first" in words
    assert words.count("managers first") == 1


def test_a_start_after_an_update_between_releases_with_the_rule_says_nothing(
    tmp_path: Path,
    script: Script,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _team(tmp_path, script)
    _record(THE_RULE)
    _runs(monkeypatch, "0.10.4")

    shown = _start()

    assert ui_app.RESTART_AFTER_UPDATE not in [toast for toast, _ in shown], shown
    assert _recorded() == "0.10.4"


def test_a_start_with_no_agent_alive_says_nothing(
    tmp_path: Path,
    script: Script,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control for the frame's reading: the same start with every agent exited."""
    _team(tmp_path, script, alive=False)
    _runs(monkeypatch, THE_RULE)

    shown = _start()

    assert ui_app.RESTART_AFTER_UPDATE not in [toast for toast, _ in shown], shown
    assert _recorded() == THE_RULE


@pytest.mark.parametrize("alive", [True, False], ids=["manager-alive", "manager-ended"])
def test_a_start_scoped_away_from_the_running_agents_still_says_it_once(
    tmp_path: Path,
    script: Script,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    alive: bool,
) -> None:
    """The tester's hT (UP1 review, MINOR 1): the first start after the update is ``ui
    --project beta``, beta with no agents, while alpha's manager runs (a live row, as its spawn
    recorded it). The start records the release for the whole home, so it says it then, from
    the frame's count of the whole home's live agents. At 2897065f it counted beta's cards
    alone, recorded the release silently, and the bare start after it, alpha's manager on its
    card, said nothing either: never said. The control: alpha's manager ended, nothing is."""
    seed(tmp_path, ("prj_a", "alpha", "able-ant"), ("prj_b", "beta", "bold-bee"))
    manager = status("prj_a", "manager", "manager", "waiting" if alive else "exited")
    script["prj_a"] = [manager]
    with store_session() as store:
        store.upsert_fleet_agent(manager.agent)
        if not alive:
            store.end_fleet_agent(manager.agent.id, ended_by="stopped")
    _runs(monkeypatch, THE_RULE)

    scoped = _start(scope=frozenset({"prj_b"}))
    bare = _start()

    says = [
        ui_app.RESTART_AFTER_UPDATE in [toast for toast, _ in shown] for shown in (scoped, bare)
    ]
    assert says == ([True, False] if alive else [False, False]), (scoped, bare)
    assert _recorded() == THE_RULE
