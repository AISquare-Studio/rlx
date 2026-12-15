"""``aisquare upgrade`` and ``uninstall``: the CLI replacing or removing itself, out loud.

Rendering only — the decisions live in ``services.lifecycle`` and
``services.install_route``. Both commands keep ``fleet shutdown``'s contract:
the plan, then a question at a terminal; off a terminal a dry run unless
``--yes``; under ``--json`` without ``--yes`` the plan as one object and nothing
changed.
"""

from __future__ import annotations

import contextlib
import json
import math
import sys
import traceback
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, NoReturn

import typer

from aisquare.cli import envelope
from aisquare.cli import home as home_cli
from aisquare.cli.common import fail
from aisquare.core import agents as agent_core
from aisquare.core import paths, selfcli
from aisquare.core import program as prog
from aisquare.core.agent_adapters import default_adapter, get_adapter
from aisquare.core.agent_adapters.types import LastingInstall
from aisquare.core.console import stderr_console, stdout_console
from aisquare.core.state import get_state
from aisquare.core.version import __version__, release_name
from aisquare.services import install_route, upgrade_daemons
from aisquare.services import lifecycle as lifecycle_service
from aisquare.services import updates as updates_service


def _finite_minutes(value: float | None) -> float | None:
    """``--wait-runs``' check that its range cannot make: ``nan`` passes any comparison."""
    if value is not None and not math.isfinite(value):
        raise typer.BadParameter("takes a number of minutes")
    return value


def _stdin_is_a_terminal() -> bool:
    """Whether there is somebody to ask (indirection so tests can intercept).

    ``CliRunner`` replaces ``sys.stdin`` for an invocation, so the confirmation
    branch would otherwise be unreachable from a test — the reason
    ``cli/fleet.py`` has the same function.
    """
    return sys.stdin.isatty()


def _echo_json(payload: dict[str, Any]) -> None:
    typer.echo(json.dumps(payload, separators=(",", ":")))


def _say(line: str) -> None:
    stdout_console().print(line)


def _site_json(site: lifecycle_service.HookSite) -> dict[str, Any]:
    return {
        "config_dir": str(site.config_dir),
        "agent": site.agent,
        "programs": list(site.programs),
        "reason": site.reason,
    }


def _place(config_dir: Path, agent: str) -> str:
    """A hook site as the plan and the report name it: the default agent's directory as it
    is (Claude Code's), another agent's with that agent named (a Codex home)."""
    if agent == default_adapter().id:
        return str(config_dir)
    return f"{config_dir} ({lifecycle_service.agent_label(agent)})"


def _plan_json(plan: lifecycle_service.UpgradePlan) -> dict[str, Any]:
    return {
        "current": plan.current,
        "target": plan.target or "latest",
        "latest": plan.latest_version,
        "latest_error": plan.latest.error if plan.latest is not None else None,
        # Set when "latest" is the newest release under this uv cutoff, not PyPI's newest.
        "latest_cutoff": plan.latest.cutoff if plan.latest is not None else None,
        # Set when "latest" is the newest release for this Python, which a newer one needs not.
        "latest_python": plan.latest.for_python if plan.latest is not None else None,
        "update_available": plan.update_available,
        "route": plan.route.kind,
        "install": plan.route.describe(),
        "runnable": plan.runnable,
        "reason": plan.reason,
        "pin_unmet": plan.pin_unmet,
        "command": plan.command,
        "argv": list(plan.argv),
        "refresh_hooks": [str(site.config_dir) for site in plan.refresh],
        # The same sites, each with its agent: a Codex home's beside Claude Code's.
        "refresh": [
            {"config_dir": str(site.config_dir), "agent": site.agent} for site in plan.refresh
        ],
        # The settings files, among those sites, that switch every hook off.
        "hooks_off": [str(site.hooks_off) for site in plan.refresh if site.hooks_off is not None],
        "hooks_left": [_site_json(site) for site in plan.left],
        "live_agents": list(plan.live_agents),
        "fleet_error": plan.fleet_error,
        "remote": plan.remote,
        # The asq UIs live on this home: the upgrade refuses while one runs.
        "asqs": list(plan.asqs),
        # The `aisquare launch` sessions holding the install's files (Windows): the same.
        "launchers": list(plan.launchers),
        # Another program's rlx or relax the reinstall would replace: the same.
        "commands_taken": [str(path) for path in plan.commands_taken],
        # The roles a move back ignores the file-bound variables of, each with its keys.
        "env_files_dropped": list(plan.env_files_dropped),
        # The roles a move back launches with tools their safety list denies here.
        "tools_regained": list(plan.tools_regained),
        # The settings a move back reads from that release's defaults, not this one's.
        "config_defaults_lost": list(plan.config_defaults_lost),
        # The move of a home from before 0.10.2 to ~/.rlx the run makes (#31), and why not.
        "home_move": plan.home_move,
        "home_refusal": plan.home_refusal,
        "home_busy": list(plan.home_busy),
        # What the move cannot pause, for which it is refused (0.10.2.1).
        "home_blocked": plan.home_blocked,
        "home_warning": plan.home_warning,
        # The reinstall adds the tray extra this install lacks; with "update_available" false,
        # it reinstalls the release that runs for it (PL15).
        "adds_tray": plan.tray,
    }


def _tray_icon(plan: lifecycle_service.UpgradePlan) -> str:
    """The icon the ``tray`` extra shows on the plan's OS: the menu bar's, or the tray's."""
    return install_route.tray_icon(plan.route.facts.platform)


def _latest_line(plan: lifecycle_service.UpgradePlan) -> str:
    if plan.latest is None:
        return "latest: not asked"
    if plan.latest.version is None:
        return f"latest: unknown — {plan.latest.error}"
    available = plan.update_available
    if available is None:
        verdict = "cannot compare"
    elif available:
        verdict = "an update is available"
    elif install_route.same_version(plan.latest.version, plan.current):
        verdict = "you have it"
    else:
        # PyPI's newest is older than what runs (a release not yet published, a
        # pre-release): "you have it" said otherwise (sweep of #257).
        verdict = "yours is newer"
    held = "latest"
    if plan.latest.cutoff is not None:
        held = f"latest your uv cutoff allows ({plan.latest.cutoff})"
    if plan.latest.for_python is not None:
        held += f" for Python {plan.latest.for_python}"
    return f"{held}: {plan.latest.version} ({verdict})"


def _emit_check(plan: lifecycle_service.UpgradePlan) -> None:
    # 4.2: daemons, runs_in_flight, ptys; a frozen rlxd makes them unknown in seconds.
    found = upgrade_daemons.census(
        upgrade_daemons.find_rlxd(timeout=upgrade_daemons.CHECK_CALL_TIMEOUT_SECONDS)
    )
    behind = upgrade_daemons.rlxd_behind(found, plan.current)
    if get_state().json_output:
        envelope.emit(
            {**_plan_json(plan), **found.as_json(), "rlxd_version_mismatch": behind is not None},
            separators=(",", ":"),
        )
        return
    _say(f"{release_name(plan.current)} — {plan.route.describe()}")
    _say(_latest_line(plan))
    _daemon_lines(found)
    if behind is not None:
        _say(behind)
    if plan.home_move is not None:
        # The move is said with or without a newer release: on the release that runs,
        # `rlx upgrade` makes it (#31; the manager's #1937 (A) and #1985 (1)).
        _say(f"home: laid out before 0.10.2 — `{prog.word()} upgrade` moves it ({plan.home_move})")
        _pause_lines(plan)
    elif plan.home_refusal is not None:
        _say(f"home: laid out before 0.10.2, and cannot be moved as it stands: {plan.home_refusal}")
    # A release PyPI does not list may be on an index the command reads and this CLI does
    # not: PIP_INDEX_URL, pip.conf, pipx's default index, uv.toml, UV_INDEX_URL. Every
    # route's, a uv tool's too, whose receipt does not record an index set in uv's own
    # settings: "cannot install it" withheld a command that would have worked (reviews of
    # #257, round 20 for the uv tool).
    unlisted = plan.latest is not None and plan.latest.pin_unlisted
    index_only = f"({plan.pin_unmet}: the command finds it only on an index set up for it)"
    if plan.pin_unmet is not None and plan.reason == plan.pin_unmet:
        # Not "upgrade with" a pin uv refuses here (review of #257's fixes).
        _say(f"`{prog.word()} upgrade --version {plan.target}` cannot install it: {plan.pin_unmet}")
        return
    if plan.runnable:
        if plan.up_to_date:
            # Not "upgrade with: aisquare upgrade", which answers "nothing to do" (sweep of #257);
            # with a home to move, it does that (the line above).
            _say("nothing newer to install" if plan.home_move is not None else "nothing to upgrade")
            return
        if plan.target is None and plan.update_available is None:
            # Nothing to compare (an index of its own, PyPI out of reach): "upgrade with"
            # sent every run to a reinstall that changed nothing (review of #257).
            _say(
                f"can't tell whether anything is newer: `{prog.word()} upgrade` reinstalls the "
                "release uv picks for this install, which may be the one you have"
            )
            return
        if plan.tray_only:
            _say(
                f"{_tray_icon(plan)}: this install lacks rlx's tray extra — "
                f"`{prog.word()} upgrade` adds it to {plan.current}"
            )
            return
        pin = f" --version {plan.target}" if plan.target else ""
        _say(f"upgrade with: {prog.word()} upgrade{pin}")
        if unlisted:
            _say(index_only)
    else:
        checkout = plan.route.kind in (install_route.EDITABLE, install_route.LOCAL_SOURCE)
        if plan.up_to_date and (plan.target is not None or not checkout):
            # Nothing newer for that route to fetch either: "upgrade with: pipx upgrade
            # aisquare-cli" under "(you have it)" contradicted it (review of #257). A
            # checkout keeps its command: PyPI's number says nothing about its source. A pin
            # of the version that runs is that version on every route (a later review).
            _say("nothing to upgrade")
            return
        if plan.pin_refused:
            # Not "upgrade with" a command that installs another version (a later review).
            _say(plan.reason or "")
        else:
            _say(f"upgrade with: {plan.command}")
            _say(f"(`{prog.word()} upgrade` does not run it: {plan.reason})")
            if unlisted:
                _say(index_only)
                return
        if plan.pin_unmet is not None:
            _say(f"({plan.pin_unmet})")


def _daemon_lines(found: upgrade_daemons.Census) -> None:
    """``--check``'s daemons, runs in flight and live PTYs, for a person (4.2)."""
    if found.daemons:
        _say(f"daemons: {', '.join(daemon.label for daemon in found.daemons)}")
    if found.runs:
        _say(f"rlxd runs in flight: {len(found.runs)}")
    if found.ptys:
        _say(f"rlxd PTYs live: {len(found.ptys)} (restarting rlxd ends them)")
    if found.rlxd_error is not None:
        _say(f"rlxd's runs and PTYs are not known: {found.rlxd_error}")
    for pending in found.pending:
        _say(
            f"{pending['kind']} is started again once it has stopped: helper pid "
            f"{pending['helper_pid']}, waiting since {pending['since']} (log: {pending['log']})"
        )


def _emit_plan(plan: lifecycle_service.UpgradePlan) -> None:
    if get_state().json_output:
        _echo_json({"dry_run": True, **_plan_json(plan)})
        return
    where = plan.destination
    if plan.target is None and plan.latest is not None and plan.latest.version is not None:
        python = plan.latest.for_python
        if plan.latest.cutoff is not None:
            held = "the newest your uv cutoff allows"
        else:
            held = "latest on PyPI" if python is None else "the newest"
        where += f" ({held} for Python {python})" if python else f" ({held})"
    if plan.tray_only:
        _say(
            f"{release_name(plan.current)}: adds the {_tray_icon(plan)} (the tray extra), "
            "the release kept"
        )
    else:
        _say(f"{release_name(plan.current)} → {where}")
    if plan.target is None and plan.latest is not None and plan.latest.version is None:
        _say(
            f"  {plan.latest.error}; uv will install the release it picks for this "
            "install, which may be the one you have"
        )
    _say(f"  install: {plan.route.describe()}")
    _say(f"  runs:    {plan.command}")
    _home_plan_lines(plan)
    for site in plan.refresh:
        label = lifecycle_service.agent_label(site.agent)
        if site.hooks_off is None:
            _say(f"  then:    re-connects the {label} hooks in {site.config_dir}")
        else:
            setting = agent_core.HOOKS_OFF_SETTINGS.get(site.agent, f"{site.hooks_off}")
            _say(
                f"  then:    rewrites the {label} hooks in {site.config_dir} (switched off "
                f"there: {setting})"
            )
    for site in plan.left:
        _say(f"  leaves:  {site.config_dir} — {site.reason}")
    _fleet_lines(plan)
    if plan.asqs_refusal is not None:
        _say(f"✗ it will not run: {plan.asqs_refusal}")


def _home_plan_lines(plan: lifecycle_service.UpgradePlan) -> None:
    """The home's move in the plan (#31): made before the hooks, only while nothing runs."""
    if plan.home_move is not None and not plan.backwards:
        _say(f"  then:    moves the home: {plan.home_move}, pausing what runs on it")
        _pause_lines(plan)
    if plan.home_refusal is not None:
        _say(f"  leaves:  the home where it is — {plan.home_refusal}")


def _pause_lines(plan: lifecycle_service.UpgradePlan) -> None:
    """What the home's move pauses and resumes after it (0.10.2.1), and what it cannot."""
    for line in plan.home_busy:
        _say(f"  pauses:  {line}")
    if plan.home_blocked is not None:
        _say(f"  but it cannot pause this, and is refused: {plan.home_blocked}")


def _home_lines(home: lifecycle_service.HomeMove) -> None:
    """What the home's move did (#31), after the install's own line: what it paused and
    brought back among it (0.10.2.1)."""
    if home.moved:
        first, *rest = home.lines
        _say(f"✓ {first}")
        for line in rest:
            _say(f"· {line}")
    elif home.problem is not None:
        for line in home.resumed:
            _say(f"· {line}")
        if home.rolled_back:
            _say(f"✗ the home was not moved: {home.problem} — it is as it was")
        else:
            # Half moved, by the home's journal: never "not moved" (#75's MINOR C).
            again = f"{prog.word()} upgrade"
            _say(f"✗ the home's move is part-way: {home.problem} — run {again} again to finish it")


def _moving(line: str) -> None:
    """A step of the move, said as the detached mover makes it (0.10.2.1)."""
    _say(f"  … {line}")


def _home_json(home: lifecycle_service.HomeMove | None) -> dict[str, Any] | None:
    """``upgrade --json``'s ``home``: what the mover answered, and whether the home is as it
    was or its move part-way, both read from the home (its journal), never from the answer."""
    if home is None:
        return None
    stopped = home.problem is not None
    return {
        **(home.payload or {}),
        "moved": home.moved,
        "problem": home.problem,
        "rolled_back": home.rolled_back if stopped else None,
        "part_way": not home.rolled_back if stopped else None,
    }


def _fleet_lines(plan: lifecycle_service.UpgradePlan, *, one_click: bool = False) -> None:
    """The live fleet, a Remote on elsewhere, the role bindings a move back ignores, what it
    reads otherwise in config.toml and what it keeps and loses of the store, said before
    anything is installed: in the plan, and under --yes.

    Under ``--one-click`` the fleet and a Remote on elsewhere are said as facts, with no advice
    to stop, shut down or turn off anything: keeping the agents running is what asq's ⬆ update
    is for, and its dialog said so before the press (review of #301)."""
    if one_click:
        _one_click_lines(plan)
    elif plan.fleet_warning is not None:
        _say(f"⚠ {plan.fleet_warning}")
    elif plan.fleet_error is not None:
        _say(f"⚠ the fleet's agents could not be counted ({plan.fleet_error}); make sure none run")
    if plan.remote_warning is not None and not one_click:
        _say(f"⚠ {plan.remote_warning}")
    if plan.env_files_warning is not None:
        _say(f"⚠ {plan.env_files_warning}")
    if plan.tools_warning is not None:
        _say(f"⚠ {plan.tools_warning}")
    if plan.config_warning is not None:
        _say(f"⚠ {plan.config_warning}")
    if plan.store_warning is not None:
        _say(f"⚠ {plan.store_warning}")
    if plan.home_warning is not None:
        _say(f"⚠ {plan.home_warning}")


def _emit_report(report: lifecycle_service.UpgradeReport) -> None:
    plan = report.plan
    if get_state().json_output:
        _echo_json(
            {
                "dry_run": False,
                "upgraded": report.upgraded,
                "previous": plan.current,
                "version": report.version,
                "latest": plan.latest_version,
                "latest_cutoff": plan.latest.cutoff if plan.latest is not None else None,
                "latest_python": plan.latest.for_python if plan.latest is not None else None,
                "route": plan.route.kind,
                "command": plan.command,
                "hooks": [
                    {
                        "config_dir": str(hook.config_dir),
                        "agent": hook.agent,
                        "refreshed": hook.ok,
                        "error": hook.error,
                        "hooks_off": None if hook.hooks_off is None else str(hook.hooks_off),
                        # Rewritten into a definition the agent asks to be reviewed (/hooks).
                        "review": hook.review,
                    }
                    for hook in report.hooks
                ],
                "hooks_left": [_site_json(site) for site in plan.left],
                "live_agents": list(plan.live_agents),
                "remote": plan.remote,
                "env_files_dropped": list(plan.env_files_dropped),
                "tools_regained": list(plan.tools_regained),
                "config_defaults_lost": list(plan.config_defaults_lost),
                "notes": list(report.notes),
                "home": _home_json(report.home),
                # The run was to add the tray extra the install lacked, and why it did not
                # when it did not, the home moved all the same (PL15; review of #748, NIT 7).
                "adds_tray": plan.tray,
                "tray_problem": report.tray_problem,
            }
        )
        return
    same = report.version is not None and install_route.same_version(report.version, plan.current)
    if report.tray_problem is not None:
        pass  # the add that failed is said once, after the move (_the_tray_not_added)
    elif same and plan.tray_only:
        # The one line that says what the run was for: the receipt now records the extra
        # (lifecycle._verify), and the rlx service, restarted, shows the icon (PL15).
        _say(
            f"✓ the {_tray_icon(plan)} was added to {release_name(report.version)} (the tray extra)"
        )
    elif same:
        # Only reachable when PyPI was not asked or could not answer, or when the receipt uv
        # wrote records a setting that can hold releases back: otherwise an unchanged
        # version is a failure (lifecycle._verify). Which setting did, it does not guess.
        _say(f"✓ {release_name(report.version)} is the release uv picks for this install")
    else:
        _say(f"✓ {release_name(report.version)} (was {plan.current}) — checked in a new process")
    if report.home is not None:
        _home_lines(report.home)
    for hook in report.hooks:
        where = _place(hook.config_dir, hook.agent)
        if hook.ok and hook.hooks_off is not None:
            # Not ✓ "re-connected": `agents connect` and init say the same of such a site.
            # As the doctor says it: its dedicated row names Claude Code's key alone.
            dedicated = get_adapter(hook.agent).capabilities.own_doctor_check
            setting = (
                '"disableAllHooks"'
                if dedicated
                else agent_core.HOOKS_OFF_SETTINGS.get(hook.agent, "the setting")
            )
            turn_on = f"remove {setting} from {hook.hooks_off} to turn them on"
            _say(f"· hooks rewritten in {where}, but switched off: {turn_on}")
        elif hook.ok and hook.review:
            # Codex runs a changed definition only once it is trusted again: not a ✓ alone.
            label = lifecycle_service.agent_label(hook.agent)
            _say(
                f"✓ hooks re-connected in {where} — {label} asks to review them again: "
                f"open /hooks in {label} and trust them"
            )
        elif hook.ok:
            _say(f"✓ hooks re-connected in {where}")
        else:
            remedy = install_route.command_line(
                [
                    prog.word(),
                    *lifecycle_service.refresh_hooks_argv(hook.agent),
                    "--config-dir",
                    str(hook.config_dir),
                ]
            )
            # A move back is done whatever a hook says: a warning, with the command, never
            # the exit 1 a move forward's failed hook gives (#105's reopen 2).
            mark = "·" if plan.backwards else "✗"
            _say(f"{mark} hooks in {where} were not re-connected ({hook.error}) — run: {remedy}")
    for site in plan.left:
        _say(f"· {_place(site.config_dir, site.agent)} left as it is: {site.reason}")
    for note in report.notes:
        _say(f"· {note}")


def _the_tray_not_added(
    report: lifecycle_service.UpgradeReport, *, yes: bool, one_click: bool
) -> NoReturn:
    """A tray-only run whose add failed, uv's exit or a receipt without the extra, and whose home
    moved all the same with the release kept (``lifecycle._moves_the_home_anyway``; review of
    #748, MAJOR 2). The move is said as any move is, and the add once, in plain words, last.
    Exit 1: what the run was for did not happen, and a one-click run waits for Enter so it is
    read; where its home moved, it then opens asq as the move alone does (:class:`_ExitOne`). A
    home still where it was after it is remembered, so the next run moves it without
    reinstalling first (``lifecycle.record_tray_not_added``)."""
    plan = report.plan
    moved = report.home is not None and report.home.moved
    if not moved:
        lifecycle_service.record_tray_not_added(plan.current)
    _emit_report(report)
    if not get_state().json_output:
        _say(
            f"✗ the {_tray_icon(plan)} was not added: {report.tray_problem} (its output is "
            f"above). {release_name(report.version)} runs as it did. Run it again by hand: "
            f"{plan.command}"
        )
        if moved and not one_click:
            _offer_the_cache(yes=yes)
    if _home_not_moved(report.home):
        raise _HomeNotMoved()
    raise _TrayNotAdded(moved_home=moved)


def _move_the_home(
    plan: lifecycle_service.UpgradePlan,
    *,
    yes: bool,
    dry_run: bool,
    reopen: bool,
    one_click: bool,
    started: datetime | None,
) -> None:
    """``rlx upgrade`` with a home from before 0.10.2 to move and nothing to install (#31): the
    release is the latest, or rlx does not upgrade this install itself (Homebrew, pipx): the
    release that moves homes was installed by one that did not (0.10.1's upgrade knows no
    move), so its own upgrade makes the move. Asked first at a terminal, as an install is;
    off one, a dry run unless ``--yes``. After it, at a terminal, the cache is offered."""
    json_output = get_state().json_output
    where = (
        f"{release_name(plan.current)} is up to date"
        if plan.runnable
        else f"rlx does not upgrade this install itself ({plan.reason})"
    )
    planned = dry_run or (not yes and (json_output or not _stdin_is_a_terminal()))
    if planned:
        if json_output:
            _echo_json({"dry_run": True, "upgraded": False, "up_to_date": True, **_plan_json(plan)})
            return
        _say(f"{where}; its home would move: {plan.home_move}")
        _pause_lines(plan)
        if not dry_run:
            _say(
                "dry run: nothing moved — rlx pauses what runs on the home for the move and "
                "asks first: run it again at a terminal, or with --yes"
            )
        return
    if not yes:
        # One question, after the list of what pauses (0.10.2.1): asq's ⬆ dialog asked it
        # already, and `--one-click` comes with --yes.
        _say(f"{where}. rlx moves its home: {plan.home_move}")
        _pause_lines(plan)
        question = (
            home_cli.PAUSE_QUESTION if plan.home_busy else f"Move its home, {plan.home_move}?"
        )
        if not typer.confirm(question, default=False):
            _say("nothing changed")
            _reopen(reopen, one_click=one_click, started=started)
            return
    if not json_output:
        _say(f"moving the home ({plan.home_move}): pausing what runs on it first")
    home = lifecycle_service.move_home_here(progress=None if json_output else _moving)
    if json_output:
        _echo_json(
            {
                "dry_run": False,
                "upgraded": False,
                "up_to_date": True,
                "previous": plan.current,
                "version": plan.current,
                "home": _home_json(home),
            }
        )
    else:
        _say(where)
        _home_lines(home)
        if home.moved and not one_click:
            _offer_the_cache(yes=yes)
        if not plan.runnable and plan.command:
            _say(f"· upgrade this install with: {plan.command}")
    if _home_not_moved(home):
        raise _HomeNotMoved()
    _reopen(reopen, one_click=one_click, installed=True, started=started, moved_home=True)


def _offer_the_cache(*, yes: bool) -> None:
    """The home's cache, regenerable, moved with it: at a terminal, asked whether to drop it
    instead (the owner's brief, must-handle 5); off one, or under ``--yes``, said how."""
    from aisquare.services import home_migration

    size = home_migration.cache_size()
    if size <= 0:
        return
    shown = home_migration.shown_size(size)
    if yes or not _stdin_is_a_terminal():
        _say(
            f"· its cache ({shown}, regenerable) moved with it: "
            f"`{prog.word()} move-home --drop-cache` drops it while nothing runs on the home"
        )
        return
    if typer.confirm(f"Drop its cache ({shown})? rlx makes it again as it needs it", default=False):
        try:
            home_migration.drop_cache()
        except home_migration.MigrationRefused as exc:
            named = "; ".join(exc.running)
            _say(f"✗ the cache was not dropped: {exc.reason}" + (f": {named}" if named else ""))
            return
        _say(f"✓ the cache was dropped ({shown})")


def _by_hand(version: str | None) -> str:
    """The command a person runs instead of ``--one-click``: asq's own flag is never told."""
    return install_route.command_line(
        [prog.word(), "upgrade", *(["--version", version] if version else [])]
    )


class _ExitOne(typer.Exit):
    """Exit 1, and whether the run moved the home before it ended (``moved_home``): a one-click
    run that did then reads its lines and drops the press, as the move alone does
    (:func:`_reopen`; the tester of #748, MAJOR 1)."""

    def __init__(self, *, moved_home: bool = False) -> None:
        super().__init__(1)
        self.moved_home = moved_home


class _TrayNotAdded(_ExitOne):
    """Exit 1 after a tray-only run whose add failed, the release kept
    (:func:`_the_tray_not_added`): nothing was installed, and its home may have moved all the
    same."""


class _HooksFailed(_ExitOne):
    """Exit 1 after an install that worked, whose hooks then failed to re-connect: the update is
    done, which a reopen that cannot start says (review of #301, n5)."""


class _HomeNotMoved(_HooksFailed):
    """Exit 1 after an install that worked (or none was needed), whose move of an old home was
    refused or stopped (#31): the release is in place, the home as the report says."""


def _home_not_moved(home: lifecycle_service.HomeMove | None) -> bool:
    return home is not None and not home.moved and home.problem is not None


#: What ``upgrade --one-click`` opens asq as: the asq that reattaches the agents the press
#: recorded (``services.updates``), and says how that went.
ONE_CLICK_REOPEN = ("ui", "--after-update")


def _one_click_lines(plan: lifecycle_service.UpgradePlan) -> None:
    """The fleet and a Remote on elsewhere, as ``--one-click`` says them: facts only."""
    if plan.live_agents:
        count = len(plan.live_agents)
        keeps = f"{count} agent{'s keep' if count != 1 else ' keeps'} running"
        fires = "they fire" if count != 1 else "it fires"
        _say(f"· {keeps}; a hook {fires} during the install is lost")
    elif plan.fleet_error is not None:
        _say(
            f"· the fleet's agents could not be counted ({plan.fleet_error}); whatever runs "
            "keeps running"
        )
    if plan.remote is not None:
        _say(
            f"· Remote is on ({plan.remote}): it can fail while the install is replaced, and "
            f"runs {plan.current} until it is started again"
        )


def _reopen(
    reopen: bool,
    *,
    one_click: bool = False,
    failed: bool = False,
    installed: bool = False,
    started: datetime | None = None,
    moved_home: bool = False,
) -> None:
    """Hand the terminal back to asq (``--reopen``: what asq's Update and Uninstall run).

    ``moved_home``: the run moved the home (0.10.2.1): the move alone, or after an upgrade's
    install, a newer release or the tray's add (PL15), whether what it was for worked or not.
    The move paused every agent and resumed each under its own name, so the press's record of
    the agents (``updates``) names rows that are history: it is dropped, and asq opens as
    itself once its lines are read (the tester of #748, MAJOR 1: a one-click add then move
    reopened at once over them, and reattached the press).

    Only at a terminal, never under ``--json``, and only where the caller says
    nothing failed or was removed. It waits for Enter first: asq opens on the
    alternate screen, and the lines above (the answer, a site left as it was,
    the notes) would vanish unread. Ctrl-C or a closed stdin stays here. The asq
    that opens is a new process of THIS install, so after an upgrade it is the
    version just installed.

    ``one_click`` is asq's ⬆ *Restart & update* (``--one-click``): asq opens at once, as
    :data:`ONE_CLICK_REOPEN`, its toast the account of the run. Only a run that ``failed``
    waits for Enter, so the failure is read first, and it opens asq all the same: the
    version that was installed, whose agents were never touched. ``installed`` is a run that
    installed the new release, which a reopen that cannot start then says. A one-click run
    that stays in the shell drops the press's record (:func:`_drop_press`); one that reopens
    renews it, as the run that began at ``started`` (:func:`_renew_press`).
    """
    if not reopen or get_state().json_output or not _stdin_is_a_terminal():
        return
    if one_click and moved_home:
        try:
            input("Press Enter to go back to rlx ")
        except (EOFError, KeyboardInterrupt):
            _drop_press()
            return
        _drop_press()
        try:
            selfcli.exec_self(["ui"])
        except OSError as exc:
            stderr_console().print(
                f"✗ the home moved, but rlx could not be opened again ({exc}). "
                f"Type `{prog.word()}` to open it.",
                markup=False,
            )
        return
    if not one_click or failed:
        try:
            input("Press Enter to go back to rlx ")
        except (EOFError, KeyboardInterrupt):
            if one_click:
                _drop_press()
            return
    if one_click:
        _reopen_after_one_click(failed=failed, installed=installed, started=started)
    else:
        selfcli.exec_self(["ui"])


def _reopen_after_one_click(*, failed: bool, installed: bool, started: datetime | None) -> None:
    """Open asq again as :data:`ONE_CLICK_REOPEN`. A reopen that cannot start says so as itself:
    after a run that installed the update is done and only the reopen failed, which an error
    raised from here reported as the upgrade's own; after one with nothing newer to install,
    nothing was (review of #301)."""
    if started is not None:
        _renew_press(started)
    try:
        selfcli.exec_self(list(ONE_CLICK_REOPEN))
    except OSError as exc:
        _drop_press()
        if installed:
            said = "the update is done, but rlx could not be opened again"
        elif failed:
            said = "rlx could not be opened again"
        else:
            said = "nothing was installed, and rlx could not be opened again"
        stderr_console().print(
            f"✗ {said} ({exc}). Type `{prog.word()}` to open it.",
            markup=False,
        )


def _drop_press() -> None:
    """Forget the record *Restart & update* wrote (``updates.forget_press``): the asq it was
    for did not open, and a ``ui --after-update`` typed later must restart nothing from it
    (tester's review of #301). A store that will not take it leaves a record that
    :data:`~aisquare.services.updates.PRESS_KEEPS` ages out."""
    try:
        updates_service.forget_press()
    except Exception:
        return


def _renew_press(started: datetime) -> None:
    """Start the press's ten minutes again as the run hands over to the reopen
    (``updates.renew_press``): a failed run's "Press Enter" can be read for longer, and the
    reopen then said nothing of the agents (review of #301, N3). A store that will not take
    it leaves the press's own time."""
    try:
        updates_service.renew_press(started)
    except Exception:
        return


def _fallback(plan: lifecycle_service.UpgradePlan) -> str:
    return (
        f"Run it again by hand: {plan.command} — or reinstall from nothing: "
        f"{install_route.INSTALLER_ONE_LINER}"
    )


@envelope.versioned_command(when=lambda params: bool(params.get("check")))
def upgrade(
    check: Annotated[
        bool,
        typer.Option(
            "--check",
            help="Only report this version, the latest one and how this install upgrades.",
        ),
    ] = False,
    version: Annotated[
        str | None,
        typer.Option(
            "--version",
            metavar="V",
            help="Install version V instead of the latest (an older V moves back to it).",
        ),
    ] = None,
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="Upgrade without asking; required off a terminal.")
    ] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Show what would run, and run nothing.")
    ] = False,
    reopen: Annotated[
        bool,
        typer.Option(
            "--reopen",
            hidden=True,
            help="Open rlx again afterwards, unless something failed (rlx's Update button).",
        ),
    ] = False,
    one_click: Annotated[
        bool,
        typer.Option(
            "--one-click",
            hidden=True,
            help="Upgrade without asking and open rlx again at once, after Enter when "
            "something failed (rlx's ⬆ Restart & update).",
        ),
    ] = False,
    restart_daemons: Annotated[
        bool,
        typer.Option(
            "--restart-daemons",
            help="Stop rlx's daemons (rlxd, watch, serve) before the upgrade, and start them "
            "again on the new release after it. Windows needs it while any runs.",
        ),
    ] = False,
    end_ptys: Annotated[
        bool,
        typer.Option(
            "--end-ptys", help="With --restart-daemons, end rlxd's live PTYs instead of refusing."
        ),
    ] = False,
    wait_runs: Annotated[
        float | None,
        typer.Option(
            "--wait-runs",
            metavar="MINUTES",
            min=0,
            max=upgrade_daemons.WAIT_RUNS_MAX_MINUTES,
            callback=_finite_minutes,
            help="Wait up to MINUTES for rlxd's runs in flight to end, instead of refusing.",
        ),
    ] = None,
    json_lines: Annotated[
        bool,
        typer.Option(
            "--json-lines",
            help="Say each step as a JSON line on stdout (upgrade.step, then upgrade.done or "
            "upgrade.error). Needs --yes.",
        ),
    ] = False,
) -> None:
    """Upgrade rlx in place, then re-connect its Claude Code and Codex hooks.

    Runs only for a uv tool install, which is what the one-line installer makes:
    it reinstalls with `uv tool install --force`, keeping the extras, the
    `--with` packages and the Python the install already has, checks the new
    version in a new process, and re-connects the hooks in every Claude Code
    directory and Codex home this machine connected, and in its Codex account
    homes. It records Codex's trust of the hooks it rewrites, where Codex keeps
    a review's yes: Codex asks for them to be reviewed again in its /hooks menu
    only where that record could not be made, which the report says. Any other
    install is told the command that upgrades it, where one can, and exits 1;
    asking for the version that already runs is nothing to do on every install.
    With nothing newer, an install from PyPI that lacks the tray extra (macOS,
    and Linux outside WSL) is reinstalled at the version that runs, with it.
    Asks first at a terminal; off a terminal it is a dry run unless --yes.
    """
    if end_ptys and not restart_daemons:
        raise typer.BadParameter(
            "--end-ptys ends rlxd's PTYs for --restart-daemons, and does nothing without it"
        )
    daemons = upgrade_daemons.Options(
        restart_daemons=restart_daemons, end_ptys=end_ptys, wait_runs=wait_runs
    )
    if json_lines:
        if not yes or check or dry_run or one_click or reopen:
            raise typer.BadParameter(
                "--json-lines runs the upgrade, so it needs --yes, and takes no --check, "
                "--dry-run or --one-click"
            )
        raise typer.Exit(_upgrade_json_lines(version, daemons))
    if not one_click:
        _upgrade(
            check=check, version=version, yes=yes, dry_run=dry_run, reopen=reopen, daemons=daemons
        )
        return
    # Every way the run can end goes back to asq: a failure the command reports, a Ctrl-C in
    # uv's run and an error nobody expected alike, said first and read before Enter. Left
    # to the exception, the last two ended in a shell with no asq (review of #301, m2).
    started = datetime.now(UTC)  # the press hands over at once: a record fresh now is ours
    try:
        _upgrade(
            check=False,
            version=version,
            yes=True,
            dry_run=False,
            reopen=True,
            one_click=True,
            started=started,
            daemons=daemons,
        )
    except typer.Exit as exc:
        if exc.exit_code:
            installed = isinstance(exc, _HooksFailed)
            moved_home = isinstance(exc, _ExitOne) and exc.moved_home
            _reopen(
                True,
                one_click=True,
                failed=True,
                installed=installed,
                started=started,
                moved_home=moved_home,
            )
        raise
    except KeyboardInterrupt:
        stderr_console().print(
            f"✗ the upgrade was interrupted. Run it again by hand: {_by_hand(version)}",
            markup=False,
        )
        _reopen(True, one_click=True, failed=True, started=started)
        raise
    except Exception as exc:
        stderr_console().print(traceback.format_exc().rstrip(), markup=False, highlight=False)
        stderr_console().print(
            f"✗ the upgrade stopped on an error: {type(exc).__name__}: {exc}. Run it again "
            f"by hand: {_by_hand(version)}",
            markup=False,
        )
        _reopen(True, one_click=True, failed=True, started=started)
        raise


def _upgrade(
    *,
    check: bool,
    version: str | None,
    yes: bool,
    dry_run: bool,
    reopen: bool,
    one_click: bool = False,
    started: datetime | None = None,
    daemons: upgrade_daemons.Options | None = None,
) -> None:
    """:func:`upgrade`, its flags read. ``one_click`` reopens asq at once on success, as the
    run that began at ``started``."""
    json_output = get_state().json_output
    try:
        plan = lifecycle_service.upgrade_plan(version, check=check)
        plan, wheel = upgrade_daemons.with_package(
            plan, lifecycle_service, pinned=version is not None
        )
    except lifecycle_service.InvalidVersion as exc:
        fail(
            # The release that runs: it exists, so a copied example asks uv for nothing
            # no index has, and it follows every version bump (sweep of #257).
            f"--version takes a version such as {__version__}, not {str(exc)!r}",
            error="invalid_version",
        )
    except upgrade_daemons.Refused as refused:
        fail(refused.message, error=refused.code, detail=refused.detail)
    if wheel is not None:  # CI's second build, as install.sh says it
        stderr_console().print(
            f"· installing from {wheel} ({upgrade_daemons.PACKAGE_ENV})",
            markup=False,
            highlight=False,
        )
    if check:
        _emit_check(plan)
        return
    options = daemons or upgrade_daemons.Options()
    windows = plan.route.facts.platform == "win32"
    if not plan.runnable and plan.home_move is not None and not plan.backwards:
        # rlx installs nothing here, but the home's move is its own, on any install (#31): it is
        # made, and the way this install upgrades is said after (the reviewer's m6).
        _move_the_home(
            plan, yes=yes, dry_run=dry_run, reopen=reopen, one_click=one_click, started=started
        )
        return
    if not plan.runnable and not (plan.target is not None and plan.up_to_date):
        # The command goes in the MESSAGE: `fail` shows a human nothing else; there is none
        # for a pin the route cannot pick (a later review of #257).
        command = f" Upgrade it with: {plan.command}" if plan.argv else ""
        # A reinstall run by hand beside a launcher that waits fails on files in use
        # (Windows'): which to end first (review r40 of #113, finding 7).
        held = lifecycle_service.launchers_refusal("upgrade", plan.launchers, again="run it")
        command += f" {held}" if held else ""
        # That command too would replace another program's rlx or relax without a word.
        taken = lifecycle_service.taken_refusal("upgrade", plan.commands_taken, again="run it")
        command += f" {taken}" if taken else ""
        # 4.2: on Windows the daemons that hold rlx's files too are named, with the command.
        on_windows = (
            upgrade_daemons.windows_refusal(options, plan.command or None) if windows else None
        )
        if on_windows is not None:
            fail(
                on_windows.message,
                error=on_windows.code,
                hint=plan.command or None,
                detail=on_windows.detail,
            )
        fail(
            f"rlx does not upgrade this install itself ({plan.reason}).{command}",
            error="upgrade_unsupported_route",
            hint=plan.command or None,
            detail=plan.route.describe(),
        )
    if plan.up_to_date and plan.home_move is not None:
        _move_the_home(
            plan, yes=yes, dry_run=dry_run, reopen=reopen, one_click=one_click, started=started
        )
        return
    if plan.up_to_date:
        if json_output:
            # Without --yes, or with --dry-run, this is the plan, as when something is newer:
            # it said "dry_run": false, so a plan read as a run (sweep of #257).
            planned = dry_run or not yes
            _echo_json(
                {"dry_run": planned, "upgraded": False, "up_to_date": True, **_plan_json(plan)}
            )
        elif plan.target is not None:
            _say(f"{release_name(plan.current)} is already the version asked for — nothing to do")
        elif plan.latest is not None and plan.latest.cutoff is not None:
            python = plan.latest.for_python
            held = f" for Python {python}" if python else ""
            _say(
                f"{release_name(plan.current)} is up to date ({plan.latest_version} is the newest "
                f"release your uv cutoff allows{held}: {plan.latest.cutoff}) — nothing to do"
            )
        elif plan.latest is not None and plan.latest.for_python is not None:
            _say(
                f"{release_name(plan.current)} is up to date (PyPI's latest is "
                f"{plan.latest.passed_over}; {plan.latest_version} is the newest for Python "
                f"{plan.latest.for_python}) — nothing to do"
            )
        else:
            _say(
                f"{release_name(plan.current)} is up to date (PyPI's latest is "
                f"{plan.latest_version}) — nothing to do"
            )
        behind = upgrade_daemons.rlxd_lags(plan.current)
        if behind is not None:  # after a swap that failed, rlx is new and rlxd is not
            stderr_console().print(f"! {behind}", markup=False, highlight=False)
        _reopen(reopen, one_click=one_click, started=started)
        return
    if plan.asqs_refusal is not None and yes and not dry_run:
        # Refused, not warned of as the fleet and a Remote are (#17): left running, an asq
        # runs the old release over the new one's files, two releases on one home.
        fail(
            plan.asqs_refusal,
            error=(
                "asq_running"
                if plan.asqs
                else "launcher_running"
                if plan.launchers
                else "command_taken"
            ),
            detail=", ".join((*plan.asqs, *plan.launchers, *map(str, plan.commands_taken))),
        )
    if dry_run or not yes:
        _emit_plan(plan)
        if dry_run or json_output:
            return
        if plan.asqs_refusal is not None:
            # The plan just said why (#17), as uninstall's refusal is said: no question whose
            # yes is refused, and off a terminal no "re-run with --yes" into the refusal.
            _reopen(reopen)
            raise typer.Exit(1)
        if not _stdin_is_a_terminal():
            _say("dry run: nothing installed — re-run with --yes to upgrade")
            return
        running = len(plan.live_agents)
        busy = [f"{running} fleet agent{'s run' if running != 1 else ' runs'}"] if running else []
        if plan.remote is not None:
            busy.append("Remote is on")
        during = f" while {' and '.join(busy)}" if busy else ""
        move = (
            f"Move {release_name(plan.current)} back to {plan.destination}"
            if plan.backwards
            else f"Add the {_tray_icon(plan)} to {release_name(plan.current)}"
            if plan.tray_only
            else f"Upgrade {release_name(plan.current)} → {plan.destination}"
        )
        if not typer.confirm(f"{move}{during}?", default=False):
            _say("nothing changed")
            _reopen(reopen, one_click=one_click, started=started)
            return
    elif not json_output:
        _fleet_lines(plan, one_click=one_click)  # --yes skips the plan, not what it costs the fleet
        move = (
            f"moving {release_name(plan.current)} back to {plan.destination}"
            if plan.backwards
            else f"adding the {_tray_icon(plan)} to {release_name(plan.current)}"
            if plan.tray_only
            else f"upgrading {release_name(plan.current)} → {plan.destination}"
        )
        _say(f"{move}: {plan.command}")
    # The daemons are counted, refused and waited for only now, for an upgrade that runs
    # (4.2; review M6: after the route, up-to-date, asq and confirm checks).
    around = _daemons_around(plan, options, windows=windows)
    try:
        # Whatever ends it from here, Ctrl-C and SIGTERM included, what was stopped starts
        # again (review M2): the guard holds the stop, the install and the restart.
        with upgrade_daemons.guard_daemons(around, sigterm=options.restart_daemons):
            report = lifecycle_service.upgrade(
                plan,
                to_stderr=json_output,
                progress=None if json_output else _moving,
                around=around,
            )
            if report.tray_problem is not None:
                # Only the tray's add failed, and the home moved all the same: what was
                # stopped starts again first, so nothing waits on the cache's question.
                around.finish(report.hooks)
                _the_tray_not_added(report, yes=yes, one_click=one_click)
            if not report.installed:
                # A run uv could not resolve (a cutoff in its settings that excludes even the
                # release that runs) leaves that release in place. The one-liner's own upgrade
                # asks uv for @latest, which under the same cutoff moves the install BACK
                # (sweep of #257).
                kept = report.version is not None and install_route.same_version(
                    report.version, plan.current
                )
                then = (
                    f"{release_name(plan.current)} is still installed. Run it again by hand: "
                    f"{plan.command}"
                    if kept
                    else _fallback(plan)
                )
                failed = (
                    f"the {_tray_icon(plan)} was not added"
                    if plan.tray_only
                    else "the upgrade failed"
                )
                fail(
                    f"{failed}: {report.problem} (its output is above). {then}",
                    error="upgrade_failed",
                    hint=plan.command,
                    detail=report.problem,
                )
            if not report.upgraded:
                unconfirmed = "the upgrade could not be confirmed"
                then = _fallback(plan)
                if plan.tray_only and report.version is not None:
                    # The release that runs answered from the install in place: it works as it
                    # did, and needs no reinstall from nothing (PL15).
                    unconfirmed = f"the {_tray_icon(plan)} was not added"
                    then = (
                        f"{release_name(report.version)} is still installed. Run it again by "
                        f"hand: {plan.command}"
                    )
                fail(
                    f"{unconfirmed}: {report.problem}. {then}",
                    error="upgrade_not_confirmed",
                    hint=plan.command,
                    detail=report.problem,
                )
            _emit_report(report)
            around.finish(report.hooks)  # the daemons stopped start again (4.2)
    except lifecycle_service.UpgradeRefused as refused:
        # Refused at the last moment, before uv ran: the rlx service would not stop (#32).
        # What the daemons' part stopped runs again (guard_daemons).
        _reopen(reopen)
        fail(refused.reason, error="service_running", detail=refused.reason)
    except upgrade_daemons.Refused as stopped:  # a daemon would not stop: nothing installed
        _reopen(reopen)
        fail(stopped.message, error=stopped.code, detail=stopped.detail)
    except upgrade_daemons.Interrupted:
        # What the guard brought back, as it is: rlxd held for a move that goes on is said
        # held (#75's MINOR B). rlx.app ends an upgrade this way.
        _reopen(reopen)
        fail(f"the upgrade was ended (SIGTERM); {around.said_once_ended()}", error="interrupted")
    moved = report.home is not None and report.home.moved
    if moved and not json_output and not one_click:
        _offer_the_cache(yes=yes)  # the daemons run again: nothing waits on the question
    if around.failure is not None:
        failure = around.failure
        fail(failure.message, error=failure.code, detail=failure.detail)
    if any(not hook.ok for hook in report.hooks) and not plan.backwards:
        raise _HooksFailed(moved_home=moved)
    if _home_not_moved(report.home):
        raise _HomeNotMoved()
    # An upgrade that moved the home (a newer release's, or the tray's add on a jump from 0.10.1)
    # reopens as the move alone does: its lines read first, the press dropped.
    _reopen(reopen, one_click=one_click, installed=True, started=started, moved_home=moved)


def _daemons_around(
    plan: lifecycle_service.UpgradePlan, options: upgrade_daemons.Options, *, windows: bool
) -> upgrade_daemons.Around:
    """The daemons' part of an upgrade about to run (4.2), after every other check and the
    question: counted, refused as 7.8's check step says (``daemon_running``, ``ptys_live``,
    ``runs_in_flight``; ``network`` before a restart), after ``--wait-runs``; the
    mixed-releases warning said."""
    events = upgrade_daemons.Events(json_lines=False)
    try:
        offline = upgrade_daemons.network_refusal(plan) if options.restart_daemons else None
        if offline is not None:
            raise offline
        around = upgrade_daemons.prepare(plan, options, events, windows=windows)
    except upgrade_daemons.Refused as refused:
        fail(refused.message, error=refused.code, detail=refused.detail)
    if around.mixed is not None:
        stderr_console().print(f"! {around.mixed}", markup=False, highlight=False)
    return around


def _upgrade_json_lines(version: str | None, options: upgrade_daemons.Options) -> int:
    """``upgrade --yes --json-lines`` (7.8): the upgrade, each step said as a JSON line on
    stdout and nothing else there (the installer's output and every line for a person go to
    stderr); its exit code. Refusals come first, in the check step. Whatever ends it, it
    ends with ``upgrade.done`` or ``upgrade.error``: SIGTERM and Ctrl-C as ``interrupted``,
    anything unexpected as ``internal``, after what was stopped started again."""
    events = upgrade_daemons.Events(json_lines=True, out=sys.stdout)
    events.step("check", "started")
    ran: list[upgrade_daemons.Around] = []
    with upgrade_daemons.terminating():
        try:
            with contextlib.redirect_stdout(sys.stderr):
                plan, wheel = _json_lines_plan(version)
                report, around = _json_lines_run(plan, options, events, wheel, ran)
        except upgrade_daemons.Refused as refused:
            return _json_lines_error(events, refused)
        except (KeyboardInterrupt, upgrade_daemons.Interrupted) as exc:
            said = "SIGTERM" if isinstance(exc, upgrade_daemons.Interrupted) else "Ctrl-C"
            # What the guard brought back, as it is (#75's MINOR B), rlxd held for the move.
            became = ran[0].said_once_ended() if ran else "it had stopped no daemon"
            return _json_lines_error(
                events,
                upgrade_daemons.Refused("interrupted", f"the upgrade was ended ({said}); {became}"),
            )
        except Exception as exc:
            traceback.print_exc(file=sys.stderr)
            return _json_lines_error(
                events,
                upgrade_daemons.Refused(
                    "internal",
                    f"the upgrade stopped on an error: {type(exc).__name__}: {exc}",
                    type(exc).__name__,
                ),
            )
    current = plan.current
    if around is None:  # nothing newer: nothing to do
        events.done(current, current, [])
        return 0
    if report is not None and report.hooks and not report.plan.backwards:
        failed = [str(hook.config_dir) for hook in report.hooks if not hook.ok]
        if failed and around.failure is None:
            around.failure = upgrade_daemons.Refused(
                "hooks_not_refreshed",
                f"rlx is upgraded, but its hooks were not re-connected in: {', '.join(failed)}",
                ", ".join(failed),
            )
    ended = upgrade_daemons.done_or_error(around, report, events, from_version=current)
    return 0 if ended is None else 1


def _json_lines_error(events: upgrade_daemons.Events, refused: upgrade_daemons.Refused) -> int:
    """The end of a ``--json-lines`` upgrade that failed: the step still open, then the
    error; exit 1."""
    events.end_open_step(refused.code)
    events.error(refused)
    return 1


def _json_lines_plan(
    version: str | None,
) -> tuple[lifecycle_service.UpgradePlan, Path | None]:
    """The plan :func:`_upgrade_json_lines` runs, :data:`upgrade_daemons.PACKAGE_ENV`'s wheel
    in it when set, and that wheel. :class:`upgrade_daemons.Refused` for a version or a
    package it can't take."""
    try:
        plan = lifecycle_service.upgrade_plan(version)
    except lifecycle_service.InvalidVersion as exc:
        raise upgrade_daemons.Refused(
            "invalid_version", f"--version takes a version such as {__version__}, not {exc}"
        ) from exc
    return upgrade_daemons.with_package(plan, lifecycle_service, pinned=version is not None)


def _json_lines_run(
    plan: lifecycle_service.UpgradePlan,
    options: upgrade_daemons.Options,
    events: upgrade_daemons.Events,
    wheel: Path | None,
    ran: list[upgrade_daemons.Around],
) -> tuple[lifecycle_service.UpgradeReport | None, upgrade_daemons.Around | None]:
    """:func:`_upgrade_json_lines`' run: ``(report, around)``, ``around`` ``None`` when nothing
    is newer. The route, up-to-date, asq and network checks first; the daemons only for an
    upgrade that runs. :class:`upgrade_daemons.Refused` for anything that stops it. ``around``
    is put in ``ran`` once made, for an end that raised to say what became of its daemons."""
    windows = plan.route.facts.platform == "win32"
    if not plan.runnable and not (plan.target is not None and plan.up_to_date):
        held = upgrade_daemons.windows_refusal(options, plan.command or None) if windows else None
        if held is not None:
            raise held
        command = f" Upgrade it with: {plan.command}" if plan.argv else ""
        raise upgrade_daemons.Refused(
            "upgrade_unsupported_route",
            f"rlx does not upgrade this install itself ({plan.reason}).{command}",
            plan.route.describe(),
        )
    if plan.up_to_date:
        behind = upgrade_daemons.rlxd_lags(plan.current)
        said = "; ".join(filter(None, ["nothing newer to install", behind]))
        events.step("check", "done", said)
        return None, None
    if plan.asqs_refusal is not None:
        raise upgrade_daemons.Refused(
            "asq_running"
            if plan.asqs
            else "launcher_running"
            if plan.launchers
            else "command_taken",
            plan.asqs_refusal,
            ", ".join((*plan.asqs, *plan.launchers, *map(str, plan.commands_taken))),
        )
    offline = upgrade_daemons.network_refusal(plan)
    if offline is not None:
        raise offline
    source = f"installing from {wheel} ({upgrade_daemons.PACKAGE_ENV})" if wheel else None
    around = upgrade_daemons.prepare(plan, options, events, windows=windows, said=(source,))
    ran.append(around)
    with upgrade_daemons.guard_daemons(around, sigterm=False):  # SIGTERM: _upgrade_json_lines'
        try:
            report = lifecycle_service.upgrade(plan, to_stderr=True, around=around)
        except lifecycle_service.UpgradeRefused as exc:
            if plan.runnable:
                # 0.10.2's rlx service would not stop (#32): nothing was installed, and what
                # was stopped runs again. 7.8's code for a stop that failed, the service named.
                from aisquare.services import service_host

                raise upgrade_daemons.Refused(
                    "daemon_stop_failed", exc.reason, f"the {service_host.SERVICE}"
                ) from exc
            raise upgrade_daemons.Refused("upgrade_unsupported_route", str(exc)) from exc
        # A tray-only run whose add failed says why in ``tray_problem`` alone (0.10.3, PL15).
        problem = report.problem if report.tray_problem is None else report.tray_problem
        if not report.installed:
            raise upgrade_daemons.Refused(
                "upgrade_failed", f"the upgrade failed: {problem}", problem
            )
        if not report.upgraded:
            raise upgrade_daemons.Refused(
                "upgrade_not_confirmed", f"the upgrade could not be confirmed: {problem}", problem
            )
        around.finish(report.hooks)
    return report, around


# --- uninstall ---------------------------------------------------------------------------


def _uninstall_plan_json(plan: lifecycle_service.UninstallPlan) -> dict[str, Any]:
    refusal = plan.refusal
    blocking = plan.blocking
    return {
        "hooks": [
            {
                "config_dir": str(site.config_dir),
                "agent": site.agent,
                "programs": list(site.programs),
            }
            for site in plan.hooks
        ],
        "unreadable": [
            {
                "config_dir": str(site.config_dir),
                "agent": site.agent,
                "reason": site.reason,
                # False for a site inside the home this run deletes: it goes with it.
                "blocks": site in blocking,
            }
            for site in plan.unreadable
        ],
        "mcp": [
            {
                "name": entry.name,
                "agent": entry.agent,
                "file": str(entry.file),
                "project": entry.project,
                "remove": entry.remove,
            }
            for entry in plan.mcp
        ],
        "plugins": [
            {
                "agent": plugin.agent,
                "config_dir": str(plugin.home),
                "plugin": plugin.name,
                "version": plugin.version,
                "scope": plugin.scope,
                "project": plugin.project,
                "remove": plugin.remove,
            }
            for plugin in plan.plugins
        ],
        "package": {
            "route": plan.route.kind,
            "command": plan.package_command,
            "argv": list(plan.package_argv),
            "runs": plan.removes_package,
            "reason": _package_left(plan),
        },
        "scope": {
            "machine_wide": plan.machine_wide,
            "home": None if plan.only_home is None else str(plan.only_home),
        },
        "login_items": [str(item) for item in plan.login_items],
        "login_items_kept": [str(item) for item in plan.login_items_kept],
        "hooks_kept": [
            {
                "config_dir": str(site.config_dir),
                "agent": site.agent,
                "programs": list(site.programs),
                "reason": site.reason,
            }
            for site in plan.hooks_kept
        ],
        "shared_unseen": [str(directory) for directory in plan.shared_unseen],
        "home": {
            "path": str(plan.home),
            "exists": plan.home_exists,
            "entries": len(plan.home_entries),
            "accounts": list(plan.accounts),
            "account_homes": [
                {"agent": agent, "path": str(home)} for agent, home in plan.account_homes
            ],
            "keychain_tokens_kept": plan.keychain and bool(plan.accounts),
            "action": "delete" if plan.purges else "keep",
        },
        "plugin_answers": [
            {"path": str(answers), "action": "delete" if plan.deletes_answers else "keep"}
            for answers in plan.plugin_answers
        ],
        "purge_refusal": plan.purge_refusal,
        "live_agents": list(plan.live_agents),
        "unlistened": plan.unlistened,
        "fleet_error": plan.fleet_error,
        "remote": plan.remote,
        "asqs": list(plan.asqs),
        "launchers": list(plan.launchers),
        "commands_taken": [str(path) for path in plan.commands_taken],
        "app_entry": [str(path) for path in plan.app_entry],
        "app_entry_record": None
        if plan.app_entry_record is None
        else {
            "path": str(plan.app_entry_record),
            "scope": "every home" if plan.machine_wide else "this home",
            "action": "delete" if plan.takes_the_app_entry_record else "keep",
        },
        "refusal": None if refusal is None else {"error": refusal.error, "message": str(refusal)},
    }


def _blocked_reason(plan: lifecycle_service.UninstallPlan) -> str:
    """Why a blocked run keeps the package (and the home): what ``uninstall`` then does."""
    count = len(plan.blocking)
    return (
        f"the hooks in {count} director{'ies' if count != 1 else 'y'} cannot be taken out, "
        "and they still call it"
    )


def _blocked_keeps(plan: lifecycle_service.UninstallPlan) -> str:
    """What a blocked run keeps of what it was asked to remove, in the plan and the question:
    the package, and the home a --purge would have deleted."""
    return (
        f"the package and {plan.home} stay"
        if plan.purge and plan.home_exists
        else "the package stays"
    )


def _kept_for_the_other_homes(plan: lifecycle_service.UninstallPlan) -> str:
    """Why a run kept to one home leaves the program (``UninstallPlan.only_home``)."""
    return (
        f"this run removes only what is {plan.only_home}'s own, the home RLX_HOME or "
        f"AISQUARE_HOME names: the program stays, as other homes may run it (--all removes it)"
    )


def _package_left(plan: lifecycle_service.UninstallPlan) -> str | None:
    """Why the plan leaves the package; ``None`` when it removes it."""
    if not plan.machine_wide:
        return _kept_for_the_other_homes(plan)
    return plan.package_reason or (_blocked_reason(plan) if plan.blocked else None)


def _package_kept(report: lifecycle_service.UninstallReport) -> str | None:
    """Why the run leaves the package, in the plan's words; ``None`` when it removes it."""
    plan = report.plan
    if not plan.machine_wide:
        return _kept_for_the_other_homes(plan)
    if plan.package_reason is not None:
        return plan.package_reason
    if plan.blocked:
        return _blocked_reason(plan)
    if report.failed:
        return (
            f"a step before it failed, so it stays and `{prog.word()} uninstall` can be run again"
        )
    return None


def _home_line(plan: lifecycle_service.UninstallPlan) -> str:
    count = len(plan.home_entries)
    what = f"{count} entr{'ies' if count != 1 else 'y'}: your memory, boards and settings"
    if plan.accounts:
        what += f", and the Claude Code logins in {'; '.join(plan.accounts)}"
    homes = Counter(agent for agent, _home in plan.account_homes)
    for agent, count in homes.items():
        label = lifecycle_service.agent_label(agent)
        what += f", and {count} {label} account home{'s' if count != 1 else ''}, sign-ins included"
    return f"{plan.home} — {what}"


def _plugin_answers_line(answers: Path) -> str:
    return f"{answers} — the Claude Code plugin's answers about uv's Pythons"


def _app_entry_record_line(plan: lifecycle_service.UninstallPlan) -> str:
    """rlx's record of its app entries (AE1): kept by a plain uninstall, as config.toml is."""
    where = paths.shown(plan.app_entry_record) if plan.app_entry_record is not None else ""
    if not plan.machine_wide:
        return f"this home's record in {where} — rlx's record of its app entries"
    return f"{where} — rlx's record of its app entries (one you removed stays removed)"


def _emit_uninstall_plan(plan: lifecycle_service.UninstallPlan) -> None:
    if get_state().json_output:
        _echo_json({"dry_run": True, **_uninstall_plan_json(plan)})
        return
    if plan.machine_wide:
        _say(f"{prog.word()} uninstall would:")
    else:
        _say(
            f"{prog.word()} uninstall would, for {plan.only_home} alone (the home RLX_HOME or "
            "AISQUARE_HOME names; --all removes rlx from every home):"
        )
    if plan.login_items:
        one = len(plan.login_items) == 1
        whose = "its" if not plan.machine_wide else "the"
        _say(
            f"  take away {whose} login item{'' if one else 's'}, which "
            f"start{'s' if one else ''} rlx at login:"
        )
        for item in plan.login_items:
            _say(f"    {item}")
    if plan.app_entry:
        _say("  remove rlx from your installed apps (only the files rlx wrote):")
        for path in plan.app_entry:
            _say(f"    {paths.shown(path)}")
    if plan.hooks:
        _say("  remove rlx's hooks from:")
        for site in plan.hooks:
            runs = f" (they run {', '.join(site.programs)})" if site.programs else ""
            _say(f"    {_place(site.config_dir, site.agent)}{runs}")
    elif not plan.unreadable:
        _say("  find no rlx hooks in any Claude Code directory or Codex home")
    if plan.machine_wide:
        _say(f"  · {lifecycle_service.hooks_looked_for()}")
    blocking = plan.blocking
    for site in plan.unreadable:
        where = _place(site.config_dir, site.agent)
        _say(f"  ⚠ cannot take the hooks out of {where}: {site.reason}")
        if site not in blocking:
            _say(f"    they are deleted with {plan.home}")
    if plan.purges:
        _say(f"  DELETE {_home_line(plan)}")
        if plan.keychain and plan.accounts:
            # A purge deletes the slots' directories; on macOS Claude Code keeps their
            # sign-in tokens in the Keychain, which nothing here touches (review of #253).
            _say("    their sign-in tokens stay in the macOS Keychain: sign out in each slot")
            _say("    (/logout in Claude Code) first to remove them")
    if plan.deletes_answers:
        for answers in plan.plugin_answers:
            _say(f"  DELETE {_plugin_answers_line(answers)}")
        _say(f"  · {lifecycle_service.ANSWERS_LOOKED_FOR}")
    if plan.takes_the_app_entry_record:
        _say(f"  DELETE {_app_entry_record_line(plan)}")
    if plan.blocked:
        # What the run does: a site it cannot clean fails it, and it keeps both.
        _say(f"  then stop: {_blocked_keeps(plan)}, as {_blocked_reason(plan)}")
    elif not plan.machine_wide:
        pass  # the program is the other homes' too: said under "keep"
    elif plan.package_reason is None:
        _say(f"  then remove the package: {plan.package_command}")
    else:
        _say(f"  then tell you to remove the package yourself: {plan.package_command}")
        _say(f"    (rlx does not run it: {plan.package_reason})")
    _say("and keep:")
    # Offered only where --purge could delete it, never for a home the guard refuses.
    offer = not plan.purge and plan.purge_refusal is None
    if plan.home_exists and not plan.purges:
        _say(f"  {_home_line(plan)}{' (delete it too with --purge)' if offer else ''}")
    if not plan.deletes_answers:
        with_it = " (and this with it)" if plan.home_exists else " (delete it with --purge)"
        for answers in plan.plugin_answers:
            _say(f"  {_plugin_answers_line(answers)}{with_it if offer else ''}")
    if plan.app_entry_record is not None and not plan.takes_the_app_entry_record:
        with_it = " (and this with it)" if plan.home_exists else " (delete it with --purge)"
        _say(f"  {_app_entry_record_line(plan)}{with_it if offer else ''}")
    by_agent: dict[str, list[LastingInstall]] = {}
    for entry in plan.lasting_mcp:
        by_agent.setdefault(entry.agent, []).append(entry)
    for agent, entries in by_agent.items():
        owner = lifecycle_service.agent_label(agent)
        files = ", ".join(dict.fromkeys(entry.file.name for entry in entries))
        _say(f"  MCP servers that run {prog.word()} ({owner} owns {files}; remove each with")
        _say("  the command under it):")
        for entry in entries:
            _say(f"    {entry.name} in {lifecycle_service.mcp_place(entry)}")
            _say(f"      {entry.remove}")
    for plugin in plan.lasting_plugins:
        # The agent's to remove, and it keeps running aisquare: said, never silent.
        where = lifecycle_service.plugin_place(plugin)
        _say(f"  the aisquare plugin in {where}, which keeps running rlx")
        _say("  there (through uvx once the package is gone) — remove it with:")
        _say(f"    {plugin.remove}")
    _say(f"  {lifecycle_service.stays_installed(plan)}")
    if not plan.machine_wide:
        _say("  for the other homes (--all removes these too):")
        for item in plan.login_items_kept:
            _say(f"    the login item {item}")
        for site in plan.hooks_kept:
            why = f" ({site.reason})" if site.reason else ""
            _say(f"    rlx's hooks in {_place(site.config_dir, site.agent)}{why}")
        _say(f"    the program, which other homes may run (removed with: {plan.package_command})")
        for directory in plan.shared_unseen:
            _say(f"⚠ {_unseen(directory)}")
    if plan.fleet_error is not None:
        _say(f"⚠ the fleet's agents could not be counted ({plan.fleet_error}); make sure none run")
    elif plan.unlistened:
        _say(
            f"· the board lists {plan.unlistened} live fleet agent(s), but none can be running: "
            "no server listens on their sockets, or they were started before the last boot"
        )
    refusal = plan.refusal
    if refusal is not None:
        _say(f"✗ it will not start: {refusal}")


def _emit_uninstall_report(report: lifecycle_service.UninstallReport) -> None:
    plan = report.plan
    answers_errors = dict(report.plugin_answers_errors)
    if get_state().json_output:
        _echo_json(
            {
                "dry_run": False,
                "hooks": [
                    {
                        "config_dir": str(hook.config_dir),
                        "agent": hook.agent,
                        "removed": hook.ok,
                        "error": hook.error,
                    }
                    for hook in report.hooks
                ],
                "home": {
                    "path": str(plan.home),
                    "deleted": report.purged,
                    "error": report.purge_error,
                },
                "plugin_answers": [
                    {
                        "path": str(answers),
                        "deleted": report.answers_deleted and answers not in answers_errors,
                        "error": answers_errors.get(answers),
                    }
                    for answers in plan.plugin_answers
                ],
                "app_entry_record": None
                if plan.app_entry_record is None
                else {
                    "path": str(plan.app_entry_record),
                    "scope": "every home" if plan.machine_wide else "this home",
                    "deleted": report.app_entry_record_taken
                    and report.app_entry_record_error is None,
                    "error": report.app_entry_record_error,
                },
                "app_entry": {
                    "removed": [str(path) for path in report.app_entry_removed],
                    "not_removed": [
                        {"path": str(path), "error": why} for path, why in report.app_entry_left
                    ],
                },
                "package": {
                    "command": plan.package_command,
                    "runs": report.package_runs,
                    "reason": _package_kept(report),
                },
                "fleet_error": plan.fleet_error,
                "record_error": report.record_error,
                "notes": list(report.notes),
            }
        )
        return
    # The fail-open warning, here as well as in the plan: under --yes the plan is never
    # printed, and this is exactly what nobody was asked about (review of #253). An
    # unreadable site needs no line of its own: it is a failed site in the report.
    if plan.fleet_error is not None:
        _say(f"⚠ the fleet's agents could not be counted ({plan.fleet_error}); make sure none run")
    for hook in report.hooks:
        if hook.ok:
            _say(f"✓ hooks removed from {_place(hook.config_dir, hook.agent)}")
        else:
            _say(f"✗ hooks in {_place(hook.config_dir, hook.agent)} were not removed: {hook.error}")
    if report.purged:
        _say(f"✓ deleted {plan.home}")
    elif report.purge_error is not None:
        _say(f"✗ {plan.home} was not deleted: {report.purge_error}")
    elif plan.home_exists:
        _say(f"· kept {plan.home} — delete it by hand if you do not want it")
    for answers in plan.plugin_answers if report.answers_deleted else ():
        if answers in answers_errors:
            _say(f"⚠ {answers} was not deleted: {answers_errors[answers]}")
        else:
            _say(f"✓ deleted {answers}")
    if report.app_entry_record_taken and plan.app_entry_record is not None:
        record = _app_entry_record_line(plan).split(" — ")[0]
        if report.app_entry_record_error is not None:
            _say(f"⚠ {record} was not deleted: {report.app_entry_record_error}")
        else:
            _say(f"✓ deleted {record}")
    if report.record_error is not None:
        _say(
            f"⚠ agents.json still lists connections: it could not be updated "
            f"({report.record_error})"
        )
    for note in report.notes:
        _say(f"· {note}")
    if report.failed:
        _say(
            f"✗ the package was NOT removed, so `{prog.word()} uninstall` can be run again once "
            "the problems above are fixed"
        )
    elif not plan.machine_wide:
        _say(f"· kept the program and the other homes' login items and hooks: {_left_out(plan)}")
    elif plan.package_reason is not None:
        _say(f"to finish, remove the package: {plan.package_command}")
    else:
        _say(f"removing the package: {plan.package_command}")


def _uninstall_question(plan: lifecycle_service.UninstallPlan) -> str | None:
    """The y/N question, naming every step that will happen — ``None`` when none will.

    A site whose hooks cannot be taken out (``plan.blocking``) fails the run, which
    then keeps the package and the home (``UninstallReport.package_runs``), so the
    question does not offer them: it asks only what the run will really do (review
    of #254).
    """
    blocked = len(plan.blocking)
    steps: list[str] = []
    if plan.login_items:
        # Each named: from the default home, or with --all, every home's (RB3 of 0.10.2).
        one = len(plan.login_items) == 1
        named = _listed([str(item) for item in plan.login_items])
        steps.append(f"take away the login item{'' if one else 's'} {named}")
    if plan.app_entry:
        steps.append("remove rlx from your installed apps")
    if plan.hooks:
        steps.append(f"remove rlx's hooks from {_listed([str(s.config_dir) for s in plan.hooks])}")
    if plan.purges:
        steps.append(f"DELETE {plan.home}")
    if plan.deletes_answers:
        steps.extend(f"DELETE {answers}" for answers in plan.plugin_answers)
    if plan.takes_the_app_entry_record and plan.app_entry_record is not None:
        which = "" if plan.machine_wide else "this home's record in "
        steps.append(f"DELETE {which}{plan.app_entry_record}")
    if plan.removes_package:
        steps.append("remove the package")
    if not steps:
        return None
    # Steps apart with "; ", as a step's own list of names is apart with commas.
    text = steps[0] if len(steps) == 1 else "; ".join(steps[:-1]) + "; then " + steps[-1]
    if blocked:
        text += (
            f" ({_blocked_keeps(plan)}: the hooks in {blocked} other "
            f"director{'ies' if blocked != 1 else 'y'} cannot be taken out)"
        )
    if plan.lasting_plugins:
        count = len(plan.lasting_plugins)
        text += (
            f" (the aisquare plugin stays enabled in {count} "
            f"director{'ies' if count != 1 else 'y'} and keeps running rlx)"
        )
    if plan.machine_wide:
        text += f" ({lifecycle_service.hooks_looked_for()})"
    else:
        text += f", for {plan.only_home} alone ({_left_out(plan)})"
    if plan.shared_unseen:
        text += f" (⚠ {_unseen(*plan.shared_unseen)})"
    return text[0].upper() + text[1:] + "?"


def _unseen(*directories: Path) -> str:
    """The warning for config dirs a run kept to one home unhooks outside it, which a home rlx
    cannot find may have connected too (``UninstallPlan.shared_unseen``)."""
    named = _listed([str(directory) for directory in directories])
    return (
        f"a home rlx cannot find that also connected {named} loses rlx's hooks there: it "
        "looked in the default home and every home with a login item, and none did"
    )


def _listed(names: Sequence[str]) -> str:
    """``a``, ``a and b``, ``a, b and c``."""
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _left_out(plan: lifecycle_service.UninstallPlan) -> str:
    """What a run kept to one home leaves for the others, counted, and how to remove it."""
    parts = ["the program (other homes may run it)"]
    if plan.login_items_kept:
        count = len(plan.login_items_kept)
        parts.append(f"{count} other login item{'s' if count != 1 else ''}")
    if plan.hooks_kept:
        count = len(plan.hooks_kept)
        parts.append(f"rlx's hooks in {count} other director{'ies' if count != 1 else 'y'}")
    stay = "stays: --all removes it too" if len(parts) == 1 else "stay: --all removes them too"
    return f"{_listed(parts)} {stay}"


def uninstall(
    purge: Annotated[
        bool,
        typer.Option(
            "--purge",
            help="Also delete the rlx home (~/.rlx): memory, boards, settings, "
            "its Claude Code account slots (on macOS their sign-in tokens stay in the Keychain) "
            "and Codex account homes, and the Claude Code plugin's answers about uv "
            "(~/.cache/aisquare).",
        ),
    ] = False,
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="Uninstall without asking; required off a terminal.")
    ] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Show what would be removed, and remove nothing.")
    ] = False,
    reopen: Annotated[
        bool,
        typer.Option(
            "--reopen",
            hidden=True,
            help="Open rlx again if nothing was removed (rlx's Uninstall button).",
        ),
    ] = False,
    every: Annotated[
        bool,
        typer.Option(
            "--all",
            help="From a home RLX_HOME or AISQUARE_HOME names: remove rlx as the default "
            "home's uninstall does, not only that home's own: every home's login item; rlx's "
            "hooks in each coding agent's own folders (its ~/ folders and the one its variable "
            "names), in the folders this home connected and in its account slots; and the "
            "package. Another home's account slots, and folders only that home connected, are "
            "not looked at.",
        ),
    ] = False,
) -> None:
    """Remove rlx: its login items, its Claude Code and Codex hooks, then the package. Keeps
    ~/.rlx.

    Takes away every home's login item, and rlx's hooks out of every Claude Code
    directory it finds (the ones this home connected, $CLAUDE_CONFIG_DIR, ~/.claude*
    and this home's account slots) and every Codex home ($CODEX_HOME, ~/.codex*, the
    ones this home connected and its Codex account homes), leaving every other hook as
    it was; another home's account slots, and directories only that home connected,
    are not looked at. Run for a home RLX_HOME or AISQUARE_HOME names, it takes away
    only that home's login item and the hooks in the directories that home connected
    or holds, and keeps the package, which other homes may run; --all removes rlx as
    the default home's uninstall does from there too. MCP servers
    and plugins that run rlx are named with the `claude` or `codex` command
    that removes each; their files are never rewritten. Refuses while fleet
    agents are running. ~/.rlx is kept unless --purge, which waits until an
    enabled aisquare plugin is removed (the plan names the command). The package goes
    last: a uv tool install, whatever it was installed from, is removed with
    `uv tool uninstall`; any other install, and any install on native Windows,
    is told its command. Asks first at a terminal; off a terminal it is a dry
    run unless --yes.
    """
    json_output = get_state().json_output
    plan = lifecycle_service.uninstall_plan(purge=purge, every=every)
    refusal = plan.refusal
    if dry_run or not yes:
        _emit_uninstall_plan(plan)
        if dry_run or json_output:
            return
        if refusal is not None:
            # The plan just said why. At a terminal, asking would offer a yes that is
            # refused; off one, "re-run with --yes" would send them into the refusal.
            _reopen(reopen)
            raise typer.Exit(1)
        if not _stdin_is_a_terminal():
            _say("dry run: nothing removed — re-run with --yes to uninstall")
            return
        question = _uninstall_question(plan)
        if question is None:
            if plan.blocking:
                # A --purge that gets here is one the guard allows (a refused one stopped
                # above), so a site inside the home is not one to fix: once the sites outside
                # it are fixed, the purge deletes it with the home.
                checked = ", ".join(
                    str(site.config_dir)
                    for site in plan.blocking
                    if not (plan.purge and plan.in_home(site.config_dir))
                )
                _say(
                    f"✗ nothing can be removed until the hooks in {checked} can be taken out "
                    "(see above)"
                )
                _reopen(reopen)  # a refusal said in full, nothing removed: asq comes back
                raise typer.Exit(1)
            if not plan.machine_wide:
                _say(f"nothing of {plan.only_home}'s own for rlx to remove: {_left_out(plan)}")
            else:
                _say(f"nothing for rlx to remove here — remove the package: {plan.package_command}")
            _reopen(reopen)
            return
        if not typer.confirm(question, default=False):
            _say("nothing removed")
            _reopen(reopen)
            return
    if refusal is not None:
        fail(str(refusal), error=refusal.error, detail=str(refusal))
    try:
        report = lifecycle_service.uninstall(plan)
    except lifecycle_service.UninstallRefused as refused:  # the rlx service would not stop (#32)
        fail(str(refused), error=refused.error, detail=str(refused))
    _emit_uninstall_report(report)
    if report.failed:
        raise typer.Exit(1)
    if report.package_runs:
        try:
            lifecycle_service.remove_package(plan, stdout_to_stderr=json_output)
        except OSError as exc:
            # Only reached when the package manager could not be started at all;
            # under --json the report is already out, so this goes to stderr.
            stderr_console().print(
                f"✗ could not start {plan.package_argv[0]} ({exc}) — remove the package "
                f"yourself: {plan.package_command}"
            )
            raise typer.Exit(1) from exc
