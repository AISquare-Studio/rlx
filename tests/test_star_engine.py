"""ST1: the star engine's rules, state and outcomes (``services.star``).

The owner's ask (2026-12-06, condensed): find out through ``gh`` whether the person starred rlx;
if starred, keep a hidden flag and never ask; if not, ask at good moments with one Star button,
which stars through ``gh`` when it is logged in and opens rlx's GitHub page otherwise; a
dismissed ask rests 8 days.

Every ``gh`` call here goes through the engine's seam to a scripted stand-in (or, for the argv
and the environment, a stand-in ``gh`` first on ``PATH``), every page open to a recorder, and
the clock is a fake: no test asks GitHub, stars anything or opens a browser
(``tests/conftest.py::no_real_star`` fails one that tries).
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app as cli_app
from aisquare.cli.ui.views.doctor import names_a_command
from aisquare.core import paths
from aisquare.services import star
from tests.real_tools import real_tool

START = datetime(2026, 12, 6, 15, 0, tzinfo=UTC)


class Clock:
    """The engine's clock, moved by hand."""

    def __init__(self) -> None:
        self.at = START

    def __call__(self) -> datetime:
        return self.at

    def move(self, **delta: float) -> None:
        self.at += timedelta(**delta)


@dataclass
class Gh:
    """A scripted ``gh``: each call recorded; the answer by its method (GET or PUT)."""

    check: tuple[int, str] = (1, "gh: Not Found (HTTP 404)")
    put: tuple[int, str] = (0, "")
    timeout: bool = False
    calls: list[list[str]] = field(default_factory=list)

    def __call__(self, args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(args))
        if self.timeout:
            raise subprocess.TimeoutExpired(["gh", *args], star.GH_TIMEOUT)
        code, said = self.put if "PUT" in args else self.check
        return subprocess.CompletedProcess(["gh", *args], code, "", said)

    @property
    def checks(self) -> int:
        return sum(1 for call in self.calls if "PUT" not in call)

    @property
    def stars(self) -> int:
        return sum(1 for call in self.calls if "PUT" in call)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    fake = Clock()
    monkeypatch.setattr(star, "_now", fake)
    return fake


@pytest.fixture
def gh(monkeypatch: pytest.MonkeyPatch) -> Gh:
    fake = Gh()
    monkeypatch.setattr(star, "_gh", fake)
    monkeypatch.setattr(star, "_gh_found", lambda _name: "/stand-in/gh")
    return fake


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The page opener, recorded: it says it launched one."""
    pages: list[str] = []

    def record(url: str) -> bool:
        pages.append(url)
        return True

    monkeypatch.setattr(star, "_open_url", record)
    return pages


def _state(**fields: object) -> star.StarState:
    state = star.StarState(first_seen=START - timedelta(days=10))
    for name, value in fields.items():
        setattr(state, name, value)
    star.save_state(state)
    return state


def _may(**overrides: object) -> list[str]:
    """``why_not`` for a state on file with every app rule satisfied, but ``overrides``."""
    kwargs: dict[str, object] = {"setting_on": True, "silenced": False, "terminal": None}
    moment: dict[str, object] = {"trigger": star.WIN, "since_start": timedelta(minutes=5)}
    for key, value in overrides.items():
        if key in ("setting_on", "silenced", "terminal"):
            kwargs[key] = value
        else:
            moment[key] = value
    return star.why_not(star.load_state(), moment=star.Moment(**moment), **kwargs)  # type: ignore[arg-type]


# --- the words --------------------------------------------------------------------------------


def test_each_good_moment_has_its_own_line_and_every_word_is_pinned() -> None:
    assert star.WORDS == {
        "win": (
            "Your fleet just finished another task. If rlx saves you time, a star on GitHub "
            "helps a lot."
        ),
        "updated": "rlx just got an update. Loving it? A star on GitHub helps a lot.",
        "calm": (
            "All quiet: your agents are done for now. Loving rlx? A star on GitHub helps a lot."
        ),
        "days": "Loving rlx? A star on GitHub helps a lot.",
    }
    assert star.BUTTON == "★ Star rlx"
    assert star.STARRED_SAID == "Starred. Thank you! ★"
    assert star.OPENED_SAID == "Opened rlx on GitHub. Thank you!"
    assert (
        star.ADDRESS_SAID == "Thank you! rlx is on GitHub at https://github.com/AISquare-Studio/rlx"
    )


def test_no_word_the_app_shows_names_a_key_or_a_command() -> None:
    """R13: the repo's own check (``doctor.names_a_command``), over every line the ask shows."""
    shown = [*star.WORDS.values(), star.BUTTON, *star.OUTCOME_SAID.values()]
    assert [line for line in shown if names_a_command(line)] == []
    # The control: the check does see a command, ``rlx star`` included (its group is hidden).
    assert names_a_command("run rlx star status to see it")


# --- the state --------------------------------------------------------------------------------


def test_the_state_round_trips_whole_in_the_homes_star_json(clock: Clock) -> None:
    state = star.StarState(
        starred=True,
        checked_at=START,
        answer="starred",
        first_seen=START - timedelta(days=3),
        snoozed_until=START + timedelta(days=8),
        asks=2,
        last_ask_at=START,
        opened_page_at=START,
        open_days=["2026-12-01", "2026-12-02"],
        version="0.10.3",
        no_start_wait=True,
    )
    assert star.save_state(state)

    assert paths.star_state_path() == paths.aisquare_home() / "star.json"
    assert star.load_state() == state
    on_file = json.loads(paths.star_state_path().read_text())
    assert on_file["first_seen"] == "2026-12-03T15:00:00+00:00"
    assert not [p for p in paths.aisquare_home().iterdir() if p.name.startswith(".star")], (
        "the rename leaves no temp behind"
    )


@pytest.mark.parametrize(
    "body",
    [b"", b"{not json", b"[1, 2]", b"\xff\xfe\x00", b'"a string"', b"null"],
    ids=["empty", "broken", "a-list", "not-utf8", "a-string", "null"],
)
def test_an_unreadable_state_is_a_fresh_one_and_never_raises(body: bytes) -> None:
    target = paths.star_state_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(body)

    assert star.load_state() == star.StarState()


def test_a_state_that_is_a_folder_is_fresh_and_its_write_fails_quietly() -> None:
    target = paths.star_state_path()
    target.mkdir(parents=True)

    assert star.load_state() == star.StarState()
    assert star.save_state(star.StarState(asks=1)) is False
    star.record_ask()  # never raises
    star.snooze_ask()


def test_a_field_of_the_wrong_shape_is_its_default_and_the_rest_is_kept() -> None:
    target = paths.star_state_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(
            {
                "starred": "yes",
                "asks": -3,
                "snoozed_until": "next tuesday",
                "first_seen": "2026-12-01T10:00:00+00:00",
                "open_days": ["2026-12-01", 7, "2026-12-02"],
                "answer": "maybe",
            }
        )
    )

    state = star.load_state()

    assert (state.starred, state.asks, state.snoozed_until, state.answer) == (
        False,
        0,
        None,
        None,
    )
    assert state.first_seen == datetime(2026, 12, 1, 10, tzinfo=UTC)
    assert state.open_days == ["2026-12-01", "2026-12-02"]


# --- asking GitHub ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "said", "answer"),
    [
        (0, "", "starred"),
        (1, "gh: Not Found (HTTP 404)", "not_starred"),
        (4, "To get started with GitHub CLI, please run:  gh auth login", "unknown"),
        (1, "You are not logged into any GitHub hosts. To log in, run: gh auth login", "unknown"),
        (1, "gh: Bad credentials (HTTP 401)", "unknown"),
        (1, "gh: Server Error (HTTP 500)", "unknown"),
        (1, "error connecting to api.github.com", "unknown"),
    ],
    ids=["starred", "404", "exit-4", "auth-words", "401", "500", "offline"],
)
def test_what_gh_says_is_starred_not_starred_or_cannot_tell(
    gh: Gh, code: int, said: str, answer: str
) -> None:
    gh.check = (code, said)

    assert star.ask_github() == answer
    assert gh.calls == [["api", "--hostname", "github.com", "/user/starred/AISquare-Studio/rlx"]]


def test_a_gh_that_times_out_cannot_tell(gh: Gh) -> None:
    gh.timeout = True

    assert star.ask_github() == "unknown"
    assert star.star_on_github() is False


def test_no_gh_installed_cannot_tell_and_runs_nothing(
    gh: Gh, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(star, "_gh_found", lambda _name: None)

    assert star.ask_github() == "unknown"
    assert star.star_on_github() is False
    assert gh.calls == []


def test_starring_puts_on_github_com_and_a_403_is_no_star(gh: Gh) -> None:
    assert star.star_on_github() is True
    assert gh.calls[-1] == [
        "api",
        "--hostname",
        "github.com",
        "--method",
        "PUT",
        "/user/starred/AISquare-Studio/rlx",
    ]
    gh.put = (1, "gh: Resource not accessible by personal access token (HTTP 403)")
    assert star.star_on_github() is False


def test_every_gh_call_runs_ten_seconds_at_most_with_no_prompt_pager_or_notice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real runner (``_run_gh``), with ``subprocess.run`` recorded: the limit, the
    environment, and no stdin to prompt on."""
    seen: list[dict[str, object]] = []

    def run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen.append({"argv": argv, **kwargs})
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setenv("GH_HOST", "ghe.example.com")
    monkeypatch.setenv("AISQUARE_TRACE_HEADERS", "x")  # a tracing identity untraced_env drops
    monkeypatch.setattr(subprocess, "run", run)

    star._run_star_gh(["api", "--hostname", "github.com", star.STARRED_PATH])

    (call,) = seen
    env = call["env"]
    assert isinstance(env, dict)
    assert call["timeout"] == star.GH_TIMEOUT == 10.0
    assert call["stdin"] is subprocess.DEVNULL
    assert {key: env[key] for key in star.GH_ENV} == {
        "GH_PROMPT_DISABLED": "1",
        "GH_NO_UPDATE_NOTIFIER": "1",
        "GH_PAGER": "cat",
    }
    assert "GH_HOST" not in env, "github.com, whatever GH_HOST names"


STAND_IN = """#!/bin/sh
# A stand-in gh: records its argv and the environment it saw; answers as told.
{{ printf '%s\\n' "$*"; env | grep -E '^GH_' | sort; echo ---; }} >> "{log}"
case "$*" in
  *PUT*) exit {put} ;;
esac
echo "gh: Not Found (HTTP 404)" >&2
exit 1
"""


@pytest.fixture
def stand_in_gh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A stand-in ``gh`` first on ``PATH`` (nothing else on it), recording each call, with the
    engine's real runner put back in place of the suite's refusal."""
    if sys.platform == "win32":
        pytest.skip("the stand-in is a POSIX shell script")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "gh-calls.log"
    script = bin_dir / "gh"
    script.write_text(STAND_IN.format(log=log, put=0))
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    sh = real_tool("sh")
    assert sh is not None
    (bin_dir / "sh").symlink_to(sh)
    for tool in ("env", "grep", "sort", "printf"):
        found = real_tool(tool)
        if found is not None:
            (bin_dir / tool).symlink_to(found)
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv("GH_HOST", "ghe.example.com")
    monkeypatch.setattr(star, "_gh", star._run_star_gh)
    monkeypatch.setattr(star, "_gh_found", shutil.which)
    assert shutil.which("gh") == str(script), "the stand-in is the gh the engine finds"
    yield log


def test_a_stand_in_gh_first_on_path_sees_github_com_and_the_quiet_environment(
    stand_in_gh: Path,
) -> None:
    assert star.ask_github() == "not_starred"
    assert star.star_on_github() is True

    calls = stand_in_gh.read_text().split("---\n")[:-1]
    assert len(calls) == 2
    check, put = (call.splitlines() for call in calls)
    assert check[0] == "api --hostname github.com /user/starred/AISquare-Studio/rlx"
    assert put[0] == "api --hostname github.com --method PUT /user/starred/AISquare-Studio/rlx"
    for seen in (check, put):
        assert set(seen[1:]) == {"GH_NO_UPDATE_NOTIFIER=1", "GH_PAGER=cat", "GH_PROMPT_DISABLED=1"}


# --- when it may ask --------------------------------------------------------------------------


def test_with_every_rule_held_it_may_ask(clock: Clock) -> None:
    _state()
    assert _may() == []


@pytest.mark.parametrize(
    ("setup", "override", "reason"),
    [
        ({"starred": True}, {}, "rlx is starred"),
        ({}, {"setting_on": False}, "turned off in App settings"),
        ({}, {"terminal": "CI is set"}, "CI is set"),
        ({}, {"terminal": "not at a terminal"}, "not at a terminal"),
        ({"first_seen": START - timedelta(days=1)}, {}, "less than 2 days ago"),
        ({"first_seen": None}, {}, "has not been opened here yet"),
        ({"snoozed_until": START + timedelta(hours=1)}, {}, "resting until"),
        ({"opened_page_at": START - timedelta(days=29)}, {}, "page was opened"),
        ({}, {"silenced": True}, "silence mode is on"),
        ({}, {"asked_this_run": True}, "already asked since rlx opened"),
        ({}, {"needs_you": True}, "something needs you"),
        ({}, {"dialog_open": True}, "a dialog is open"),
        ({}, {"since_start": timedelta(minutes=1)}, "less than 2 minutes ago"),
    ],
    ids=[
        "starred",
        "setting-off",
        "ci",
        "no-tty",
        "too-new",
        "never-opened",
        "snoozed",
        "page-rest",
        "silenced",
        "asked-this-run",
        "needs-you",
        "dialog",
        "start-wait",
    ],
)
def test_each_rule_blocks_the_ask_alone(
    clock: Clock, setup: dict[str, object], override: dict[str, object], reason: str
) -> None:
    _state(**setup)

    reasons = _may(**override)

    assert len(reasons) == 1 and reason in reasons[0], reasons


def test_an_update_need_not_wait_the_two_minutes_and_reset_now_lifts_them_for_any(
    clock: Clock,
) -> None:
    _state()
    assert _may(trigger=star.UPDATED, since_start=timedelta(seconds=20)) == []
    assert _may(trigger=star.CALM, since_start=timedelta(seconds=20)) != []
    _state(no_start_wait=True)
    assert _may(trigger=star.CALM, since_start=timedelta(seconds=20)) == []


def test_the_snooze_ends_after_eight_days_and_the_rest_after_thirty(clock: Clock) -> None:
    _state()
    star.snooze_ask()
    assert star.load_state().snoozed_until == START + timedelta(days=8)
    clock.move(days=8, seconds=-1)
    assert _may() != []
    clock.move(seconds=1)
    assert _may() == []

    _state(opened_page_at=clock.at)
    clock.move(days=30, seconds=-1)
    assert _may() != []
    clock.move(seconds=1)
    assert _may() == []


def test_under_ci_or_away_from_a_terminal_the_engine_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CI", "true")
    assert star._terminal_said() == "CI is set"
    monkeypatch.setenv("CI", "false")
    monkeypatch.setattr(star, "_a_tty", lambda _stream: False)
    assert star._terminal_said() == "not at a terminal"
    monkeypatch.setattr(star, "_a_tty", lambda _stream: True)
    assert star._terminal_said() is None


# --- the look before an ask -------------------------------------------------------------------


def test_starred_is_kept_and_never_asked_or_checked_again(clock: Clock, gh: Gh) -> None:
    _state()
    gh.check = (0, "")

    assert star.ready_to_ask(star.DAYS) is False
    assert star.load_state().starred is True
    clock.move(days=40)
    assert star.ready_to_ask(star.DAYS) is False
    assert gh.checks == 1, "starred: gh is never asked again"


def test_gh_is_asked_at_most_once_a_day(clock: Clock, gh: Gh) -> None:
    _state()

    assert star.ready_to_ask(star.DAYS) is True
    clock.move(hours=23)
    assert star.ready_to_ask(star.CALM) is True
    assert gh.checks == 1
    clock.move(hours=1)
    assert star.ready_to_ask(star.CALM) is True
    assert gh.checks == 2


def test_gh_unable_to_tell_still_asks_until_its_page_was_opened(clock: Clock, gh: Gh) -> None:
    _state()
    gh.check = (4, "gh auth login")

    assert star.ready_to_ask(star.DAYS) is True


def test_a_win_needs_three_tasks_done_since_rlx_first_saw_the_home(clock: Clock, gh: Gh) -> None:
    first = START - timedelta(days=10)
    _state(first_seen=first)
    asked: list[datetime] = []

    def wins(count: int) -> Callable[[datetime], int]:
        def counted(since: datetime) -> int:
            asked.append(since)
            return count

        return counted

    assert star.ready_to_ask(star.WIN, wins(2)) is False
    assert gh.calls == [], "two wins: gh is not asked"
    assert star.ready_to_ask(star.WIN, wins(3)) is True
    assert asked == [first, first]


def test_thirty_days_after_the_page_opened_only_a_gh_that_says_not_starred_asks(
    clock: Clock, gh: Gh
) -> None:
    _state(opened_page_at=START - timedelta(days=31))
    assert star.ready_to_ask(star.DAYS) is True, "gh says not starred: ask again"

    _state(opened_page_at=START - timedelta(days=31))
    gh.check = (4, "gh auth login")
    assert star.ready_to_ask(star.DAYS) is False
    assert star.load_state().starred is True, "gh still cannot tell: taken as starred"
    clock.move(days=2)
    assert star.ready_to_ask(star.DAYS) is False
    assert gh.checks == 2, "never asked again"


@pytest.mark.parametrize("other", ["starred", "asked", "page"])
def test_what_another_asq_wrote_while_gh_was_asked_is_kept_and_holds_the_ask_back(
    clock: Clock, monkeypatch: pytest.MonkeyPatch, other: str
) -> None:
    """NIT 3 of the review: ``ready_to_ask`` reads the file again before it writes ``gh``'s
    answer. Another asq on the home that starred rlx, showed its ask (and rested it) or opened
    the page while ``gh`` was asked keeps its write, and this ask is held back."""
    _state()

    def gh_meanwhile(args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        state = star.load_state()  # the other asq, writing while this one waits on gh
        if other == "starred":
            state.starred = True
        elif other == "asked":
            state.asks, state.snoozed_until = 1, START + star.SNOOZE
        else:
            state.opened_page_at = START
        star.save_state(state)
        return subprocess.CompletedProcess(["gh", *args], 1, "", "gh: Not Found (HTTP 404)")

    monkeypatch.setattr(star, "_gh", gh_meanwhile)
    monkeypatch.setattr(star, "_gh_found", lambda _name: "/stand-in/gh")

    assert star.ready_to_ask(star.DAYS) is False
    state = star.load_state()
    assert (state.checked_at, state.answer) == (START, "not_starred"), "gh's answer is written"
    if other == "starred":
        assert state.starred is True
    elif other == "asked":
        assert (state.asks, state.snoozed_until) == (1, START + star.SNOOZE)
    else:
        assert state.opened_page_at == START and state.starred is False


def test_an_ask_recorded_and_closed_at_once_keeps_both_writes(clock: Clock) -> None:
    """The ask's record and its close run on thread workers; one at a time, neither change is
    lost (the count, and the rest from the close)."""
    _state()
    clock.move(minutes=1)
    threads = [
        threading.Thread(target=star.record_ask if n % 2 == 0 else star.snooze_ask)
        for n in range(20)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    state = star.load_state()
    assert state.asks == 10
    assert state.snoozed_until == START + timedelta(minutes=1) + star.SNOOZE


# --- what a click does ------------------------------------------------------------------------


def test_star_with_gh_working_stars_and_opens_nothing(
    clock: Clock, gh: Gh, opened: list[str]
) -> None:
    _state()

    assert star.star_clicked() == "starred"
    assert gh.stars == 1 and opened == []
    state = star.load_state()
    assert state.starred is True and state.opened_page_at is None
    assert star.OUTCOME_SAID["starred"] == "Starred. Thank you! ★"


@pytest.mark.parametrize(
    "case", ["gh-missing", "logged-out", "403"], ids=["gh-missing", "logged-out", "403"]
)
def test_star_without_a_working_gh_opens_the_page_and_rests_thirty_days(
    clock: Clock, gh: Gh, opened: list[str], monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    _state()
    if case == "gh-missing":
        monkeypatch.setattr(star, "_gh_found", lambda _name: None)
    elif case == "logged-out":
        gh.put = (4, "To get started with GitHub CLI, please run:  gh auth login")
    else:
        gh.put = (1, "gh: Resource not accessible by personal access token (HTTP 403)")

    assert star.star_clicked() == "opened"
    assert opened == ["https://github.com/AISquare-Studio/rlx"]
    state = star.load_state()
    assert state.starred is False and state.opened_page_at == START
    assert star.OUTCOME_SAID["opened"] == "Opened rlx on GitHub. Thank you!"
    assert _may() != [], "no ask for 30 days"


def test_with_no_browser_to_open_the_toast_gives_the_address(
    clock: Clock, gh: Gh, monkeypatch: pytest.MonkeyPatch
) -> None:
    _state()
    gh.put = (4, "gh auth login")
    tried: list[str] = []

    def headless(url: str) -> bool:
        tried.append(url)
        return False

    monkeypatch.setattr(star, "_open_url", headless)

    assert star.star_clicked() == "address"
    assert tried == [star.PAGE]
    assert star.PAGE in star.OUTCOME_SAID["address"]
    assert star.load_state().opened_page_at == START


def test_an_ask_shown_is_counted_and_rested_already_and_spends_the_lift(clock: Clock) -> None:
    _state(no_start_wait=True, asks=1)

    star.record_ask()

    state = star.load_state()
    assert (state.asks, state.last_ask_at, state.snoozed_until, state.no_start_wait) == (
        2,
        START,
        START + timedelta(days=8),
        False,
    )


# --- the open ---------------------------------------------------------------------------------


def test_the_first_open_records_rlx_s_first_look_from_the_board_or_now(clock: Clock) -> None:
    star.opened("0.10.3", START - timedelta(days=90))
    assert star.load_state().first_seen == START - timedelta(days=90)

    star.reset_state()
    star.opened("0.10.3", None)
    assert star.load_state().first_seen == START
    star.opened("0.10.3", START - timedelta(days=90))
    assert star.load_state().first_seen == START, "recorded once"


def test_a_board_time_with_no_zone_is_taken_as_utc_and_the_open_still_recorded(
    clock: Clock,
) -> None:
    """NIT 4 of the review: a ``created_at`` stored with no zone (none is written so today)
    would make the first look's ``min`` raise, the open go unrecorded and the engine stay
    silent for the home; it is taken as UTC."""
    naive = (START - timedelta(days=90)).replace(tzinfo=None)

    star.opened("0.10.3", naive)

    state = star.load_state()
    assert state.first_seen == START - timedelta(days=90)
    assert state.first_seen is not None and state.first_seen.tzinfo is not None
    assert state.open_days == [START.astimezone().date().isoformat()]


def test_the_fifth_distinct_day_is_a_good_moment_and_only_that_day(clock: Clock) -> None:
    fifths = []
    for _day in range(7):
        fifths.append(star.opened("0.10.3")[0])
        fifths.append(star.opened("0.10.3")[0])  # twice a day: one distinct day
        clock.move(days=1)

    assert fifths == [False] * 8 + [True, True] + [False] * 4
    assert len(star.load_state().open_days) == star.DAYS_BEFORE_ASK


def test_an_open_on_another_release_is_an_update(clock: Clock) -> None:
    assert star.opened("0.10.3")[1] is False, "no release recorded: not known to be one"
    assert star.opened("0.10.3")[1] is False
    assert star.opened("0.10.4")[1] is True
    assert star.load_state().version == "0.10.4"


# --- the hidden command -----------------------------------------------------------------------


def test_rlx_star_is_hidden_from_help() -> None:
    result = CliRunner().invoke(cli_app, ["--help"])
    assert result.exit_code == 0
    assert " star " not in result.output


def test_rlx_star_status_says_the_state_and_why_not_plain_and_as_json(clock: Clock) -> None:
    _state(snoozed_until=START + timedelta(days=3), asks=1)
    runner = CliRunner()

    plain = runner.invoke(cli_app, ["star", "status"], env={"CI": ""})
    as_json = runner.invoke(cli_app, ["--json", "star", "status"], env={"CI": ""})

    assert plain.exit_code == 0, plain.output
    assert "asks: 1" in plain.output and "eligible now: no" in plain.output
    assert "resting until" in plain.output
    said = json.loads(as_json.output)
    assert {key: said[key] for key in ("starred", "asks", "eligible")} == {
        "starred": False,
        "asks": 1,
        "eligible": False,
    }
    assert said["snoozed_until"] == "2026-12-09T15:00:00+00:00"
    assert set(said) >= {"checked_at", "opened_page_at", "why_not"}


def test_rlx_star_reset_now_lets_the_next_good_moment_ask(clock: Clock) -> None:
    _state(starred=True, asks=3)

    result = CliRunner().invoke(cli_app, ["--json", "star", "reset", "--now"], env={"CI": ""})

    assert result.exit_code == 0, result.output
    said = json.loads(result.output)
    assert (said["starred"], said["asks"], said["eligible"]) == (False, 0, True)
    state = star.load_state()
    assert state.first_seen == START - timedelta(days=3)
    assert state.no_start_wait is True
    assert _may(since_start=timedelta(seconds=5)) == []


def test_off_the_ask_is_said_off_and_nothing_is_asked(clock: Clock) -> None:
    _state()
    from aisquare.services import settings as settings_service

    settings_service.set_display_choice("ask_for_star", False)

    result = CliRunner().invoke(cli_app, ["--json", "star", "status"], env={"CI": ""})

    assert "turned off in App settings" in json.loads(result.output)["why_not"]


def test_the_state_never_leaves_this_machine() -> None:
    """No telemetry: the engine's one way out is ``gh`` (and the browser it hands the page);
    nothing of it is shipped. The module names no network client and no endpoint of ours."""
    source = Path(star.__file__).read_text()
    for word in ("urllib", "requests", "httpx", "socket", "aisquare.studio", "usage_share"):
        assert word not in source, word
    assert os.path.basename(star.__file__) == "star.py"
