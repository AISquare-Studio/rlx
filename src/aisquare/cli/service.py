"""``rlx service``: the headless rlx that keeps Remote, the usage reads and the nudge retries
alive with no TUI open (S1, #32). The work is ``services.service_host``; this parses, prints and
honours ``--json``.

``run`` is the process itself, in the foreground: what ``start`` starts in the background, and
what the OS starts at login (``run --at-login``). ``install`` and ``uninstall`` add and take away
that login item (S2, #33: ``services.service_login``). The tray is not here yet.
"""

from __future__ import annotations

import contextlib
import json
import logging
import sys
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated, Any

import typer

from aisquare.cli.common import expected_config_write_errors, fail
from aisquare.core import paths
from aisquare.core import program as prog
from aisquare.core.console import stdout_console
from aisquare.core.state import get_state
from aisquare.core.version import PRODUCT_NAME, release_name

if TYPE_CHECKING:
    from aisquare.services.service_host import ServiceStatus, Stopped
    from aisquare.services.service_login import AtLogin

app = typer.Typer(
    help="The rlx service: keeps Remote, the usage reads and the fleet's nudges going with no "
    "rlx window open.",
    no_args_is_help=True,
)

SERVICE = f"{PRODUCT_NAME} service"
"""``services.service_host.SERVICE``, built here too: that module is imported only when a
command runs, never with the CLI (every hook imports the CLI)."""

NOT_RUNNING = 3
"""``rlx service status``'s exit code while no service runs."""


def _say(data: dict[str, Any], line: str) -> None:
    if get_state().json_output:
        typer.echo(json.dumps(data))
    else:
        stdout_console().print(line, markup=False, highlight=False)


@app.command("run")
def service_run(
    at_login: Annotated[
        bool,
        typer.Option(
            "--at-login",
            hidden=True,
            help="Started by the OS at login: a refusal to start (one already runs, say) "
            "exits 0, so the OS does not take it for a crash and start it again.",
        ),
    ] = False,
    under_rlxd: Annotated[
        bool,
        typer.Option(
            "--under-rlxd",
            hidden=True,
            help="The service as rlxd runs it, its child: started by rlxd only (#19).",
        ),
    ] = False,
) -> None:
    """Run the service in this terminal until it is stopped (Ctrl-C, `rlx service stop`)."""
    from aisquare.services import service_host, service_rlxd

    if under_rlxd:
        _run_under_rlxd()
        return
    # Where rlxd is installed, the service is rlxd's (#19, SP1): this process becomes
    # `rlxd serve --service` (`--at-login`), which the OS that started it keeps.
    service_rlxd.hand_over(at_login=at_login)
    service_host.log_to_file()
    try:
        service_host.run_service()
    except service_host.ServiceError as exc:
        if at_login:
            # A service started by hand runs already, or another release's rlx does: no crash,
            # so launchd's KeepAlive and systemd's Restart= leave it (they restart a failure).
            logging.getLogger(__name__).info("the %s at login did not start: %s", SERVICE, exc)
            return
        fail(str(exc), error="service_not_started", detail=str(exc))
    except Exception:
        if at_login:  # what launchd and systemd do not keep: its traceback, in the log
            logging.getLogger(__name__).exception("the %s at login ended", SERVICE)
        raise


def _run_under_rlxd() -> None:
    """``rlx service run --under-rlxd``: the service as rlxd's child, speaking to rlxd on its
    stdin and stdout. Run by anything but rlxd, it refuses (exit 2). A refusal to start (another
    release, another service) is said to rlxd, which does not start it again, and exits 0."""
    from aisquare.services import service_host, service_rlxd

    try:
        rlxd_pid = service_rlxd.supervisor()
    except service_rlxd.NotUnderRlxd as exc:
        fail(str(exc), error="not_under_rlxd", exit_code=service_rlxd.NOT_UNDER_RLXD_EXIT)
    pipe = service_rlxd.Pipe.of_stdio()
    service_host.log_to_file()
    try:
        service_host.run_service(under_rlxd=pipe, rlxd_pid=rlxd_pid)
    except service_host.ServiceError as exc:
        logging.getLogger(__name__).info("the %s under rlxd did not start: %s", SERVICE, exc)
        pipe.ended(str(exc))


@app.command("start")
def service_start() -> None:
    """Start the service in the background, unless it already runs."""
    from aisquare.services import service_host, service_login

    # Only ever refreshed here, never made: a login item removed outside rlx stays removed.
    service_login.refresh_the_item()
    before = service_host.running_service()
    try:
        service = service_host.start_service()
    except service_host.ServiceError as exc:
        fail(str(exc), error="service_not_started", detail=str(exc))
    started = before is None
    line = (
        f"started the {SERVICE} (pid {service.pid})"
        if started
        else f"the {SERVICE} already runs (pid {service.pid})"
    )
    data: dict[str, Any] = {"started": started, "pid": service.pid, "version": service.version}
    if started and service_host.keychain_out_of_reach():
        # Design A.3 of #32: it starts, as asked, but in this login's session for good.
        data["warning"] = service_host.KEYCHAIN_OUT_OF_REACH
        line = f"{line}\nwarning: {service_host.KEYCHAIN_OUT_OF_REACH}"
    _say(data, line)


@app.command("sweep", hidden=True)
def service_sweep() -> None:
    """The usage sweep, in a process of the service's own (``SweepPart``): what ``metrics
    stats`` reads first, as a command nobody counts. ``service`` is no feature, so no daily
    active ping and no shipment goes with it (the ruling on #32, Q2; #1842)."""
    from aisquare.services import usage_stats

    report = usage_stats.maybe_sweep()
    _say(
        {"transcripts": report.transcripts, "sessions_new": report.sessions_new},
        f"swept: {report.sessions_new} new session(s) of {report.transcripts} transcript(s)",
    )


@app.command("tray", hidden=True)
def service_tray() -> None:
    """The menu bar / tray icon in this terminal, until Ctrl-C (#34): the manual check's way
    to see it. The service starts it its own way, ``python -m aisquare.services.tray_process``
    (``TrayPart``), which imports no CLI. Its exit says when there is no tray here
    (``service_tray.NO_TRAY_EXITS``). It follows App settings at once, as the service's does."""
    from aisquare.core import spawn
    from aisquare.core.config import TraySettings, load_config
    from aisquare.services import tray
    from aisquare.services.service_tray import NO_TRAY_EXITS

    try:
        settings = load_config().tray
    except Exception:  # a broken config.toml: the tray in its defaults
        settings = TraySettings()
    code = tray.run_tray(
        icon=settings.icon,
        colour=settings.colour,
        terminal=settings.terminal,
        config=paths.config_path(),
        carry=spawn.place_env_vars(),
    )
    if code in NO_TRAY_EXITS:  # said, not only logged: the CLI has no log handler
        typer.echo(f"No tray: {NO_TRAY_EXITS[code]}.", err=True)
    raise typer.Exit(code)


@app.command("stop")
def service_stop(
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Stop rlxd with it, and end every agent that runs in rlxd, each named first.",
        ),
    ] = False,
    quit_naming: Annotated[
        str | None,
        typer.Option(
            "--quit-naming",
            hidden=True,
            help="The tray's Quit: --force, for the terminals its question named (their ids, "
            "by commas). Another in rlxd stops the quit, and is said in the tray's menu.",
        ),
    ] = None,
) -> None:
    """Stop the service: Remote and ngrok wound down, Remote's switch kept for its next start.

    The rlxd that runs it stops too, unless it holds an agent of the fleet or anything else: it
    then runs on, and what it holds is said. --force ends those as well."""
    from aisquare.services import service_host

    def ending(name: str) -> None:
        if not get_state().json_output:
            stdout_console().print(f"ending {name}", markup=False, highlight=False)

    named = None if quit_naming is None else [one for one in quit_naming.split(",") if one]
    # Recorded as it is asked (the tray's Quit rlx now asks here too): it stays stopped until a
    # start someone asks for, an install's, an update's or the home's move's, or the next login;
    # asq's start honours it (SV2). One that cannot be written stops the service all the same.
    before = service_host.stopped_by_you()
    with contextlib.suppress(OSError):
        service_host.mark_stopped_by_you()
    try:
        stopped = service_host.stop_the_service(
            force=force or quit_naming is not None, named=named, say=ending
        )
    except service_host.NotNamed as exc:  # nothing was stopped, so no stop is recorded
        if not before:
            service_host.forget_the_stop()
        service_host.say_the_quit(exc)
        fail(str(exc), error="agent_not_named", detail=str(exc))
    except service_host.ServiceError as exc:
        fail(str(exc), error="service_not_stopped", detail=str(exc))
    _say(stopped.to_json(), "\n".join(stopped_lines(stopped)))


def stopped_lines(stopped: Stopped) -> list[str]:
    """What ``rlx service stop`` did, for a person: that rlxd runs on, why, and what ends it."""
    lines = [f"stopped the {SERVICE}" if stopped.ran else f"no {SERVICE} runs"]
    if stopped.ended:
        lines.append(f"ended in rlxd: {', '.join(stopped.ended)}")
    if stopped.rlxd_runs:
        who = f" ({', '.join(stopped.agents)})" if stopped.agents else ""
        lines.append(
            f"rlxd runs on: {stopped.holds}{who}. `rlxd stop` ends it with everything in it, and "
            f"so does `{prog.words('service', 'stop')} --force`"
        )
    return lines


@app.command("restart")
def service_restart() -> None:
    """Stop the service if it runs, and start it again. The rlxd that runs it goes on, with every
    agent in it."""
    from aisquare.services import service_host

    try:
        service = service_host.restart_service()
    except service_host.ServiceError as exc:
        fail(str(exc), error="service_not_restarted", detail=str(exc))
    _say(
        {"restarted": True, "pid": service.pid, "version": service.version},
        f"restarted the {SERVICE} (pid {service.pid})",
    )


@app.command("status")
def service_status() -> None:
    """Whether the service runs: its pid, version, uptime, how each part it hosts is, and
    whether it starts at login. Exits 3 when none runs."""
    from aisquare.services import service_host, service_login

    found = service_host.service_status(supervisor=True)
    at_login = service_login.at_login_state()
    if get_state().json_output:
        typer.echo(json.dumps({**found.to_json(), "at_login": at_login.to_json()}))
    else:
        for line in [*status_lines(found), at_login_line(at_login)]:
            stdout_console().print(line, markup=False, highlight=False)
    if not found.live:
        raise typer.Exit(NOT_RUNNING)


@app.command("install")
def service_install(
    linger: Annotated[
        bool | None,
        typer.Option(
            "--linger/--no-linger",
            help="Linux: keep it running while you are logged out too (systemd's lingering "
            "for your user, a system-wide setting). Asked at a terminal when not given.",
        ),
    ] = None,
    if_undecided: Annotated[
        bool,
        typer.Option(
            "--if-undecided",
            hidden=True,
            help="The installers' step: add it only while nothing was chosen, and only for the "
            "default home; refresh it otherwise. Never fails.",
        ),
    ] = False,
) -> None:
    """Start the service at each login (on by default): a LaunchAgent on macOS, a systemd user
    unit on Linux and in WSL, and on Windows itself a Task Scheduler task that starts rlxd. Starts
    it now too, and adds it back after a removal elsewhere."""
    from aisquare.services import service_host, service_login

    if if_undecided:
        with expected_config_write_errors():
            said = service_login.register_by_default(by_installer=True)
        # An item already set up was only refreshed: the service runs from this install now,
        # not only from the next login, and one of another release goes (SV1). Never fails.
        started = _after_an_install(service_host)
        _say({"said": said, "service": started}, "\n".join(filter(None, (said, started))))
        return
    if linger is None:
        linger = _ask_to_linger()
    try:
        with expected_config_write_errors():
            done = service_login.register_at_login(linger=linger)
    except service_login.LoginError as exc:
        fail(str(exc), error="service_not_installed", detail=str(exc))
    line = at_login_line(done.state)
    # It runs now, not only from the next login: where launchd could not load it in this session
    # (no login at the Mac here, say), the service is started here, as the installers' step
    # starts it (SV2). Said, never a failure.
    started = None if done.loaded else _after_an_install(service_host)
    _say(
        {"at_login": done.state.to_json(), "notes": list(done.notes), "service": started},
        "\n".join((line, *(f"note: {note}" for note in done.notes), *filter(None, (started,)))),
    )


def _after_an_install(service_host: Any) -> str | None:
    """``service_host.after_an_install``, by the install now in place (the installers' step,
    the upgrade's refresh): what it says, and never a failure, the install being done."""
    if sys.platform == "win32":
        return None
    try:
        said: str | None = service_host.after_an_install()
    except Exception as exc:  # the install is done: what the service could not, said
        said = f"the {SERVICE} was not started: {exc}"
    return said


def _ask_to_linger() -> bool:
    """Linux, at a terminal, while lingering is off: ask, defaulting to no (the brief's rule: a
    system-level choice, made only when asked). Anywhere else: no."""
    from aisquare.services import service_login

    try:
        how = service_login.login_how()
    except service_login.LoginError:
        return False
    if how != "systemd" or get_state().json_output or not sys.stdin.isatty():
        return False
    if service_login.lingering() is not False:
        return False
    return typer.confirm(
        f"Keep the {SERVICE} running while you are logged out too? That turns on systemd's "
        "lingering for your user (loginctl enable-linger), which starts your services at boot",
        default=False,
    )


@app.command("reconcile", hidden=True)
def service_reconcile() -> None:
    """Start at login as it stands, the choice written off when the OS took the item away while
    it said on (#19, SP2; handoff addendum 7.2): never added back. What rlxd's ``autostart``
    and ``status.autostart`` read, ``{"autostart": {"choice", "registered"}, "reconciled"}``."""
    from aisquare.services import service_login

    try:
        with expected_config_write_errors():
            autostart, wrote = service_login.reconcile_the_choice()
    except service_login.LoginError as exc:
        fail(str(exc), error="service_not_reconciled", detail=str(exc))
    chosen = {True: "on", False: "off", None: "not chosen (on by default)"}[autostart.choice]
    line = f"start at login: {chosen}; {'registered' if autostart.registered else 'not registered'}"
    if wrote:
        line += "; turned off, as its login item was taken away outside rlx"
    _say({"autostart": autostart.to_json(), "reconciled": wrote}, line)


@app.command("refresh", hidden=True)
def service_refresh() -> None:
    """The upgrade's step, run by the install it put in place: this home's login item rewritten
    as this install writes it (its path to rlx, its PATH), when one is there and rlx's. Never
    makes one, and touches nothing while config.toml cannot be read.

    Then the service, as the installers' step leaves it (SV1): one that starts at login runs
    now, from the item just rewritten, so the tray shows after the upgrade and not only from
    the next login. Every upgrade runs this step, whichever release runs the upgrade: one
    before 0.10.3 starts again only a service that ran before it. One the person turned off
    stays off; one the upgrade stopped is started again by the upgrade, as before."""
    from aisquare.services import service_host, service_login

    refreshed = service_login.refresh_the_item()
    started = _after_an_install(service_host)
    item = "the login item was refreshed" if refreshed else "the login item was left as it is"
    entry = (
        _refresh_the_app_entry()
    )  # said in words; the JSON stays the login item's and the service's
    _say(
        {"refreshed": refreshed, "service": started},
        "\n".join(filter(None, (item, started, entry))),
    )


def _refresh_the_app_entry() -> str | None:
    """rlx in the installed apps (AE1), written or refreshed by the install now in place: this
    step is the one every upgrade runs on it, whichever release runs the upgrade (0.10.2.1's
    included, which knows nothing of the entry). The default home's, unless the person removed
    it. Never fails the step."""
    from aisquare.services import app_entry

    try:
        return app_entry.write_if_wanted()
    except Exception as exc:  # the login item and the service matter more; said, not raised
        return f"rlx's app entry was not refreshed: {exc}"


@app.command("uninstall")
def service_uninstall() -> None:
    """Stop starting the service at login: its login item is taken away, and the service the OS
    started from it stops, unless its rlxd runs an agent or holds anything else: it then runs on,
    and what it holds is said."""
    from aisquare.services import service_login

    try:
        with expected_config_write_errors():
            state, still = service_login.unregister_at_login()
    except service_login.NotHere as exc:
        _say({"at_login": None, "said": str(exc)}, str(exc))  # nothing there, nothing recorded
        return
    except service_login.LoginError as exc:
        fail(str(exc), error="service_not_uninstalled", detail=str(exc))
    done = f"the {SERVICE} no longer starts at login"
    if still is not None:  # rlxd runs on, or had not finished stopping: said, not failed
        _say({"at_login": state.to_json(), "said": still}, f"{done}; {still}")
        return
    _say({"at_login": state.to_json()}, done)


def at_login_line(state: AtLogin) -> str:
    """Whether it starts at login, for a person."""
    if state.on:
        where = f" ({state.where})" if state.where is not None else ""
        return f"starts at login: yes{where}"
    return f"starts at login: no — {state.why_off}"


def status_lines(found: ServiceStatus, now: datetime | None = None) -> list[str]:
    """``rlx service status``'s lines, for a person."""
    instance = found.instance
    if instance is None:
        return [f"the {SERVICE} is not running", *supervisor_lines(found.supervisor)]
    uptime = _duration(found.uptime(now or datetime.now(UTC)) or 0.0)
    lines = [
        f"the {SERVICE} runs: {release_name(instance.version)}, pid {instance.pid}, up {uptime}",
        *supervisor_lines(found.supervisor),
    ]
    if found.mismatch is not None:
        lines.append(f"⚠ {found.mismatch}")
    parts = found.to_json(now).get("parts") or {}
    for name, part in parts.items():
        if not isinstance(part, dict):
            continue
        detail = part.get("detail")
        lines.append(f"  {name}: {part.get('state')}" + (f" — {detail}" if detail else ""))
    if not parts:
        lines.append("  (its parts have not said how they are yet)")
    return lines


def supervisor_lines(supervisor: dict[str, Any] | None) -> list[str]:
    """What rlxd says of the service it runs (#19, SP1), in a line: none without rlxd."""
    if not supervisor:
        return []
    service = supervisor.get("service") or {}
    said = f"  rlxd runs it (rlxd pid {supervisor.get('rlxd_pid')}"
    restarts = service.get("restarts")
    said += f", started again {restarts} time(s))" if restarts else ")"
    error = service.get("error")
    if isinstance(error, dict) and service.get("pid") is None:
        wait = service.get("backoff_ms")
        when = f"; it starts again in {wait / 1000:.1f} s" if isinstance(wait, int) else ""
        said += f": {error.get('message')}{when}"
    return [said]


def _duration(seconds: float) -> str:
    whole = int(seconds)
    days, rest = divmod(whole, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"
