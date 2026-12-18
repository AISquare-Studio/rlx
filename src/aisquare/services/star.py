"""The star engine (ST1, 0.10.3): now and then, at a good moment, rlx asks for a GitHub star.

The owner's ask, condensed: find out through ``gh`` whether the person starred rlx; if so, keep
a hidden flag and never ask; if not, ask at a few good moments, in a calm toast with one button
that stars rlx through ``gh`` when it is logged in and opens rlx's GitHub page otherwise; a
dismissed ask rests 8 days, then comes back at the next good moment.

What lives here, and what the app (``cli.ui.star_ask``) does with it:

- **The state**, :class:`StarState`, in ``star.json`` at the home's top (``paths.star_state_path``):
  written whole by ``core.atomic``'s rename, read as fresh when it cannot be read, and never a
  reason to fail. Nothing of it, nor any answer of ``gh``'s, goes anywhere but this file: no
  telemetry, no rlx or AISquare endpoint.
- **GitHub, through ``gh`` alone** (:data:`_gh`, the one way out, which tests replace as they
  replace ``services.github_prs._gh``): :func:`ask_github` asks whether rlx is starred, and
  :func:`star_on_github` stars it, each on ``github.com`` whatever ``GH_HOST`` names, with no
  prompt, no pager and no update notice, :data:`GH_TIMEOUT` at most. Always off the UI thread.
- **When it may ask**, :func:`why_not`: every rule the contract lists, as reasons a person can
  read (``rlx star status`` prints them), none when it may.
- **What a click does**, :func:`star_clicked`, and what an ask that went unanswered does,
  :func:`snooze_ask`.

The four good moments (``cli.ui.star_ask``): a win, a task reaching done once
:data:`WINS_BEFORE_ASK` have since rlx first saw this home; rlx just updated; a calm moment,
every agent at rest (waiting, or exited) after :data:`CALM_AFTER_WORK` of work; and the
:data:`DAYS_BEFORE_ASK`\\ th distinct day rlx was opened. Each has its own words (:data:`WORDS`).

It is never a need (RELAX): no bell, no needs-you lane, no phone push, no OS notification, no
sound, no tray badge. Just the toast, top-right with the others.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, fields
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from aisquare.core import atomic, paths
from aisquare.core.spawn import untraced_env

REPO = "AISquare-Studio/rlx"
"""rlx's repository on GitHub, public: the one thing the engine ever stars."""

HOST = "github.com"
"""The one host ``gh`` is asked about, whatever ``GH_HOST`` names (an Enterprise host has no
rlx to star)."""

PAGE = f"https://{HOST}/{REPO}"
"""rlx's page, opened when ``gh`` cannot star it."""

STARRED_PATH = f"/user/starred/{REPO}"
"""GitHub's endpoint for whether the signed-in user starred rlx (GET) and for starring it (PUT)."""

GH_TIMEOUT = 10.0
"""Seconds one ``gh`` call may take before it is given up on: then it cannot tell."""

GH_ENV = {"GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1", "GH_PAGER": "cat"}
"""What every ``gh`` call runs with, beside ``untraced_env``'s: it never prompts, never pages,
never says a newer ``gh`` is out."""

CHECK_EVERY = timedelta(days=1)
"""How often ``gh`` is asked whether rlx is starred, at most: once a day, and only when an ask
is about to show."""

FIRST_ASK_AFTER = timedelta(days=2)
"""How long after rlx first saw this home it may ask at all."""

START_WAIT = timedelta(minutes=2)
"""How long after the app opens it may ask (all but :data:`UPDATED`, which follows the update's
own note)."""

SNOOZE = timedelta(days=8)
"""How long an ask closed or left to time out rests before the next good moment may ask again."""

PAGE_REST = timedelta(days=30)
"""How long after its page was opened rlx asks no more. After it, only when ``gh`` says it is
not starred; when ``gh`` still cannot tell, never again (it is taken as starred)."""

CALM_AFTER_WORK = timedelta(minutes=30)
"""How much agent work an app run has seen before its agents coming to rest is a calm moment."""

WINS_BEFORE_ASK = 3
"""How many tasks have reached done since rlx first saw this home before one more is a win."""

DAYS_BEFORE_ASK = 5
"""The distinct day rlx was opened on that is a good moment by itself: the 5th."""

ASK_SECONDS = 30.0
"""How long the ask stays, its time stopped while the pointer is over it."""

AFTER_NOTE_SECONDS = 10.0
"""How long after the update's own note has gone :data:`UPDATED`'s ask may show."""

Trigger = Literal["win", "updated", "calm", "days"]
"""The good moments: a task done (T1), rlx updated (T2), a calm fleet (T3), the 5th day (T4)."""

WIN: Trigger = "win"
UPDATED: Trigger = "updated"
CALM: Trigger = "calm"
DAYS: Trigger = "days"

WORDS: dict[Trigger, str] = {
    WIN: (
        "Your fleet just finished another task. If rlx saves you time, a star on GitHub "
        "helps a lot."
    ),
    UPDATED: "rlx just got an update. Loving it? A star on GitHub helps a lot.",
    CALM: "All quiet: your agents are done for now. Loving rlx? A star on GitHub helps a lot.",
    DAYS: "Loving rlx? A star on GitHub helps a lot.",
}
"""What each good moment's ask says: warm, short, and never a key or a command (R13)."""

BUTTON = "★ Star rlx"
"""The ask's one button."""

STARRED_SAID = "Starred. Thank you! ★"
"""The toast once ``gh`` starred rlx."""

OPENED_SAID = "Opened rlx on GitHub. Thank you!"
"""The toast once rlx's page was opened in the browser, ``gh`` unable to star it."""

ADDRESS_SAID = f"Thank you! rlx is on GitHub at {PAGE}"
"""The toast when no browser could be opened either (a remote or headless session): the
address, as text a double-click selects whole and copies."""

Answer = Literal["starred", "not_starred", "unknown"]
"""What ``gh`` said: starred, not starred, or it cannot tell (no ``gh``, signed out, an error)."""

Outcome = Literal["starred", "opened", "address"]
"""What a click on the button did: starred through ``gh``; opened the page; gave the address."""

_AUTH_WORDS = re.compile(
    r"gh auth login|not logged in|authentication required|HTTP 401", re.IGNORECASE
)
"""How ``gh`` says it is signed out, beside its exit code 4."""

_NOT_FOUND = "HTTP 404"
"""How ``gh api`` says GitHub answered 404: here, not starred."""


def _run_star_gh(args: Sequence[str]) -> subprocess.CompletedProcess[str]:
    env = untraced_env()
    env.pop("GH_HOST", None)  # ``--hostname`` already wins; this host is never the one asked
    env.update(GH_ENV)
    return subprocess.run(
        ["gh", *args],
        capture_output=True,
        text=True,
        timeout=GH_TIMEOUT,
        check=False,
        env=env,
        stdin=subprocess.DEVNULL,
    )


_gh: Callable[[Sequence[str]], subprocess.CompletedProcess[str]] = _run_star_gh
"""The one way out to GitHub: ``gh`` with these arguments. Tests replace it."""

_gh_found: Callable[[str], str | None] = shutil.which
"""Whether ``gh`` is installed: ``shutil.which``. Tests replace it."""


def _open_page(url: str) -> bool:
    from aisquare.core import browser

    return browser.open_url(url)


_open_url: Callable[[str], bool] = _open_page
"""How rlx's page is opened: ``core.browser.open_url``, whose ``True`` is a launch tried.
Tests replace it with a recorder: no test opens a browser."""


def _star_now() -> datetime:
    return datetime.now(UTC)


_now: Callable[[], datetime] = _star_now
"""The engine's clock, aware and in UTC. Tests replace it."""

_STATE_LOCK = threading.RLock()
"""One read-change-write of ``star.json`` at a time in this process: the ask's record, its
close and its button each run on a thread worker, and two at once lost one's change. Another
asq on the home is another process: :func:`ready_to_ask` reads the file again before it
writes."""


# --- the state ------------------------------------------------------------------------------


@dataclass
class StarState:
    """What ``star.json`` keeps (:func:`load_state`, :func:`save_state`). Times are aware and
    in UTC."""

    starred: bool = False
    """The hidden flag: rlx is starred (``gh`` said so, or starred it), or is taken as starred
    (its page was opened and, 30 days on, ``gh`` still could not tell). Never asks again."""
    checked_at: datetime | None = None
    """When ``gh`` was last asked whether rlx is starred (:data:`CHECK_EVERY`)."""
    answer: Answer | None = None
    """What it said then."""
    first_seen: datetime | None = None
    """When rlx first saw this home: its oldest board event, else the first open with the
    engine (:func:`opened`)."""
    snoozed_until: datetime | None = None
    """No ask before this: an ask closed or left to time out (:data:`SNOOZE`)."""
    asks: int = 0
    """How many asks were made: each counted as it was about to show (:func:`record_ask`),
    one a rule then held back included."""
    last_ask_at: datetime | None = None
    """When the last one was made."""
    opened_page_at: datetime | None = None
    """When a click opened rlx's page, or gave its address (:data:`PAGE_REST`)."""
    open_days: list[str] = field(default_factory=list)
    """The first :data:`DAYS_BEFORE_ASK` distinct local days the app was opened on (ISO dates)."""
    version: str | None = None
    """The release that last opened the app here: another one now is an update (:data:`UPDATED`)."""
    no_start_wait: bool = False
    """``rlx star reset --now``: the next ask need not wait :data:`START_WAIT` after the open."""


_TIMES = ("checked_at", "first_seen", "snoozed_until", "last_ask_at", "opened_page_at")


def _moment_of(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _state_from(data: Mapping[str, Any]) -> StarState:
    """``data`` as a state, each field on its own: one that is the wrong shape is the default,
    the rest kept."""
    state = StarState()
    if data.get("starred") is True:
        state.starred = True
    for name in _TIMES:
        setattr(state, name, _moment_of(data.get(name)))
    answer = data.get("answer")
    if answer in ("starred", "not_starred", "unknown"):
        state.answer = answer
    asks = data.get("asks")
    if isinstance(asks, int) and not isinstance(asks, bool) and asks >= 0:
        state.asks = asks
    days = data.get("open_days")
    if isinstance(days, list):
        state.open_days = [day for day in days if isinstance(day, str)][:DAYS_BEFORE_ASK]
    version = data.get("version")
    if isinstance(version, str):
        state.version = version
    if data.get("no_start_wait") is True:
        state.no_start_wait = True
    return state


def load_state(path: Path | None = None) -> StarState:
    """The state ``star.json`` holds; a fresh one when it is missing or cannot be read."""
    target = paths.star_state_path() if path is None else path
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return StarState()
    return _state_from(data) if isinstance(data, dict) else StarState()


def star_json(state: StarState) -> dict[str, Any]:
    """``state`` as ``star.json`` holds it, times as ISO strings."""
    out: dict[str, Any] = {}
    for item in fields(state):
        value = getattr(state, item.name)
        out[item.name] = value.isoformat() if isinstance(value, datetime) else value
    return out


def save_state(state: StarState, path: Path | None = None) -> bool:
    """Write ``state`` whole, by one rename; ``False`` when it could not be written, which is
    never a failure of anything else (the next ask reads what is there)."""
    body = json.dumps(star_json(state), indent=2, sort_keys=True) + "\n"
    try:
        if path is None:
            paths.ensure_home()  # as every writer of the home's files: made, laid out, if missing
        target = paths.star_state_path() if path is None else path
        atomic.write_replacing(target, body, durable=False)
    except Exception:  # a home that cannot be made or written: the next ask reads what is there
        return False
    return True


def reset_state(*, now: bool = False, path: Path | None = None) -> StarState:
    """Clear the state. ``now`` (for testers and the owner's sandbox): rlx first saw this home
    3 days ago, and the next ask need not wait the 2 minutes after the open, so the next good
    moment shows it."""
    state = StarState()
    if now:
        state.first_seen = _now() - FIRST_ASK_AFTER - timedelta(days=1)
        state.no_start_wait = True
    with _STATE_LOCK:
        save_state(state, path)
    return state


# --- the app's open -------------------------------------------------------------------------


def opened(version: str, known_since: datetime | None = None) -> tuple[bool, bool]:
    """Record an open of the app: rlx first saw this home (``known_since``, the store's oldest
    board event, when older than now), today among the distinct days, and the release. Whether
    today is the :data:`DAYS_BEFORE_ASK`\\ th distinct day, and whether this release is another
    than the last open's (an update). A ``known_since`` with no zone is taken as UTC, as the
    store writes its times. Never raises."""
    if known_since is not None and known_since.tzinfo is None:
        known_since = known_since.replace(tzinfo=UTC)
    try:
        with _STATE_LOCK:
            return _record_opened(version, known_since)
    except Exception:
        return False, False


def _record_opened(version: str, known_since: datetime | None) -> tuple[bool, bool]:
    state = load_state()
    moment = _now()
    if state.first_seen is None:
        state.first_seen = min(moment, known_since) if known_since is not None else moment
    today = moment.astimezone().date().isoformat()
    if today not in state.open_days and len(state.open_days) < DAYS_BEFORE_ASK:
        state.open_days.append(today)
    fifth = len(state.open_days) == DAYS_BEFORE_ASK and state.open_days[-1] == today
    updated = state.version is not None and state.version != version
    state.version = version
    save_state(state)
    return fifth, updated


# --- when it may ask ------------------------------------------------------------------------


def _set_on(value: str | None) -> bool:
    return value is not None and value.strip().lower() not in ("", "0", "false", "no", "off")


def _a_tty(stream: Any) -> bool:
    try:
        return stream is not None and os.isatty(stream.fileno())
    except (OSError, ValueError, AttributeError):
        return False


def ci_said(environ: Mapping[str, str] | None = None) -> str | None:
    """``CI is set`` under CI (``CI`` set to anything but an off word), else ``None``."""
    env = os.environ if environ is None else environ
    return "CI is set" if _set_on(env.get("CI")) else None


def _terminal_said(environ: Mapping[str, str] | None = None) -> str | None:
    """Why this is no person at a terminal: CI, or stdin or stdout not a terminal. The real
    streams, ``sys.__stdin__``/``sys.__stdout__``: Textual's capture of ``sys.stdout`` says it
    is a terminal whatever it is."""
    ci = ci_said(environ)
    if ci is not None:
        return ci
    if not (_a_tty(sys.__stdin__) and _a_tty(sys.__stdout__)):
        return "not at a terminal"
    return None


_terminal: Callable[[], str | None] = _terminal_said
"""Why this is no person at a terminal, or ``None``. Tests replace it."""


@dataclass(frozen=True)
class Moment:
    """What the app knows at a good moment that ``star.json`` does not."""

    trigger: Trigger
    asked_this_run: bool = False
    needs_you: bool = False
    dialog_open: bool = False
    since_start: timedelta = timedelta(0)


def _local_minute(moment: datetime) -> str:
    return moment.astimezone().strftime("%Y-%m-%d %H:%M")


def why_not(
    state: StarState,
    *,
    setting_on: bool,
    silenced: bool,
    moment: Moment | None = None,
    terminal: str | None = None,
) -> list[str]:
    """Why rlx may not ask now, as a person reads it; empty when it may. ``moment`` is the
    app's (``None`` from the command line, which cannot know the app's rules); ``terminal``,
    why this is no person at a terminal (:data:`_terminal`)."""
    now = _now()
    reasons: list[str] = []
    if state.starred:
        reasons.append("rlx is starred (or taken as starred): it never asks again")
    if not setting_on:
        reasons.append("turned off in App settings")
    if terminal is not None:
        reasons.append(terminal)
    if state.first_seen is None:
        reasons.append("rlx has not been opened here yet")
    elif now < state.first_seen + FIRST_ASK_AFTER:
        from_then = _local_minute(state.first_seen + FIRST_ASK_AFTER)
        reasons.append(f"rlx was first used here less than 2 days ago (asks from {from_then})")
    if state.snoozed_until is not None and now < state.snoozed_until:
        reasons.append(f"resting until {_local_minute(state.snoozed_until)}")
    if state.opened_page_at is not None and now < state.opened_page_at + PAGE_REST:
        reasons.append(
            f"rlx's page was opened: no ask until {_local_minute(state.opened_page_at + PAGE_REST)}"
        )
    if silenced:
        reasons.append("silence mode is on")
    if moment is None:
        return reasons
    if moment.asked_this_run:
        reasons.append("already asked since rlx opened")
    if moment.needs_you:
        reasons.append("something needs you")
    if moment.dialog_open:
        reasons.append("a dialog is open")
    if moment.trigger != UPDATED and not state.no_start_wait and moment.since_start < START_WAIT:
        reasons.append("rlx opened less than 2 minutes ago")
    return reasons


# --- GitHub, through gh ---------------------------------------------------------------------


def ask_github() -> Answer:
    """Whether the person ``gh`` is signed in as starred rlx: ``gh`` missing, signed out, an
    error or a timeout cannot tell. One call, on the calling thread (never the UI's)."""
    if _gh_found("gh") is None:
        return "unknown"
    try:
        done = _gh(["api", "--hostname", HOST, STARRED_PATH])
    except (OSError, subprocess.SubprocessError, ValueError):
        return "unknown"
    if done.returncode == 0:
        return "starred"
    said = f"{done.stderr or ''}\n{done.stdout or ''}"
    if done.returncode == 4 or _AUTH_WORDS.search(said):
        return "unknown"
    if _NOT_FOUND in said:
        return "not_starred"
    return "unknown"


def star_on_github() -> bool:
    """Star rlx through ``gh``: whether it did. ``gh`` missing, signed out, a token without the
    right to star (403), an error or a timeout did not."""
    if _gh_found("gh") is None:
        return False
    try:
        done = _gh(["api", "--hostname", HOST, "--method", "PUT", STARRED_PATH])
    except (OSError, subprocess.SubprocessError, ValueError):
        return False
    return done.returncode == 0


def ready_to_ask(trigger: Trigger, wins: Callable[[datetime], int] | None = None) -> bool:
    """The last look before an ask shows, off the UI thread: for a win, whether
    :data:`WINS_BEFORE_ASK` tasks have reached done since rlx first saw this home (``wins``
    counts them from a time); then ``gh``, asked at most once a day, says it is not starred,
    or cannot tell. Starred, the flag is kept and it never asks again; after its page was
    opened, only a ``gh`` that says not starred lets it ask, and one that cannot tell takes it
    as starred. The file is read again before ``gh``'s answer is written, so what another asq
    wrote while ``gh`` was asked (starred, an ask shown and rested, the page opened) is kept and
    holds this ask back. Never raises."""
    try:
        state = load_state()
        if state.starred:
            return False
        if trigger == WIN:
            since = state.first_seen
            if since is None or wins is None or wins(since) < WINS_BEFORE_ASK:
                return False
        moment = _now()
        fresh = state.checked_at is not None and moment - state.checked_at < CHECK_EVERY
        answer = state.answer if fresh and state.answer is not None else None
        asked_gh = answer is None
        if answer is None:
            answer = ask_github()  # up to GH_TIMEOUT: the file is read again after it
        with _STATE_LOCK:
            state = load_state()
            if asked_gh:
                state.checked_at, state.answer = moment, answer
            if answer == "starred" or (
                state.opened_page_at is not None and answer != "not_starred"
            ):
                state.starred = True
            save_state(state)
            now = _now()
            resting = (state.snoozed_until is not None and now < state.snoozed_until) or (
                state.opened_page_at is not None and now < state.opened_page_at + PAGE_REST
            )
            return not state.starred and not resting
    except Exception:
        return False


# --- what the person does -------------------------------------------------------------------


def record_ask() -> bool:
    """An ask is about to show: counted, and rested :data:`SNOOZE` already, so one that goes
    without an answer, however it goes (the app closed under it), is rested as one closed. The
    one-off ``no_start_wait`` is spent. Whether it was written: the app shows the ask only
    then, so no ask shows that the next run would not know of. Never raises."""
    try:
        with _STATE_LOCK:
            state = load_state()
            moment = _now()
            state.asks += 1
            state.last_ask_at = moment
            state.snoozed_until = moment + SNOOZE
            state.no_start_wait = False
            return save_state(state)
    except Exception:
        return False


def snooze_ask() -> None:
    """The ask was closed, or timed out unanswered: none for :data:`SNOOZE` from now."""
    with contextlib.suppress(Exception), _STATE_LOCK:
        state = load_state()
        state.snoozed_until = _now() + SNOOZE
        save_state(state)


def star_clicked() -> Outcome:
    """The button, off the UI thread: star rlx through ``gh``; else open its page (else give its
    address) and rest :data:`PAGE_REST`. Never raises."""
    if star_on_github():
        with contextlib.suppress(Exception), _STATE_LOCK:
            state = load_state()
            state.starred = True
            state.answer = "starred"
            state.checked_at = _now()
            save_state(state)
        return "starred"
    try:
        launched = _open_url(PAGE)
    except Exception:
        launched = False
    with contextlib.suppress(Exception), _STATE_LOCK:
        state = load_state()
        state.opened_page_at = _now()
        save_state(state)
    return "opened" if launched else "address"


OUTCOME_SAID: dict[Outcome, str] = {
    "starred": STARRED_SAID,
    "opened": OPENED_SAID,
    "address": ADDRESS_SAID,
}
"""The toast each outcome of the button shows."""


# --- the command line's look ----------------------------------------------------------------


def status_said(*, setting_on: bool, silenced: bool) -> dict[str, Any]:
    """``rlx star status``: the state, and whether rlx may ask now and why not, from the file,
    the settings and CI alone (the app adds its own rules: at a terminal, once a run, nothing
    that needs you, no dialog, 2 minutes after it opened). This command's own terminal is not
    the app's: piped to a program, it is still the app that asks."""
    state = load_state()
    reasons = why_not(state, setting_on=setting_on, silenced=silenced, terminal=ci_said())
    return {
        "starred": state.starred,
        "checked_at": None if state.checked_at is None else state.checked_at.isoformat(),
        "answer": state.answer,
        "first_seen": None if state.first_seen is None else state.first_seen.isoformat(),
        "snoozed_until": None if state.snoozed_until is None else state.snoozed_until.isoformat(),
        "asks": state.asks,
        "last_ask_at": None if state.last_ask_at is None else state.last_ask_at.isoformat(),
        "opened_page_at": (
            None if state.opened_page_at is None else state.opened_page_at.isoformat()
        ),
        "open_days": list(state.open_days),
        "eligible": not reasons,
        "why_not": reasons,
        "path": str(paths.star_state_path()),
    }
