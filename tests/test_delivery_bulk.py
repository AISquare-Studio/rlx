"""#20 regression net: bulk concurrent writes must not lose a confirmed write.

Single-call suites lie (the fixer notes on issue #19): the misrouting and
lying-success bugs only surfaced under many concurrent writers with reader
loops hammering the same store. This harness drives the REAL CLI from
processes of its own — 8 writers x 25 mixed writes against ONE shared isolated
``AISQUARE_HOME`` while time-boxed reader loops (the #19 repro signature)
run alongside — and holds the #20 delivery contract in bulk:

(a) every write that exited 0 and carried the success marker
    (``delivered: true``) is on the board EXACTLY once, via read-back;
(b) every dropped write exited nonzero with a machine-readable error and
    no success marker (at-least-once semantics: a failed confirm may still
    have committed, so absence is deliberately NOT asserted);
(c) zero ``aisquare serve --stdio`` daemons accumulate across the run
    (where the probe can tell ours from anyone else's: ``/proc``);
(d) the whole storm stays inside a CI-friendly time box;
(e) no more than ``MAX_DROPPED`` writes drop (none), so every write is
    confirmed: a lock convoy shows up here, as writes that gave up waiting
    on the store's lock, long before it shows up in (d). On Windows alone a
    write that gave up waiting on the lock is the runner's, and up to
    ``MAX_LOCKED_ON_WINDOWS`` of them pass (:func:`_why_the_drops_fail`); (a)
    and (b) still hold every write there.

What makes it a storm is writers meeting at the store's one lock, and what it cost was
starting Python: each write was a process of its own, about a second of import for the
tens of milliseconds it held the lock. So each writer and reader runs the CLI's entry point
again and again in one process (:class:`_WarmCli`), and starts one anew for a call in
``FRESH_EVERY``: the same eight writers and 200 writes, which meet at the lock as often or
more, for a quarter of the CPU. And on Linux, whose runners have four cores, the storm keeps
to half of them (:func:`_keep_to_half_the_cores`). Started anew for every call it held all
four for 160 s, and the tests beside it ran two to four times as long as elsewhere: one
page's took 48 s for its 18 s, and failed on its own 30 s wait (CI 50251050489).
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.paths import HOME_ENV_VAR
from aisquare.core.store import _DEFAULT_BUSY_MS
from tests.budgets import budget

WRITERS = 8
WRITES_PER_WRITER = 25
#: One call in this many starts a process of its own, as a person's shell and an agent's do:
#: 22 of the 200 writes, of every kind and all through the storm. The rest are run in their
#: writer's or reader's one process (:class:`_WarmCli`). Odd, so that a reader's two reads
#: take turns at it.
FRESH_EVERY = 9
READERS = 2
#: The CI budget for the whole storm, NOT the pathology detector. It is the clock
#: ``elapsed`` reads, from the readers' start to their end: the 200 writes, and the reads
#: made beside them. A hung call fails at ``_CLI_TIMEOUT``. A
#: lock convoy does not: a write that waits on the store's lock past its busy
#: timeout (:func:`_busy_ms`: the product's 5 s, 15 s on Windows) exits ``store_locked``,
#: so a convoy is a storm of loud drops inside both limits, and ``MAX_DROPPED`` is what
#: fails it (on Windows, ``MAX_LOCKED_ON_WINDOWS``: :func:`_why_the_drops_fail`). So this
#: box only has to hold what a healthy run costs on the slowest
#: machine that runs it.
#: Measured beside the storm it replaced, which started a process for each of its 280 calls,
#: in turn on the same four Linux cores: 23 s for that one's 53 s, 44 s of CPU for 184 s, on
#: 1.9 cores for 3.4. That one took up to 196 s on CI's Linux legs (46171646076) and had a box
#: of twice that, 400 s; this is half of it, as the storm takes under half the time. Under
#: pyproject's ``faulthandler_timeout`` (300 s) too, past which a test that only runs long
#: leaves every thread's stack in the log, as a hang does. The Windows leg is held to
#: ``budget(TIME_BOX_SECONDS)`` (tests/budgets.py), 600 s of its job's 25 minutes: barely a box
#: there, where the old storm took 86-195 s, so ``MAX_LOCKED_ON_WINDOWS`` (writes that gave up
#: on the lock), ``MAX_DROPPED`` (every other drop) and ``_CLI_TIMEOUT`` (90 s there, room for
#: a write that waits its 15 s for the lock twice) are what hold that leg.
TIME_BOX_SECONDS = 200.0
#: How many of the storm's 200 writes may drop: none. Measured on one Mac (#73),
#: three healthy storms dropped 0 of 200 (31-37 s in pytest's durations); in each
#: one's 265 write transactions, the longest wait for the store's lock was 6-10 ms
#: and the longest hold 10-29 ms, against its 5 s busy timeout. Made to convoy (a
#: sleep after ``BEGIN IMMEDIATE`` in ``SqliteStore.transaction``, so every write
#: holds the lock longer; no load), the storm dropped 18 writes at 0.25 s a write,
#: 61 at 0.5 s and 109 at 1 s, in 65, 96 and 124 s on the box's clock: inside the
#: box each time, and without this bound the 1 s convoy passed. The Linux and macOS legs hold
#: it at the product's own 5 s wait; the Windows leg holds it for every error but
#: ``store_locked``, which it holds to ``MAX_LOCKED_ON_WINDOWS`` (:func:`_why_the_drops_fail`).
MAX_DROPPED = 0
#: On the Windows leg alone, how many of the 200 writes may give up waiting on the store's lock
#: (``store_locked``, :func:`_drops_that_count`): a runner's slow flush made 15 of 200 at a 5 s
#: wait (CI 46959175185) and 9 at the leg's 15 s (CI 48846490954). A quarter of the storm is
#: over three times either, and far short of a store that refuses every write, which passed
#: the leg with no bound at all: 200 of 200 ``store_locked``, nothing confirmed for (a) to read
#: back, and every writer's shape intact (review of FL2b).
MAX_LOCKED_ON_WINDOWS = 50
_CLI_TIMEOUT = 30.0
"""Any single call outliving this, ``budget``-scaled (90 s on Windows), is already a failure.
``task add`` and ``task review`` take the store's write lock twice, so a write may wait twice
its busy timeout (:func:`_busy_ms`) before it gives up as ``store_locked``: 2 x 15 s on
Windows, which an unscaled 30 s cut short as a hung call, mislabelling a counted drop (review
of #755, MINOR 1). 2 x 5 s elsewhere leaves the 30 s its room."""


def _busy_ms() -> int:
    """How long each of the storm's writes waits on the store's lock before it gives up as
    ``store_locked``: the product's own default (``_DEFAULT_BUSY_MS``, 5 s), so a convoy in
    our code drops writes here as it would on a person's machine; on Windows,
    ``budget``-scaled (15 s), as every other clock in this suite is there.

    Each write holds the lock from its first statement through its COMMIT, and in WAL mode
    with SQLite's default ``synchronous=FULL`` that COMMIT flushes the WAL to the disk
    (``FlushFileBuffers`` on Windows) before the lock is let go. A loaded windows-latest
    runner stalls that for seconds: twenty small turn writes took p95 3375.5 ms in CI run
    40251283541 against 33.7 ms in 40039412881 (``test_metrics_usage``), and the storm that
    dropped 15 of 200 writes as ``store_locked`` (CI 46959175185, board #6815) took 189.9 s
    against its usual 86-143 s. One stalled holder past 5 s drops every writer queued behind
    it at once: the runner's stall, not a convoy of ours, which the Linux and macOS legs
    still fail at the product's 5 s.
    """
    return round(budget(_DEFAULT_BUSY_MS / 1000) * 1000)


@dataclass
class WriteResult:
    """One CLI write: what it tried to put on the board and how it ended."""

    kind: str  # note | task_add | task_review
    marker: str  # unique note text / task title / reviewed task id
    exit_code: int
    stdout: str
    stderr: str
    delivered: bool  # the --json success marker
    payload: dict[str, Any] | None


def _json_or_none(text: str) -> dict[str, Any] | None:
    try:
        loaded = json.loads(text)
    except json.JSONDecodeError:
        return None
    return loaded if isinstance(loaded, dict) else None


def _base_env(home: Path) -> dict[str, str]:
    """The shared-subprocess environment: one home, hermetic knobs, and the storm's wait on
    the store's lock (:func:`_busy_ms`)."""
    env = os.environ.copy()
    for knob in (
        "AISQUARE_TEAM",
        "AISQUARE_ROLE",
        "AISQUARE_TEAM_HUB",
        "AISQUARE_TEAM_DELTA",
        "AISQUARE_TEAM_LEASE_MIN",
        "AISQUARE_DB_BUSY_MS",
        "AISQUARE_SERVE_CLOSE_AFTER",
        "CLAUDE_CONFIG_DIR",
    ):
        env.pop(knob, None)
    env[HOME_ENV_VAR] = str(home)
    env["NO_COLOR"] = "1"
    env["AISQUARE_DB_BUSY_MS"] = str(_busy_ms())
    return env


def _cli(
    args: list[str], *, cwd: Path, env: dict[str, str], limit: float = _CLI_TIMEOUT
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "aisquare", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        encoding="utf-8",  # as rlx writes on Windows too, where text=True reads the code page
        timeout=budget(limit),
    )


_WARM_SCRIPT = """\
import io
import json
import sys
import traceback
from contextlib import redirect_stderr, redirect_stdout

from aisquare.cli.app import main

answers = sys.stdout
for asked in sys.stdin:
    sys.argv = ["aisquare", *json.loads(asked)]
    said = [io.TextIOWrapper(io.BytesIO(), encoding="utf-8", newline="") for _ in range(2)]
    code = 0
    with redirect_stdout(said[0]), redirect_stderr(said[1]):
        try:
            main(prog_name="aisquare")
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else int(exc.code is not None)
        except Exception:
            traceback.print_exc()
            code = 1
    for stream in said:
        stream.flush()
    texts = [stream.buffer.getvalue().decode("utf-8") for stream in said]
    print(json.dumps([code, *texts]), file=answers, flush=True)
"""


class _WarmCli:
    """The CLI in one process that stays: each call runs ``cli.app.main``, the entry point of
    ``python -m aisquare``, on its own arguments, and answers with the exit code and the output
    a process of its own would have ended with. Each command opens the store and closes it, as
    there; only Python and its imports are kept."""

    def __init__(self, *, cwd: Path, env: dict[str, str]) -> None:
        self._process = subprocess.Popen(
            [sys.executable, "-c", _WARM_SCRIPT],
            cwd=cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )

    def __enter__(self) -> _WarmCli:
        return self

    def __exit__(self, *_: object) -> None:
        self._process.kill()  # between two calls, or past the one that hung
        self._process.communicate()

    def __call__(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        process, limit = self._process, budget(_CLI_TIMEOUT)
        assert process.stdin is not None and process.stdout is not None
        hung = threading.Timer(limit, process.kill)
        hung.start()
        try:
            process.stdin.write(json.dumps(args) + "\n")
            process.stdin.flush()
            answer = process.stdout.readline()
        finally:
            hung.cancel()
        assert answer, f"no answer to {args}: the writer crashed, or hung for {limit:.0f} s"
        code, stdout, stderr = json.loads(answer)
        return subprocess.CompletedProcess(args, code, stdout, stderr)


def _keep_to_half_the_cores() -> None:
    """On Linux, this thread and every process it starts run on the first half of the cores
    this one may use, so the storm leaves the tests beside it the rest. A thread's own mask
    there, so nothing else of the suite is held to it; macOS and Windows have no such call."""
    if sys.platform == "linux":
        cores = sorted(os.sched_getaffinity(0))
        os.sched_setaffinity(0, cores[: max(1, len(cores) // 2)])


def _writer(index: int, *, project: Path, env: dict[str, str]) -> list[WriteResult]:
    """25 mixed writes: note → task add → review that task, repeating."""
    with _WarmCli(cwd=project, env=env) as warm:
        return _writes(index, warm=warm, fresh=partial(_cli, cwd=project, env=env))


_Cli = Callable[[list[str]], subprocess.CompletedProcess[str]]


def _writes(index: int, *, warm: _Cli, fresh: _Cli) -> list[WriteResult]:
    results: list[WriteResult] = []
    reviewable: str | None = None
    for turn in range(WRITES_PER_WRITER):
        shape = turn % 3
        cli = fresh if (index + turn) % FRESH_EVERY == 0 else warm
        if shape == 1:
            marker = f"bulk-task w{index} t{turn} {uuid.uuid4().hex[:8]}"
            proc = cli(["--json", "task", "add", marker])
            kind = "task_add"
        elif shape == 2 and reviewable is not None:
            marker = reviewable
            proc = cli(["--json", "task", "review", reviewable, "--note", "bulk verify"])
            kind = "task_review"
        else:
            marker = f"bulk-note w{index} t{turn} {uuid.uuid4().hex[:8]}"
            proc = cli(["--json", "note", marker])
            kind = "note"
        payload = _json_or_none(proc.stdout)
        delivered = payload is not None and payload.get("delivered") is True
        if kind == "task_add":
            reviewable = str(payload["id"]) if delivered and payload is not None else None
        elif kind == "task_review":
            reviewable = None  # each added task is reviewed at most once
        results.append(
            WriteResult(
                kind=kind,
                marker=marker,
                exit_code=proc.returncode,
                stdout=proc.stdout,
                stderr=proc.stderr,
                delivered=delivered,
                payload=payload,
            )
        )
    return results


def _every_write_confirmed() -> Counter[str]:
    """The kinds ``_writer`` writes when every write is confirmed: on each writer's turns,
    a note, a task add, then the review of that task (72, 64 and 64 at 8 x 25)."""
    shapes = ("note", "task_add", "task_review")
    return Counter(shapes[turn % 3] for _ in range(WRITERS) for turn in range(WRITES_PER_WRITER))


def _error_of(result: WriteResult) -> str:
    """A dropped write's machine-readable error code, e.g. ``store_locked``."""
    return str((_json_or_none(result.stdout) or {}).get("error"))


def _dropped_summary(dropped: list[WriteResult]) -> str:
    """The dropped writes by kind and error code, e.g. ``note store_locked x3``."""
    counts = Counter((result.kind, _error_of(result)) for result in dropped)
    return ", ".join(f"{kind} {error} x{n}" for (kind, error), n in sorted(counts.items()))


def _drops_that_count(dropped: list[WriteResult]) -> list[WriteResult]:
    """The dropped writes (e) holds to ``MAX_DROPPED``: every one, but on Windows none that
    gave up waiting on the store's lock (``store_locked``), which (b) has seen fail loudly and
    ``MAX_LOCKED_ON_WINDOWS`` bounds (:func:`_why_the_drops_fail`).

    Each of the storm's 328 write transactions (a note takes the write lock once, a task add
    and a review twice; the readers' ``board`` and ``task list`` never) holds the one lock
    through its COMMIT, which with ``synchronous=FULL`` waits for the WAL's flush to the disk.
    On a loaded windows-latest runner that flush takes seconds (twenty small writes, p95
    3375.5 ms in CI 40251283541 against 33.7 ms), so the lock is busy for most of the storm,
    and SQLite's busy handler polls rather than queues: a writer that has waited 14 s is no
    nearer the lock than one that just arrived. Waits past the storm's 15 s (:func:`_busy_ms`)
    follow from the runner alone: 15 of 200 writes at 5 s (CI 46959175185, 189.9 s), and 9 of
    200 at 15 s (CI 48846490954, 239.3 s), each a ``store_locked`` exit 1 with no receipt, and
    none a write that said it was delivered (FL2b). So the Linux and macOS legs, where the
    same transactions wait the product's 5 s, are what catch a lock convoy of ours; the
    Windows leg still fails any other error, and any confirmed write missing from the board
    (a)."""
    if sys.platform != "win32":
        return dropped
    return [result for result in dropped if _error_of(result) != "store_locked"]


def _why_the_drops_fail(dropped: list[WriteResult]) -> str | None:
    """(e)'s verdict on the storm's dropped writes: why they fail it, or None. Each counts
    against ``MAX_DROPPED`` (none), but on Windows one that gave up waiting on the store's lock
    counts against ``MAX_LOCKED_ON_WINDOWS`` instead (:func:`_drops_that_count`)."""
    writes = WRITERS * WRITES_PER_WRITER
    counted = _drops_that_count(dropped)
    if len(counted) > MAX_DROPPED:
        return (
            f"{len(counted)} of {writes} writes dropped ({_dropped_summary(counted)}); "
            f"a healthy storm drops {MAX_DROPPED}"
        )
    locked = len(dropped) - len(counted)
    if locked > MAX_LOCKED_ON_WINDOWS:
        return (
            f"{locked} of {writes} writes gave up waiting on the store's lock; a Windows "
            f"runner's slow flush accounts for {MAX_LOCKED_ON_WINDOWS} at most"
        )
    return None


def _shape_of(batch: list[WriteResult]) -> list[str]:
    """The kinds one writer's turns should have had, given which of its writes were confirmed:
    a note, a task add, then the review of that task when the add was confirmed and a note
    when it was not (``_writer``). With every write confirmed, the storm's whole count is
    :func:`_every_write_confirmed`."""
    shapes: list[str] = []
    for turn in range(len(batch)):
        added = turn > 0 and batch[turn - 1].kind == "task_add" and batch[turn - 1].delivered
        shapes.append(("note", "task_add", "task_review" if added else "note")[turn % 3])
    return shapes


def _reader(written: threading.Event, *, project: Path, env: dict[str, str]) -> int:
    """The #19 repro signature, a read loop beside the writers for as long as they write: how
    many reads it made. A short-lived process's read is time-boxed, and its failure swallowed
    (the shell's ``|| true``)."""
    reads = 0
    with _WarmCli(cwd=project, env=env) as warm:
        while not written.is_set():
            args = ["board"] if reads % 2 else ["--json", "task", "list"]
            if reads % FRESH_EVERY:
                warm(args)
            else:
                with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                    _cli(args, cwd=project, env=env, limit=5)
            reads += 1
    return reads


class _ProbeUnavailable(RuntimeError):
    """This platform cannot answer "whose daemon is that?"."""


def _stdio_daemon_pids(home: Path) -> list[int]:
    """PIDs of ``aisquare serve --stdio`` daemons belonging to ``home``.

    The obvious version of this — ``pgrep -fc "aisquare serve --stdio"`` —
    counts the wrong things, in two ways that both fired in practice:

    1. It is MACHINE-GLOBAL. Another checkout running its own suite has its own
       daemons, and they are not this test's business. With several sessions on
       one box the count moves under you and the assertion fails for a reason
       that has nothing to do with the code under test.
    2. ``-f`` matches the whole command line as a STRING, so any process that
       merely mentions the phrase matches — including the shell that runs the
       probe. Measured: two matches with no daemon running at all.

    So both questions are asked properly. Is it really a daemon: ``serve`` and
    ``--stdio`` must appear as separate entries in argv, which a shell holding
    the phrase as one argument can never satisfy. And is it OURS: the process
    environment must carry this test's ``AISQUARE_HOME``.

    Both answers come from ``/proc``, so this is Linux-only. It raises
    rather than silently counting nothing, because an assertion that cannot
    observe its subject is worse than one that is merely awkward: the storm
    leaves out the one check that needs it, and runs the rest.
    """
    if not Path("/proc").is_dir():
        raise _ProbeUnavailable("/proc is required to tell our daemons from anyone else's")
    found: list[int] = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            argv = [a for a in (entry / "cmdline").read_bytes().split(b"\0") if a]
            if b"serve" not in argv or b"--stdio" not in argv:
                continue
            environ = (entry / "environ").read_bytes().split(b"\0")
        except OSError:
            continue  # the process exited between listdir and read; not ours to mourn
        if f"{HOME_ENV_VAR}={home}".encode() in environ:
            found.append(int(entry.name))
    return found


@pytest.mark.parametrize(
    ("platform", "waits"), [("linux", "5000"), ("darwin", "5000"), ("win32", "15000")]
)
def test_the_storm_waits_on_the_lock_as_the_product_does_and_longer_on_windows_alone(
    platform: str, waits: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The storm's writes wait on the store's lock for the product's own 5 s, so the Linux
    and macOS legs fail a lock convoy of ours where a person's machine would drop writes.
    Only the Windows leg waits ``budget``'s three times that: its runner stalls one commit's
    flush for seconds, and the writers queued behind it dropped as ``store_locked`` (CI2,
    :func:`_busy_ms`)."""
    monkeypatch.setattr(sys, "platform", platform)
    assert _base_env(tmp_path)["AISQUARE_DB_BUSY_MS"] == waits


@pytest.mark.parametrize(("platform", "seconds"), [("linux", 30), ("darwin", 30), ("win32", 90)])
def test_a_call_has_room_to_wait_on_the_lock_twice_before_it_counts_as_hung(
    platform: str, seconds: float, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``task add`` and ``task review`` take the write lock twice, so one call may wait twice
    its busy timeout before it exits ``store_locked``. ``_CLI_TIMEOUT`` leaves room for that on
    every leg, so a convoy is counted as a drop, never mislabelled a hung call (review of #755,
    MINOR 1: an unscaled 30 s on Windows was exactly 2 x 15 s)."""
    monkeypatch.setattr(sys, "platform", platform)
    asked: dict[str, Any] = {}

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        asked.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    _cli(["note", "x"], cwd=tmp_path, env=_base_env(tmp_path))
    assert asked["timeout"] == seconds
    assert asked["timeout"] > 2 * int(_base_env(tmp_path)["AISQUARE_DB_BUSY_MS"]) / 1000


@pytest.mark.parametrize(
    ("args", "code"),
    [
        (["--version"], 0),
        (["--json", "task", "list"], 0),
        (["--json", "task", "show", "nothing"], 1),
        (["--json", "task", "nothing"], 2),
    ],
)
def test_a_warm_call_answers_as_a_process_of_its_own_does(
    args: list[str], code: int, tmp_path: Path
) -> None:
    """:class:`_WarmCli` is the storm's stand-in for a process a call, so it says what one
    would: the exit code, stdout and stderr, and the same again on its second call."""
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    where: dict[str, Any] = {"cwd": tmp_path / "repo", "env": _base_env(tmp_path / "home")}
    assert _cli(["team", "on"], **where).returncode == 0
    alone = _cli(args, **where)
    assert alone.returncode == code, alone.stdout + alone.stderr
    with _WarmCli(**where) as warm:
        for answer in (warm(args), warm(args)):
            assert (answer.returncode, answer.stdout, answer.stderr) == (
                alone.returncode,
                alone.stdout,
                alone.stderr,
            )


def test_a_warm_call_that_hangs_fails_its_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ended at ``_CLI_TIMEOUT`` and said, as a process of its own is: never a storm that
    waits for good."""
    monkeypatch.setattr(sys.modules[__name__], "_WARM_SCRIPT", "import time; time.sleep(60)")
    monkeypatch.setattr(sys.modules[__name__], "_CLI_TIMEOUT", 0.2)
    with (
        _WarmCli(cwd=tmp_path, env=_base_env(tmp_path)) as warm,
        pytest.raises(AssertionError, match=r"no answer to \['note', 'x'\]"),
    ):
        warm(["note", "x"])


def test_the_storm_keeps_to_half_the_cores_and_leaves_the_suite_all_of_them() -> None:
    """Its threads and the processes they start, and nothing else of this one."""
    if sys.platform != "linux":
        pytest.skip("only Linux gives a thread its own cores")
    count = "import os; print(len(os.sched_getaffinity(0)))"
    mine = os.sched_getaffinity(0)
    with ThreadPoolExecutor(1, initializer=_keep_to_half_the_cores) as pool:
        storms = pool.submit(subprocess.check_output, [sys.executable, "-c", count], text=True)
        assert int(storms.result()) == max(1, len(mine) // 2)
    assert os.sched_getaffinity(0) == mine


def _write(kind: str, *, error: str | None = None) -> WriteResult:
    """One of the storm's writes: confirmed, or dropped with ``error``."""
    if error is None:
        return WriteResult(kind, kind, 0, '{"delivered": true}', "", True, {"delivered": True})
    return WriteResult(kind, kind, 1, json.dumps({"error": error}), "", False, {"error": error})


@pytest.mark.parametrize(
    ("platform", "counted"),
    [
        ("linux", ["note", "task_add", "task_review"]),
        ("darwin", ["note", "task_add", "task_review"]),
        ("win32", ["task_review"]),
    ],
)
def test_a_write_that_gave_up_on_the_lock_is_a_drop_on_every_leg_but_windows(
    platform: str, counted: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """(e) holds the Linux and macOS legs to ``MAX_DROPPED`` for every dropped write, so a lock
    convoy of ours fails there at the product's 5 s. On Windows a write that gave up waiting
    on the lock (``store_locked``) is the runner's flush, 9 of 200 at 15 s in CI 48846490954,
    none of them confirmed; any other error still counts there (FL2b,
    :func:`_drops_that_count`)."""
    monkeypatch.setattr(sys, "platform", platform)
    dropped = [
        _write("note", error="store_locked"),
        _write("task_add", error="store_locked"),
        _write("task_review", error="delivery_unconfirmed"),
    ]
    assert [result.kind for result in _drops_that_count(dropped)] == counted


@pytest.mark.parametrize(
    ("platform", "locked", "fails"),
    [
        ("win32", 0, False),
        ("win32", 9, False),
        ("win32", MAX_LOCKED_ON_WINDOWS, False),
        ("win32", MAX_LOCKED_ON_WINDOWS + 1, True),
        ("win32", WRITERS * WRITES_PER_WRITER, True),
        ("linux", 1, True),
        ("darwin", 1, True),
    ],
)
def test_on_windows_a_few_writes_may_give_up_on_the_lock_and_most_may_not(
    platform: str, locked: int, fails: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A few ``store_locked`` drops pass the Windows leg, as many as a slow runner made (15 and
    9 of 200 in CI), up to ``MAX_LOCKED_ON_WINDOWS``. Past it the storm fails, as a store that
    refused all 200 writes failed nothing before the bound (review of FL2b). Every other leg
    fails the first (:func:`_why_the_drops_fail`)."""
    monkeypatch.setattr(sys, "platform", platform)
    kinds = ["note", "task_add", "note"] * WRITES_PER_WRITER * WRITERS
    dropped = [_write(kind, error="store_locked") for kind in kinds[:locked]]
    failed = _why_the_drops_fail(dropped)
    assert (failed is not None) is fails, failed
    if fails and platform == "win32":
        assert f"{locked} of {WRITERS * WRITES_PER_WRITER} writes gave up" in str(failed)


def test_on_windows_any_other_drop_still_fails_beside_a_few_that_gave_up_on_the_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The bound on ``store_locked`` lends nothing to any other error: one write dropped
    unconfirmed fails the Windows leg beside nine that gave up on the lock."""
    monkeypatch.setattr(sys, "platform", "win32")
    dropped = [_write("note", error="store_locked")] * 9
    dropped.append(_write("task_review", error="delivery_unconfirmed"))
    assert _why_the_drops_fail(dropped) == (
        "1 of 200 writes dropped (task_review delivery_unconfirmed x1); a healthy storm drops 0"
    )


def test_a_writers_shape_follows_which_of_its_task_adds_were_confirmed() -> None:
    """A writer reviews each task it added once the add is confirmed, and writes a note on that
    turn when it was not (``_writer``). So a storm with drops keeps its shape, and a writer
    that stopped reviewing its tasks still breaks it (:func:`_shape_of`)."""
    kinds = ["note", "task_add", "task_review"] * 9
    whole = [_write(kind) for kind in kinds[:WRITES_PER_WRITER]]
    assert _shape_of(whole) == kinds[:WRITES_PER_WRITER]
    assert sum((Counter(_shape_of(whole)) for _ in range(WRITERS)), Counter()) == (
        _every_write_confirmed()
    )
    dropped_add = [_write("note"), _write("task_add", error="store_locked"), _write("note")]
    assert _shape_of(dropped_add) == ["note", "task_add", "note"]
    never_reviewed = [_write("note"), _write("task_add"), _write("note")]
    assert _shape_of(never_reviewed) != [result.kind for result in never_reviewed]


def test_bulk_concurrent_writes_never_lose_a_confirmed_write(tmp_path: Path) -> None:
    home = tmp_path / "shared-home"
    project = tmp_path / "repo"
    (project / ".git").mkdir(parents=True)
    env = _base_env(home)

    activated = _cli(["team", "on"], cwd=project, env=env)
    assert activated.returncode == 0, activated.stderr

    # Without /proc (Windows) only the leak check (c) is left out. This skipped
    # the whole storm there, so (a), (b), (d) and the Python reader port never
    # ran on the Windows lane while the CHANGELOG said the storm was ported
    # (final review of #203, tests-ci TC2).
    try:
        daemons_before: list[int] | None = _stdio_daemon_pids(home)
    except _ProbeUnavailable:
        daemons_before = None
    started = time.monotonic()
    written = threading.Event()
    with ThreadPoolExecutor(WRITERS + READERS, initializer=_keep_to_half_the_cores) as pool:
        readers = [pool.submit(_reader, written, project=project, env=env) for _ in range(READERS)]
        try:
            batches = list(pool.map(partial(_writer, project=project, env=env), range(WRITERS)))
        finally:
            written.set()
        reads = [reader.result() for reader in readers]
    elapsed = time.monotonic() - started

    results = [result for batch in batches for result in batch]
    assert len(results) == WRITERS * WRITES_PER_WRITER
    assert all(reads), "control: every reader read while the writers wrote"

    # The success marker and the exit code must always agree — an exit-0
    # write without a receipt (or a receipt on a failed write) is exactly
    # the lying-success class this harness exists to catch.
    for result in results:
        assert (result.exit_code == 0) == result.delivered, (
            result.kind,
            result.marker,
            result.exit_code,
            result.stdout,
            result.stderr,
        )

    confirmed = [result for result in results if result.exit_code == 0]
    dropped = [result for result in results if result.exit_code != 0]

    # (b) dropped writes failed loudly: machine-readable error, no marker.
    for result in dropped:
        failure = _json_or_none(result.stdout)
        assert failure is not None and "error" in failure, (result.kind, result.stdout)
        assert "✓" not in result.stdout + result.stderr

    # Read back the whole board through fresh CLI calls.
    log = _cli(["--json", "team", "log", "--limit", "5000"], cwd=project, env=env)
    assert log.returncode == 0, log.stderr
    events: list[dict[str, Any]] = json.loads(log.stdout)
    note_texts = [event["payload"]["text"] for event in events if event["kind"] == "team.note"]
    reviewed_ids = [
        event["payload"]["task_id"] for event in events if event["kind"] == "team.task_review"
    ]
    listing = _cli(["--json", "task", "list"], cwd=project, env=env)
    assert listing.returncode == 0, listing.stderr
    tasks: list[dict[str, Any]] = json.loads(listing.stdout)
    titles = [task["title"] for task in tasks]
    status_by_id = {task["id"]: task["status"] for task in tasks}

    # (a) every confirmed write is on the board EXACTLY once.
    for result in confirmed:
        if result.kind == "note":
            assert note_texts.count(result.marker) == 1, result.marker
        elif result.kind == "task_add":
            assert titles.count(result.marker) == 1, result.marker
        else:  # task_review
            assert reviewed_ids.count(result.marker) == 1, result.marker
            assert status_by_id[result.marker] == "review"

    # (e) ...and a healthy storm drops none. A write that waits on the store's lock past its
    # busy timeout (`_busy_ms`, 5 s; 15 s on Windows) gives up as `store_locked`: loudly, so
    # (b) passes it, and inside both `_CLI_TIMEOUT` and the time box. So a lock convoy fails
    # here or nowhere (MAX_DROPPED); on Windows, where a runner's slow flush makes a few,
    # past MAX_LOCKED_ON_WINDOWS (`_why_the_drops_fail`). Asked after (a), so a storm that
    # drops writes still shows that none it confirmed was lost (FL2b: 9 drops on Windows, and
    # (a) never ran).
    failed = _why_the_drops_fail(dropped)
    assert failed is None, f"{failed}, in {elapsed:.1f}s"
    # Each writer kept the storm's shape: its notes, its task adds, and the review of each task
    # it added. A writer that stopped reviewing its tasks (its turns quietly becoming notes)
    # fails here, whichever of its writes dropped; with none dropped, the whole storm was
    # confirmed.
    for batch in batches:
        assert [result.kind for result in batch] == _shape_of(batch), _dropped_summary(dropped)
    if not dropped:
        assert Counter(result.kind for result in confirmed) == _every_write_confirmed()

    # (c) the storm strands no stdio daemons OF OURS. Scoped to this test's
    # home, so a sibling checkout running its own suite cannot fail this.
    if daemons_before is not None:
        assert _stdio_daemon_pids(home) == daemons_before

    # (d) bounded runtime — the whole point is that this stays in CI.
    assert elapsed < budget(TIME_BOX_SECONDS), f"bulk run took {elapsed:.1f}s"


# ── the probe itself ─────────────────────────────────────────────────────────
#
# A leak detector nobody trusts is worse than none: it costs a re-run to
# dismiss, and it teaches the team to dismiss failures. So the probe is tested
# from both ends — it must not see what is not ours, and it must still see a
# real leak.
#
# Both ends are asserted against `/proc`, `/bin/sh` and `pgrep`, so they are
# Linux-only — not by preference but by construction: telling OUR daemon from a
# sibling checkout's needs each process's ENVIRONMENT, and Win32_Process does
# not carry it (only the command line). The storm above runs everywhere and
# leaves out only its own leak check (c) when the probe raises
# `_ProbeUnavailable`, so nothing silently asserts against a probe that cannot
# see.

_needs_proc = pytest.mark.skipif(not Path("/proc").is_dir(), reason="the daemon probe reads /proc")


@_needs_proc
def test_the_probe_ignores_a_shell_that_merely_mentions_the_daemon(tmp_path: Path) -> None:
    """The self-match that made the old probe flaky, reproduced deliberately.

    ``pgrep -f`` matches a command line as a string, so a shell holding the
    phrase — a grep, a comment, this very test's own harness — counted as a
    daemon. Requiring ``serve`` and ``--stdio`` as SEPARATE argv entries is
    what makes that impossible: a shell carries the whole phrase as one
    argument and can never satisfy it.
    """
    home = tmp_path / "home"
    home.mkdir()
    # `sleep 30; :` rather than `sleep 30`, and the trailing no-op is the whole
    # point. Given a script that is ONE command, dash execs it and the shell's
    # own argv — the part carrying the phrase — is replaced: /proc/<pid>/cmdline
    # reads `sleep 30`, `pgrep -f` cannot match it, and the decoy stops being a
    # false positive, so this test fails while asserting its own setup. Whether
    # it fails is a race between pgrep and the exec, which is why it passed on
    # CI and not on a developer's box. A second command makes the optimisation
    # illegal, so the shell survives holding its argv.
    decoy = subprocess.Popen(
        ["/bin/sh", "-c", "sleep 30; :  # aisquare serve --stdio"],
        env={**os.environ, HOME_ENV_VAR: str(home)},
    )
    try:
        # The old probe's own matcher would have found it; ours must not.
        naive = subprocess.run(
            ["pgrep", "-f", "aisquare serve --stdio"], capture_output=True, text=True
        )
        assert str(decoy.pid) in naive.stdout.split(), "the decoy must be a real false positive"

        assert _stdio_daemon_pids(home) == [], "a shell is not a daemon"
    finally:
        decoy.kill()
        decoy.wait(timeout=10)


@_needs_proc
def test_the_probe_still_catches_a_daemon_that_is_really_ours(tmp_path: Path) -> None:
    """And it must still fail the storm if a daemon genuinely leaks.

    A probe that can no longer detect the leak is worse than a flaky one — it
    reports green forever. So this starts a REAL ``aisquare serve --stdio``
    under this test's home and asserts the probe sees exactly it, then that it
    stops seeing it once the daemon is gone.
    """
    home = tmp_path / "home"
    home.mkdir()
    env = _base_env(home)
    daemon = subprocess.Popen(
        [sys.executable, "-m", "aisquare", "serve", "--stdio"],
        cwd=str(tmp_path),
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:  # no sleep-to-green: poll the fact itself
            if _stdio_daemon_pids(home) == [daemon.pid]:
                break
        assert _stdio_daemon_pids(home) == [daemon.pid], "a real daemon of ours must be seen"

        # …and it is scoped: another home does not see our daemon.
        other = tmp_path / "someone-else"
        other.mkdir()
        assert _stdio_daemon_pids(other) == []
    finally:
        daemon.kill()
        daemon.wait(timeout=10)
    assert _stdio_daemon_pids(home) == [], "and it stops counting once the daemon is gone"
