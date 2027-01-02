"""``rlx move-home --to FOLDER``: rlx's files in a folder the person chose (0.10.8).

On a machine without any, a new home there (what the installer asks for); for files that are there
again, ``~/.rlx`` led to them; on any other, the move (``services.home_change``): said first with
what it takes, asked at a terminal, and stopped by Ctrl-C while it copies. App settings hands over
to this command, as the terminal shows how far it is.
"""

from __future__ import annotations

import contextlib
import os
import signal
import time
from collections.abc import Callable, Iterator
from typing import Self

import typer

from aisquare.cli.common import fail
from aisquare.core import home_away, paths, selfcli
from aisquare.core import program as prog
from aisquare.core.console import stderr_console, stdout_console
from aisquare.core.state import get_state
from aisquare.services import home_change, home_copy, home_forecast, home_place
from aisquare.services.home_place import PlaceRefused, shown_bytes


def _say_line(text: str) -> None:
    stdout_console().print(text, markup=False, highlight=False)


def move_to(
    folder: str, *, yes: bool, dry_run: bool, tidy_first: bool, reopen: bool, asks: bool
) -> None:
    """The move itself, for a home that is there. ``asks``: somebody is at the terminal."""
    from aisquare.services import project_trust

    json_output = get_state().json_output
    if project_trust.run_by_an_agent() and not dry_run:
        fail(
            "rlx's files are moved by you, not by an agent: open App settings, User preferences",
            error="home_move_refused",
        )
    with _reopened(reopen):
        try:
            if not dry_run:
                home_change.finish_what_broke_off(_says_unless_json(json_output))
            home_change.look_before_moving(folder)
            if tidy_first and not dry_run:
                _free_first(json_output)
            size = _count_what_goes(json_output)
            forecast = home_forecast.forecast(
                home_change.look_before_moving(folder, needs=size.bytes), size
            )
        except PlaceRefused as exc:
            fail(f"rlx's files were not moved: {exc.reason}", error="home_move_refused")
        except KeyboardInterrupt:
            fail("stopped: nothing changed", error="home_move_stopped")
        if dry_run and json_output:
            _print_json(_plan_in_json(forecast))
            return
        if not json_output and not (yes and reopen):
            _say_line(f"rlx moves its files out of {paths.shown(forecast.change.source)}.")
            for line in forecast.in_words():
                _say_line(f"  {line}")
        if dry_run:
            return
        if forecast.pauses.blocked:
            fail(
                f"rlx's files were not moved: {forecast.pauses.blocked[0]}",
                error="home_move_refused",
            )
        if not yes:
            if not asks or json_output:
                fail(
                    "rlx's files were not moved: it asks first. Run it at a terminal, or with "
                    "--yes",
                    error="home_move_unconfirmed",
                )
            if not typer.confirm("Move them?", default=False):
                _say_line("nothing changed")
                return
        _make_the_move(folder, forecast, json_output)


def _make_the_move(folder: str, forecast: home_forecast.Forecast, json_output: bool) -> None:
    size = forecast.size
    with _ends_gently() as stopped, _Shown(size, quiet=json_output) as shown:
        try:
            changed = home_change.change_home(
                folder,
                needs=size.bytes,
                say=shown.say_the_step,
                progress=shown.show_how_far,
                stop=stopped,
            )
        except home_change.ChangeStopped:
            shown.stop_showing()
            fail("stopped: nothing changed", error="home_move_stopped")
        except PlaceRefused as exc:
            shown.stop_showing()
            fail(f"rlx's files were not moved: {exc.reason}", error="home_move_refused")
        except home_change.DiskGoneBehindIt as exc:
            shown.stop_showing()
            fail(exc.reason, error="home_away")
        except home_change.ChangeFailed as exc:
            shown.stop_showing()
            for line in exc.resumed if not json_output else ():
                _say_line(line)
            fail(
                f"rlx's files were not moved, and are as they were: {exc.reason}",
                error="home_move_failed",
            )
    if json_output:
        _print_json(
            {
                "moved": True,
                "folder": str(changed.folder),
                "older": None if changed.before_is_gone else str(changed.before),
                "other_disk": changed.other_disk,
                "left_out": changed.left_out.count,
                "notes": changed.notes,
                "resumed": changed.resumed,
            }
        )
        return
    _say_line(f"✓ rlx keeps its files in {paths.shown(changed.folder)}.")
    for line in (*changed.notes, *changed.resumed):
        _say_line(f"  {line}")
    if changed.left_out.count:
        _say_line(
            f"  {changed.left_out.count} files of the cache could not be read and stay behind."
        )
    if changed.left_out.pipes:
        named = ", ".join(changed.left_out.pipes[: home_copy.NAMED_AT_MOST])
        _say_line(f"  Named pipes are not copied, and stay behind: {named}.")
    if not changed.before_is_gone:
        _say_line(f"  {paths.shown(changed.before)} has them as they were.")
        _say_line("  Delete it in App settings once all is well.")
    if changed.other_disk:
        _say_line("  Quit rlx and stop its agents before you take that disk out.")


def _plan_in_json(forecast: home_forecast.Forecast) -> dict[str, object]:
    return {
        "dry_run": True,
        "from": str(forecast.change.source),
        "folder": str(forecast.change.folder),
        "other_disk": forecast.change.other_disk,
        "bytes": forecast.size.bytes,
        "files": forecast.size.files,
        "free": forecast.change.free,
        "seconds": round(forecast.seconds),
        "pauses": forecast.pauses.said(),
        "blocked": list(forecast.pauses.blocked),
    }


def _print_json(payload: dict[str, object]) -> None:
    import json

    typer.echo(json.dumps(payload, separators=(",", ":")))


def _says_unless_json(json_output: bool) -> Callable[[str], None]:
    return (lambda line: None) if json_output else _say_line


def _free_first(json_output: bool) -> None:
    """What Tidy frees by its own rules, before there is anything to copy."""
    from aisquare.services import tidy

    with _Status("freeing what nobody uses any more…", quiet=json_output):
        report = tidy.apply(tidy.plan(size_kept=False))
    _says_unless_json(json_output)(f"freed {shown_bytes(report.bytes)} first")


def _count_what_goes(json_output: bool) -> home_forecast.Size:
    with _Status("counting your files…", quiet=json_output) as status:
        return home_forecast.count_files(
            paths.aisquare_home().resolve(),
            said=lambda size: status.show_now(
                f"counting your files… {shown_bytes(size.bytes)} so far"
            ),
        )


class _Status:
    """One line at a terminal that says what goes on, and the lines that stay, above it."""

    def __init__(self, text: str, *, quiet: bool) -> None:
        console = stderr_console()
        self._quiet, self._console = quiet, console
        live = not quiet and console.is_terminal
        self._live = console.status(text) if live else None

    def __enter__(self) -> Self:
        if self._live is not None:
            self._live.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.stop_showing()

    def stop_showing(self) -> None:
        if self._live is not None:
            self._live.stop()
            self._live = None

    def show_now(self, text: str) -> None:
        if self._live is not None:
            self._live.update(text)

    def say_for_good(self, text: str) -> None:
        if self._live is not None:
            self._console.print(text, markup=False, highlight=False)
        elif not self._quiet:
            _say_line(text)


class _Shown(_Status):
    """How far the move is: one line that changes while it copies, then a line for each step."""

    def __init__(self, size: home_forecast.Size, *, quiet: bool) -> None:
        super().__init__("copying…", quiet=quiet)
        self._size = size
        self._began = time.monotonic()
        self._copying = True

    def say_the_step(self, text: str) -> None:
        self._copying = text.startswith("copying")
        self.say_for_good(text)
        if not self._copying:
            self.show_now("please wait: this part is short, and is not stopped halfway")

    def show_how_far(self, done: home_copy.Progress) -> None:
        if not self._copying:
            return
        whole, took = max(self._size.bytes, 1), time.monotonic() - self._began
        part = min(done.bytes / whole, 1.0)
        left = ""
        if part > 0.02 and took > 3:
            left = f", {home_forecast.how_long(took / part - took)} left"
        self.show_now(
            f"copied {shown_bytes(done.bytes)} of {shown_bytes(whole)}{left}. Ctrl-C stops it, "
            "and nothing has changed by then"
        )


@contextlib.contextmanager
def _ends_gently() -> Iterator[Callable[[], bool]]:
    """A closed terminal or a stop of the process ends the copy as Ctrl-C does: with what was
    copied taken away again."""
    asked: list[int] = []
    before = {}
    for name in ("SIGHUP", "SIGTERM"):
        if hasattr(signal, name):
            number = signal.Signals[name]
            before[number] = signal.signal(number, lambda got, _frame: asked.append(got))
    try:
        yield lambda: bool(asked)
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


@contextlib.contextmanager
def _reopened(reopen: bool) -> Iterator[None]:
    """The app again after it, which handed the terminal over, whatever came of it."""
    try:
        yield
    finally:
        if reopen and not get_state().json_output and home_away.why_no_home() is None:
            _open_again()


def _open_again() -> None:
    try:
        input("Press Enter to go back to rlx ")
    except (EOFError, KeyboardInterrupt):
        return
    try:
        selfcli.exec_self(["ui"])
    except OSError as exc:
        _say_line(f"rlx could not be opened again ({exc}). Type `{prog.word()}` to open it.")


def has_a_home() -> bool:
    """Whether there is a home to move, rather than one to make or to lead to again."""
    if home_away.why_no_home() is not None or paths.home_variable() is not None:
        return False
    return paths.home_of()[0].is_dir()


def target_is_home(folder: str) -> bool:
    """Whether the person named the folder the files are in already: nothing to do, and no fault.
    ``~/.rlx`` named while it leads elsewhere is the way back."""
    try:
        chosen = home_place.chosen_folder(folder)
        wanted = home_place.own_folder_in(chosen)
    except PlaceRefused:
        return False
    if os.path.normpath(chosen) == str(home_change.plain_home()):
        return not os.path.islink(chosen)
    return str(wanted) == str(paths.home_of()[0].resolve())
