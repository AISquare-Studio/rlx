"""A four-part release, 0.10.2.1, is newer than 0.10.2 to every reader of a version (0.10.2.1).

The hotfix after 0.10.2 is numbered 0.10.2.1, the first four-part version rlx ships. Every
place that orders, offers or checks a release must rank it after 0.10.2 and before 0.10.3,
or an install of 0.10.1 or 0.10.2 would never be offered it (the hub's condition (a) on
the hotfix, whose board note runs each tag's own copy of these readers from ``git show``).
These are this tree's: the version math, the daily update check, ``rlx upgrade``'s plan, the
app's Update dialog, install.sh's compare, the daily ping and which install's move pauses.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from aisquare.services import install_route, lifecycle, updates
from aisquare.services.install_route import InstallRoute, LatestRelease
from aisquare.services.lifecycle import UpgradePlan
from tests.installer_seams import no_real_installer  # noqa: F401 — autouse, applied by import
from tests.test_lifecycle_upgrade import Machine, Tool, machine, tool  # noqa: F401
from tests.test_release_check import running  # noqa: F401

HOTFIX = "0.10.2.1"
NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("candidate", "than", "newer"),
    [
        (HOTFIX, "0.10.2", True),
        (HOTFIX, "0.10.1", True),
        (HOTFIX, "0.10.2.0", True),
        ("0.10.2", HOTFIX, False),
        ("0.10.3", HOTFIX, True),
        (HOTFIX, "0.10.3rc1", False),
        ("0.10.2.2", HOTFIX, True),
        (HOTFIX, HOTFIX, False),
    ],
)
def test_the_version_math_ranks_a_fourth_field(candidate: str, than: str, newer: bool) -> None:
    assert install_route.version_key(HOTFIX) == (0, (0, 10, 2, 1), (2, 0, 0), (0, 0), (1, 0), "")
    assert install_route.is_newer(candidate, than) is newer
    assert lifecycle.newer_release(candidate, than) is newer


def test_a_fourth_field_is_one_release_a_pin_takes_and_sorts_among_the_rest() -> None:
    assert install_route.same_version(HOTFIX, "0.10.2.1.0")
    assert not install_route.same_version(HOTFIX, "0.10.2")
    assert install_route.version_argument(f"v{HOTFIX}") == HOTFIX
    listed = ["0.10.2", "0.10.3", HOTFIX, "0.10.1"]
    ordered = sorted(listed, key=lambda version: install_route.version_key(version) or ())
    assert ordered == ["0.10.1", "0.10.2", HOTFIX, "0.10.3"]


@pytest.mark.parametrize(
    ("current", "offered"), [("0.10.2", True), ("0.10.1", True), (HOTFIX, False)]
)
def test_the_daily_check_offers_it_to_0_10_1_and_0_10_2(
    running: Tool,  # noqa: F811
    machine: Machine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    current: str,
    offered: bool,
) -> None:
    monkeypatch.setattr(updates, "__version__", current)
    machine.latest = LatestRelease(HOTFIX)

    offer = updates.check_for_release(NOW)

    assert (offer is not None and offer.version == HOTFIX) is offered, offer


def _plan(current: str, target: str | None, *, home_move: str | None = None) -> UpgradePlan:
    from tests.test_home_migration import UI_FACTS

    return UpgradePlan(
        route=InstallRoute(install_route.UV_TOOL, UI_FACTS),
        current=current,
        target=target,
        latest=LatestRelease(HOTFIX),
        argv=("uv",),
        env={},
        reason=None,
        home_move=home_move,
    )


def test_rlx_upgrade_takes_it_as_forwards_and_back_to_0_10_2_as_backwards() -> None:
    assert not _plan("0.10.2", HOTFIX).backwards
    assert _plan(HOTFIX, "0.10.2").backwards


def test_the_app_s_update_dialog_offers_it_as_an_update_not_the_home_s_move_alone() -> None:
    from aisquare.cli.ui.update import UpdateScreen

    move = "~/.aisquare → ~/.rlx"
    assert not UpdateScreen(_plan("0.10.2", None, home_move=move), 0, HOTFIX).moves_home_only
    assert UpdateScreen(_plan(HOTFIX, None, home_move=move), 0, HOTFIX).moves_home_only


@pytest.mark.parametrize(
    ("version", "pauses"), [("0.10.2", False), (HOTFIX, True), ("0.10.3", True)]
)
def test_an_install_of_it_or_later_is_asked_for_the_move_that_pauses(
    version: str, pauses: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[bool] = []

    def mover(command: object, *, pauses: bool, **kwargs: object) -> object:
        asked.append(pauses)
        return None

    monkeypatch.setattr(lifecycle, "_run_the_mover", mover)
    lifecycle.move_home_in(Path("/new/bin/rlx"), version=version)
    assert asked == [pauses]
    assert lifecycle.FIRST_PAUSING_MOVE == HOTFIX


@pytest.mark.skipif(sys.platform == "win32", reason="install.sh is a POSIX script")
@pytest.mark.parametrize(
    ("lhs", "rhs", "older"),
    [("0.10.2", HOTFIX, True), (HOTFIX, "0.10.2", False), (HOTFIX, "0.10.3", True)],
)
def test_install_sh_takes_0_10_2_as_older_than_it(lhs: str, rhs: str, older: bool) -> None:
    from tests.test_install_script_functions import sh

    said = sh(f'if version_lt "{lhs}" "{rhs}"; then echo yes; else echo no; fi')
    assert said.stdout.strip() == ("yes" if older else "no"), said.stderr


def test_the_daily_ping_reports_it_as_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    from aisquare.core import version
    from aisquare.services import active_ping

    monkeypatch.setattr(version, "__version__", HOTFIX)
    assert active_ping._version() == HOTFIX
