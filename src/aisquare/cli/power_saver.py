"""``rlx power-saver on|off|status`` (PS1): power saver from the command line.

Power saver keeps rlx's agents to a CPU and memory budget while the person needs the machine
(``services.power_saver``). The same switch as App settings' and the tray's: ``on`` and
``off`` save ``[power_saver] enabled`` (``services.settings.set_power_saver``), then take one
tick at once, so the change is not left to the next one; a running rlx service or window that
holds the tick's lock takes it from there within ``TICK_SECONDS``. ``status`` says the limits,
rlx's share now, what is held, lowered and paused, what turning off left undone, and what
this platform gets.

``on`` and ``off`` (and their limits) are the owner's: from a fleet agent's environment they
refuse and change nothing (``services.settings.NotTheOwners``), as ending a pause does.
``status`` is open to anyone.

The functions' names are their own (``cli_power_saver_on``, not ``on``):
``tests/test_config_writes_stay_in_the_cli.py`` follows calls by name, and an ``x.on(...)``
elsewhere would otherwise reach ``on``'s config write.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Annotated, Any

import typer

from aisquare.cli.common import expected_config_write_errors, fail
from aisquare.core import program as prog
from aisquare.core.config import POWER_SAVER_RANGES, PowerSaverSettings
from aisquare.core.state import get_state
from aisquare.services import power_saver
from aisquare.services import settings as settings_service

app = typer.Typer(
    help="Power saver: keep rlx's agents to a CPU and memory budget while you need the "
    "machine (on, off, status).",
    no_args_is_help=True,
)

_CPU = POWER_SAVER_RANGES["cpu_percent"]
_MEMORY = POWER_SAVER_RANGES["memory_percent"]
_CPU_HELP = (
    f"The CPU limit, a percentage of the whole machine ({_CPU.low} to {_CPU.high} in steps of "
    f"{_CPU.step}); kept as it was when not given."
)
_MEMORY_HELP = (
    f"The memory limit, a percentage of the machine's RAM ({_MEMORY.low} to {_MEMORY.high} in "
    f"steps of {_MEMORY.step}); kept as it was when not given."
)


@app.command("on")
def cli_power_saver_on(
    cpu: Annotated[int | None, typer.Option("--cpu", help=_CPU_HELP)] = None,
    memory: Annotated[int | None, typer.Option("--memory", help=_MEMORY_HELP)] = None,
) -> None:
    """Turn power saver on: rlx's agents run at background priority, spawns and gated test
    runs are held while rlx is over a limit, running managers are told, and an idle agent is
    paused while memory stays over. Off by default; the same switch as App settings' and the
    tray's. The owner's alone: refused from a fleet agent's shell."""
    notes: list[str] = []
    try:
        with expected_config_write_errors():
            for key, given in (("cpu_percent", cpu), ("memory_percent", memory)):
                if given is None:
                    continue
                kept = settings_service.set_power_saver_limit(key, given)
                moved = settings_service.clamped_on_set(
                    f"power_saver.{key}", str(given), str(getattr(kept, key))
                )
                if moved:
                    notes.append(moved)
            settings = settings_service.set_power_saver(True)
    except settings_service.NotTheOwners as exc:
        fail(str(exc), error="owner_only", detail=str(exc))
    except ValueError as exc:  # a file that will not read: nothing was turned on
        fail(
            f"power saver could not be turned on: {exc}",
            error="config_unwritable",
            hint=f"check the config with: {prog.word()} config show",
        )
    before = power_saver.before_on_said(why=True)
    if before is not None:  # said before the tick below lowers anything (Linux's nice 19)
        notes.append(before)
    for line in notes:
        typer.echo(f"note: {line}", err=True)
    _say_switched(settings, _tick_now())


@app.command("off")
def cli_power_saver_off() -> None:
    """Turn power saver off: agents back at normal priority where rlx can give it back (on
    Linux, what it lowered keeps nice 19 until it ends), the agents it paused resumed, and
    running managers told to carry on. The owner's alone: refused from a fleet agent's
    shell."""
    try:
        with expected_config_write_errors():
            settings = settings_service.set_power_saver(False)
    except settings_service.NotTheOwners as exc:
        fail(str(exc), error="owner_only", detail=str(exc))
    except ValueError as exc:  # a file that will not read: nothing was turned off
        fail(
            f"power saver could not be turned off: {exc}",
            error="config_unwritable",
            hint=f"check the config with: {prog.word()} config show",
        )
    _say_switched(settings, _tick_now())


@app.command("status")
def cli_power_saver_status() -> None:
    """Whether power saver is on, its limits, rlx's share of the machine now, what it holds,
    lowered and paused, and what turning it off left undone."""
    settings = settings_service.power_saver_settings()
    now = power_saver.now_reading(settings=settings)
    machine = _machine()
    if get_state().json_output:
        typer.echo(json.dumps(_status_json(now, machine), default=str))
        return
    for line in _status_lines(now, machine):
        typer.echo(line)


def _tick_now() -> power_saver.Report | None:
    """One tick, as the switch now says; ``None`` when it failed (the next one tries), and on
    Windows, where no step applies (``power_saver.ticks_here``; status's steps line says so)."""
    if not power_saver.ticks_here():
        return None
    try:
        return power_saver.tick_power_saver(by=power_saver.CLI_TICK)
    except Exception as exc:  # the switch is saved: a running rlx takes it from there
        typer.echo(f"note: power saver's first tick failed ({type(exc).__name__}: {exc})", err=True)
        return None


def _say_switched(settings: PowerSaverSettings, report: power_saver.Report | None) -> None:
    if get_state().json_output:
        payload: dict[str, Any] = {
            "enabled": settings.enabled,
            "cpu_percent": settings.cpu_percent,
            "memory_percent": settings.memory_percent,
            "tick": None if report is None else report.said(),
        }
        before = power_saver.before_on_said(why=True) if settings.enabled else None
        if before is not None:
            payload["note"] = before
        typer.echo(json.dumps(payload))
        return
    if settings.enabled:
        typer.echo(
            f"Power saver is on: rlx keeps its agents to {settings.cpu_percent}% CPU and "
            f"{settings.memory_percent}% memory, as best it can."
        )
    elif report is not None and report.skipped == power_saver.ENFORCED_ELSEWHERE:
        # Its tick put nothing back: the state is still what the running rlx left, on.
        typer.echo(power_saver.off_elsewhere_said())
    elif report is not None and (report.state.kept_low or report.state.lowered):
        # Not "normal priority": the Now line below says what keeps a lower one (Linux's nice).
        typer.echo(
            "Power saver is off: nothing is held for it, and agents are back at normal priority "
            "but for the processes said below."
        )
    else:
        typer.echo("Power saver is off: agents run at normal priority, and nothing is held for it.")
    if report is not None:
        typer.echo(f"Now: {report.said()}.")
    typer.echo(f"See it with: {prog.word()} power-saver status")


def _machine() -> power_saver.Machine | None:
    try:
        return power_saver.this_machine()
    except Exception:  # labels without the machine's size
        return None


def _when(at: datetime | None) -> str | None:
    return None if at is None else at.astimezone().strftime("%H:%M")


def _ticked(now: power_saver.Now) -> str:
    """Who keeps to it: a tick a moment ago, or none."""
    if _ticking(now.state):
        return "kept to by a running rlx (its last tick was moments ago)"
    return (
        "no rlx is ticking it now: open rlx or start its service "
        f"({prog.word()} service start); until then spawns and gated runs are still held"
    )


def _ticking(state: power_saver.State) -> bool:
    """Whether a running rlx (the service, an asq) took a tick a moment ago: never this
    command's own (``power_saver.CLI_TICK``), which keeps to nothing once it ends."""
    return (
        state.measured_at is not None
        and state.ticked_by != power_saver.CLI_TICK
        and state.fresh(datetime.now(UTC))
    )


def _status_lines(now: power_saver.Now, machine: power_saver.Machine | None) -> list[str]:
    settings, state = now.settings, now.state
    word = prog.word()
    if settings.enabled:
        since = _when(state.since) if state.on else None
        head = "Power saver is on" + (f", since {since}" if since else "") + "."
    elif state.left_to_undo:
        head = "Power saver is off, with some of it not yet undone."
    else:
        head = f"Power saver is off. Turn it on: {word} power-saver on"
    cpu = f"{settings.cpu_percent}%"
    memory = f"{settings.memory_percent}%"
    if machine is not None:
        cpu, memory = (
            machine.cores_said(settings.cpu_percent),
            machine.memory_said(settings.memory_percent),
        )
    lines = [head, f"  CPU limit:     {cpu}", f"  Memory limit:  {memory}"]
    lines.append(f"  rlx now:       {now.usage.said() if now.usage else 'not measured'}")
    if settings.enabled:
        if now.over:
            why = now.verdict.why(now.usage, settings) if now.usage else "over"
            lines.append(f"  Over:          {why}")
            lines.append(
                "  Held:          new spawns (fleet capacity names power saver), and gated "
                "runs go one at a time"
            )
        else:
            lines.append("  Held:          nothing: rlx is under both limits")
        lines.append(f"  Lowered:       {len(state.lowered)} process(es) at background priority")
        if state.paused:
            for each in state.paused:
                lines.append(f"  Paused:        {each.label} (since {_when(each.at)})")
        else:
            lines.append("  Paused:        none")
        lines.append(f"  Enforced:      {_ticked(now)}")
    else:
        lines += _left_lines(state)
    if state.problem:
        lines.append(f"  Last problem:  {state.problem}")
    lines.append(f"  On this machine: {power_saver.steps_here()}")
    lines += [f"note: {line}" for line in settings.clamp_lines()]
    return lines


def _left_lines(state: power_saver.State) -> list[str]:
    """Off: what turning off left undone, which a running rlx tries again."""
    if not state.left_to_undo:
        return []
    lines = [f"  Still paused:  {each.label} (its resume failed)" for each in state.paused]
    if state.lowered:
        lines.append(
            f"  Still lowered: {len(state.lowered)} process(es) at background priority (put "
            "back once ps reads)"
        )
    if state.kept_low:
        lines.append(f"  Kept low:      {power_saver.kept_low_said(len(state.kept_low))}")
    lines.append(f"  Retried:       {power_saver.retry_said()}")
    return lines


def _status_json(now: power_saver.Now, machine: power_saver.Machine | None) -> dict[str, Any]:
    settings, state = now.settings, now.state
    return {
        "enabled": settings.enabled,
        "cpu_percent": settings.cpu_percent,
        "memory_percent": settings.memory_percent,
        "clamped": settings.clamp_lines(),
        "machine": None
        if machine is None
        else {"cpus": machine.cpus, "memory_kb": machine.total_kb},
        "usage": None if now.usage is None else now.usage.as_json(),
        "measured_here": now.measured,
        "over": {"cpu": now.verdict.cpu, "memory": now.verdict.memory_over, "any": now.over},
        "since": state.since.isoformat() if state.on and state.since else None,
        "lowered": len(state.lowered),
        "kept_low": len(state.kept_low),
        "paused": [each.as_json() for each in state.paused],
        "ticking": _ticking(state),
        "problem": state.problem,
        "left_to_undo": state.left_to_undo,
        "steps": power_saver.steps_here(),
    }
