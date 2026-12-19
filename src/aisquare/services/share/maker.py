"""*Make it your own*: an agent of the person's, started for them, that makes the card and the words
more their own from how they use rlx, and waits.

**What it is.** A real agent in the fleet, in the sidebar like any other, on the account the
person's agents start on. It works in a project of its own under rlx's home
(``paths.your_week_dir``), and starts with everything it needs in its first message
(:func:`first_message`), so nothing has to be typed.

It starts at once: *Start* is the person's yes to that folder too, which rlx made and only it
writes in, so the agent's own question about it is answered (``claude_accounts.trust_for_start``:
that folder, on the account it runs on, and nothing else).

**What it is given** (:func:`given`), and the app lists before it starts: the period's figures, its
days, and the roles of the agents that ran. Never a project, repository, file or person's name
unless the names were turned on; never code, prompts, board text, accounts or cost. rlx's own
memory is kept from it too (``services.hooks``). Its tools are its shell for two commands and one
file in its folder, whatever the person's own settings allow their other sessions
(``AgentAdapter.confined_args``), and what is not allowed is refused, not asked.

**What it may do.** Choose the card's options and write three versions of the words, in
``draft.json``, and hand them in (:func:`hand_in`, the ``share draft`` command). rlx checks them
and keeps them beside *Your week*, where the person finds them when they look.

**What it may never do by itself** is open anything. :func:`open_for_person` (``share open``) opens
a page only when the turn the agent is in was started in this agent's own pane, by a message that
is an instruction to open it and nothing else (:func:`go_ahead_in`), within :data:`GO_AHEAD_LASTS`
(:func:`go_ahead`). A first message, one rlx or another agent sent (``fleet tell``, the phone), a
wake, or the agent's own going on is none of those, and a go-ahead opens each place it names once.
So nothing opens at a desk because someone came back to it.

That is a rule for this agent, which has no other way to open anything. It is no guard against
another program on the machine: one that types into the pane through tmux cannot be told from the
person, and one that can do that can open a browser by itself.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aisquare.core import atomic, locking, paths, prompt_origin
from aisquare.core import program as prog
from aisquare.core.redaction import redact
from aisquare.core.store import ContextStore, store_session
from aisquare.core.workspace import project_id_for
from aisquare.models import FleetAgent, ProjectInfo, RedactionLevel
from aisquare.services.share import card, places, words
from aisquare.services.share.card import CardChoices, Shape, Sky
from aisquare.services.share.highlight import DAYS, Before, Highlight, Hour, Period
from aisquare.services.share.words import Network

if TYPE_CHECKING:
    from aisquare.services.fleet import SpawnReceipt

LABEL = "your-week"
"""The agent's name in the sidebar."""

VERSIONS = 3
"""How many versions of the words it writes."""

DRAFT_NAME = "draft.json"
DRAFT_MOST = 40_000
"""The most bytes of it that are read."""

GO_AHEAD_LASTS = timedelta(minutes=10)
"""How long after the person typed it a go-ahead holds."""

PROMPT_NEAR = timedelta(seconds=30)
"""How long after a turn's start its own words may be written, on a machine with much to do."""

AGENT_ENV = "AISQUARE_FLEET_AGENT"
"""The fleet's own mark on every process of an agent's window: its row's id."""

NAME_MOST = 24
LIMITS: dict[str, int] = {"linkedin": 600, "x": places.NETWORKS["x"].limit, "story": 200}
"""The most characters of each text it may write."""


class MakerError(RuntimeError):
    """One line on why not, as the app or the agent is told."""


class NotAsked(MakerError):
    """The person has not asked for it, in this agent's pane, just now."""


# --- what it is given -------------------------------------------------------------------------


def given(week: Highlight, *, names: bool = False) -> list[tuple[str, str]]:
    """Everything about the person's week it is given, as the app lists it: what is measured, each
    with its name. Nothing here names a project unless ``names``."""
    found = [("The period", f"{week.label}, {week.this}")]
    found += [("Outcome", f"{one.figure} {one.what}") for one in words.outcomes_of(week)]
    if week.before is not None:
        then = []
        if week.before.agent_hours > 0:
            then.append(f"{words.hours_said(week.before.agent_hours)} of agent work")
        if week.before.tasks_done:
            then.append(f"{words.count(week.before.tasks_done, 'task')} done")
        if then:
            found.append((f"The {week.period} before", ", ".join(then)))
    if week.agent_hours > 0:
        found.append(("Prompts you typed", f"{week.prompts:,}"))
    if week.minutes_per_prompt is not None:
        found.append(("Work for each prompt", words.minutes_said(week.minutes_per_prompt)))
    if week.night_hours >= 1:
        found.append(("Agent work overnight", words.hours_said(week.night_hours)))
    if week.side_by_side > 1:
        found.append(("Most agents at once", str(week.side_by_side)))
    found += [("Worth noting", note) for note in words.notes_for(week)]
    if week.period == "week":
        days = [sum(hour.agents for hour in day) for day in week.hours]
        each = ", ".join(
            f"{DAYS[at][:3]} {int(hours)}" for at, hours in enumerate(days) if hours >= 1
        )
        if each:
            found.append(("Agent hours by day", each))
    if week.roles:
        found.append(("Agents started", ", ".join(f"{role} {many}" for role, many in week.roles)))
    if names and week.projects:
        found.append(("Project names", ", ".join(week.projects[:3])))
    return found


BRIEF = """\
You help one person make a card about their {period} with coding agents, and the words to go with
it, more their own. You are an agent rlx started for them. They are not waiting: work on your own,
then stop.

THE FIGURES are all you know of their {period}:
{given}

THE CARD has two lines over a picture. The first line is measured. Pick which:
{angles}
The second line is theirs: at most {line_most} characters, dry and human, from the figures. It
should sound like something they would say to a friend, not like a slogan.
The sky: {skies}. The shape: {shapes}.

THE WORDS: write {versions} versions that differ in idea, not in wording. Each has a short name, and
the same idea at three lengths: linkedin (at most {linkedin} characters), x (at most {x}), story
(at most {story}).

RULES
- Use a number only if it is in the figures. Invent nothing: no event, feeling, customer or result.
- Sound like a developer talking to a friend. Short sentences. The first line works alone.
- Never write: excited, thrilled, proud to announce, game-changer, 10x, journey, unlock, an
  exclamation mark, a rocket, an em dash, or "not X but Y".
- Never say agents replaced anyone. Say nothing of cost or tokens. Name no project, company or
  person{unless}. Do not advertise rlx.

TO HAND IT IN, write {draft} in this folder:
{{"first_line": "{first}", "line": "...", "sky": "dusk", "shape": "portrait",
 "versions": [{{"name": "...", "linkedin": "...", "x": "...", "story": "..."}}, ...]}}
then run exactly: {program} share draft {draft}
It says what to fix, if anything. Once it is taken, tell the person in two sentences what you made,
that it is in Your week, and that they can ask you for changes here. Then stop.

YOU NEVER OPEN OR POST ANYTHING BY YOURSELF. Only when the person types an instruction to, on its
own, like "post it on LinkedIn" or "open X with version 2", run: {program} share open linkedin (or
x, or instagram), with --version 1, 2 or 3. If they do not say where, it opens the place they last
chose, or says to ask them. It opens the page with the words in it; they paste the picture and they
post. If it refuses, tell them what it said, and do not try another way.
"""


def first_message(week: Highlight, *, names: bool = False) -> str:
    """The message it starts with: the brief, with everything it is given in it."""
    skies = ", ".join(f"{key} ({inks.name})" for key, inks in card.SKIES.items())
    return BRIEF.format(
        period=week.period,
        given="\n".join(f"- {label}: {value}" for label, value in given(week, names=names)),
        angles="\n".join(f"- {angle.key}: {angle.said}" for angle in words.angles(week)),
        first=words.angles(week)[0].key,
        line_most=words.LINE_LIMIT,
        skies=skies,
        shapes=", ".join(card.SIZES),
        versions=VERSIONS,
        unless=" but the project names above" if names and week.projects else "",
        draft=DRAFT_NAME,
        program=prog.word(),
        **LIMITS,
    )


# --- starting it ------------------------------------------------------------------------------


def project() -> ProjectInfo:
    """The project it works in: a folder of rlx's own, and a project whatever is around it
    (``workspace.find_project_root``)."""
    root = paths.your_week_dir()
    root.mkdir(parents=True, exist_ok=True)
    root = root.resolve()
    return ProjectInfo(id=project_id_for(root), root=root)


def at_work(store: ContextStore | None = None) -> FleetAgent | None:
    """The one that is still there, at work or at its prompt; ``None`` when there is none."""

    def look(found: ContextStore) -> FleetAgent | None:
        where = project_id_for(paths.your_week_dir().resolve())
        rows = found.fleet_agents(where, live_only=True)
        return rows[-1] if rows else None

    if store is not None:
        return look(store)
    with store_session() as owned:
        return look(owned)


def _spawn(message: str, size: tuple[int, int] | None) -> SpawnReceipt:
    from aisquare.core import agents, harness
    from aisquare.core.agent_adapters import default_adapter
    from aisquare.services import claude_accounts as accounts_service
    from aisquare.services import fleet

    place = project()
    adapter = default_adapter()
    commands = (prog.words("share", "draft"), prog.words("share", "open"))
    files = (place.root / DRAFT_NAME,)
    confined = adapter.confined_args(
        commands, files=files, ask=agents.held_command(adapter.id, commands, files)
    )
    if confined is None:
        raise MakerError("no agent here can be held to its own folder")
    with contextlib.suppress(Exception):  # not trusted: its agent asks, in its pane
        accounts_service.trust_for_start(place.root, role=harness.PLAIN_ROLE, agent=adapter.id)
    return fleet.spawn(
        place,
        harness.PLAIN_ROLE,
        label=LABEL,
        worktree=False,
        agent=adapter.id,
        permission_mode="dontAsk",
        prompt=message,
        agent_args=confined,
        board_context="none",
        hub=str(place.root),
        size=size,
    )


_start: Callable[[str, tuple[int, int] | None], SpawnReceipt] = _spawn
"""How the agent is started: the fleet's own spawn. Tests replace it: no test starts an agent."""


def runs_on() -> str:
    """Which agent it would be, and on which account, as the app says before it starts:
    ``Claude Code on work``. It asks the one account resolver, as the spawn does, so off the UI
    thread only; plain words where that cannot be resolved (the spawn then says why)."""
    from aisquare.core import claude_accounts as accounts_core
    from aisquare.core import harness
    from aisquare.core.agent_adapters import default_adapter
    from aisquare.services import claude_accounts as accounts_service

    adapter = default_adapter()
    try:
        account = accounts_service.choose(role=harness.PLAIN_ROLE, agent=adapter.id).account
    except Exception:
        return adapter.label
    return (
        adapter.label if account is None else f"{adapter.label} on {accounts_core.label(account)}"
    )


def start(
    week: Highlight, choices: CardChoices, *, size: tuple[int, int] | None = None
) -> SpawnReceipt:
    """Start it on ``week``: the figures kept for what it hands in, the last draft taken away, then
    the spawn. Off the UI thread only. Raises :class:`MakerError` or the fleet's own refusal."""
    if at_work() is not None:
        raise MakerError("your agent is already there: ask it for changes in its pane")
    message = first_message(week, names=choices.names)
    folder = project().root
    for name in (DRAFT_NAME,):
        (folder / name).unlink(missing_ok=True)
    made_path().unlink(missing_ok=True)
    _place_path().unlink(missing_ok=True)  # a new card: no place is chosen for it yet
    told = list(week.projects[:3]) if choices.names else []
    body = {"week": kept(week, choices.names), "choices": asdict(choices), "told": told}
    with _keeping():
        # Start is the latest word on every tick: no press made before it turns one on here.
        _write(_kept_path(), {**body, "pressed": dict.fromkeys(TICKS, time.time())})
    return _start(message, size)


# --- the figures kept for it ------------------------------------------------------------------


def _kept_path() -> Path:
    """The figures it was started on, outside its folder."""
    return paths.share_dir() / "making.json"


def made_path() -> Path:
    """What it handed in, for the page."""
    return paths.share_dir() / "made.json"


def _write(target: Path, body: Mapping[str, object]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    said = json.dumps(body, ensure_ascii=False, indent=1, default=str) + "\n"
    atomic.write_replacing(target, said, durable=False)


_KEEPING = threading.Lock()
"""Held, with :func:`_making_lock`, for every write of ``making.json``."""

KEEP_WAIT = 5.0
"""Seconds a window waits for another's write of ``making.json``, which takes a millisecond."""


@contextlib.contextmanager
def _keeping() -> Iterator[None]:
    """Every write of ``making.json``, read, merged and replaced whole: one at a time in this
    process (:data:`_KEEPING`) and across them (``making.lock``, ``core.locking``), as every rlx
    window of this home writes it, and two windows are two processes. The agent's own process reads
    it and never writes it."""
    with _KEEPING, locking.holding(paths.share_dir() / "making.lock", wait_s=KEEP_WAIT):
        yield


TICKS = ("hours", "names", "mark")
"""What the picture may show of the person: the ticks a page's press alone may turn on."""

TURNS_ON_FOR = 3.0
"""Seconds after it was made that a press may still turn its tick on. A press that took the tick
off in another window since, and could not be written, is on no record; but its page tries it for
longer than this before it gives it up (``your_week.KEEP_TRIES``), so no older press comes after."""


def page_now(
    week: Highlight,
    choices: CardChoices,
    *,
    seen: str = "",
    pressed: str | None = None,
    at: float | None = None,
) -> CardChoices | None:
    """The page as it is now, kept for what the agent opens for the person, while it makes a card:
    the choices the agent reads from then on, or ``None`` when no card is being made.

    Its privacy ticks (:data:`TICKS`) whatever period the page shows: they are one choice. The one
    the person just pressed (``pressed``) is taken as the page shows it; every other only ever
    turned off, so that the more private of the page and what was kept wins, and nothing turns a
    tick on but its own press. Two windows on one home show two pages, one of them stale: its press
    of the mark must not turn the hours back on.

    ``at``: when it was pressed (``time.time()``; now, when not said). A press can come late, after
    a wait for another window's write: it turns nothing on that was pressed since, in any window,
    nor anything once it is older than :data:`TURNS_ON_FOR`. However late, it turns its tick off.
    With a press on record from further ahead than that, the clock has been set back, and nobody
    can tell which came first: the next press on turns nothing on either, and the one after does.
    One case is left: set back between a press on that waits here and a later press off in another
    window, the clock gives the later one the earlier time, and the tick is on.

    Names, turned on, name the agent's period's projects: the page's own when it shows that period,
    else those the agent was told of at *Start* (none, unless names were on then).

    Its look (``choices``' first line, second line and sky) only when the page shows the agent's
    period. ``seen``: the draft (:attr:`Made.at`) the page took its card from, whose look is then
    the page's. Nothing unless their agent is there: a card is being made only while it is. A
    store that cannot say (locked, unreadable) is taken for the agent there: a write with no agent
    is harmless, a press lost is not. Off the UI thread; raises ``OSError`` for its caller to try
    again: a ``TimeoutError`` when another window holds ``making.lock`` past :data:`KEEP_WAIT`,
    the disk's own when it refuses the read or the write."""
    moment = time.time() if at is None else at
    try:
        agent_there = at_work() is not None
    except Exception:
        agent_there = True
    if not agent_there:
        return None
    with _keeping():
        body = _read(_kept_path())
        now = _as_the_page(body, week, choices, seen=seen, pressed=pressed, at=moment)
        if now is None:
            return None
        _write(_kept_path(), now)
        return _choices_in(now)


def page_kept(
    week: Highlight,
    choices: CardChoices,
    *,
    seen: str = "",
    pressed: str | None = None,
    at: float | None = None,
) -> bool:
    """Whether what the agent reads already says what :func:`page_now` would keep of the page, by
    an earlier write or another window's: one that failed then lost nothing. Reads, never writes,
    and waits for nobody; raises ``OSError`` when what the agent reads cannot be read."""
    body = _read(_kept_path())
    moment = time.time() if at is None else at
    now = _as_the_page(body, week, choices, seen=seen, pressed=pressed, at=moment)
    return now is None or all(
        now[said] == body.get(said, "") for said in ("week", "choices", "seen")
    )


def _as_the_page(
    body: dict[str, Any],
    week: Highlight,
    choices: CardChoices,
    *,
    seen: str,
    pressed: str | None,
    at: float,
) -> dict[str, Any] | None:
    """``making.json``'s ``body`` with the page on it, as :func:`page_now` says; ``None`` when no
    card is being made."""
    started_on = body.get("week")
    there = week_from(started_on) if isinstance(started_on, dict) else None
    if there is None or not isinstance(started_on, dict):
        return None
    was = _choices_in(body)
    times = body.get("pressed")
    presses = dict(times) if isinstance(times, dict) else {}
    recorded, now = presses.get(pressed), time.time()
    last = recorded if isinstance(recorded, (int, float)) else at
    late = at < last
    if pressed is not None and not late:
        presses[pressed] = at
    elif pressed is not None and last > now + TURNS_ON_FOR and getattr(choices, pressed):
        # Of a clock since set back. This press may be older than it, its write having waited, so
        # it turns nothing on; but the record starts over, or none would until that hour comes.
        presses[pressed] = now
    # Nor does a press from before the clock was set back, whose age nobody can tell, turn one on.
    turns_on = not late and 0 <= now - at <= TURNS_ON_FOR
    ticks: dict[str, Any] = {
        tick: getattr(choices, tick) and (getattr(was, tick) or (tick == pressed and turns_on))
        for tick in TICKS
    }
    same = there.key == week.key
    told = body.get("told")
    if not ticks["names"]:
        projects: list[str] = []
    elif same:
        projects = list(week.projects)
    else:
        known = [one for one in told if isinstance(one, str)] if isinstance(told, list) else []
        projects = list(there.projects) or known
    return {
        **body,
        "week": {**started_on, "projects": projects},
        "choices": asdict(replace(choices if same else was, **ticks)),
        "seen": seen if same else body.get("seen", ""),
        "pressed": presses,
    }


def ticks_kept() -> CardChoices | None:
    """The choices kept for the card being made, its privacy ticks among them; ``None`` when no
    card is being made. Raises ``OSError`` when they cannot be read."""
    try:
        return _making()[1]
    except MakerError:
        return None


def _choices_in(body: Mapping[str, Any]) -> CardChoices:
    try:
        return CardChoices(**(body.get("choices") or {}))
    except TypeError:
        return CardChoices()


def _place_path() -> Path:
    """The place the person last chose: on the page, or in a go-ahead that named it. A file of its
    own, written by the page and by the agent's ``share open``, so neither writes the other's."""
    return paths.share_dir() / "place.json"


def chose(network: Network) -> None:
    """``network`` is the place the person chose last, for the card being made."""
    _write(_place_path(), {"place": network})


def last_chosen() -> Network | None:
    return place_named(str(_read(_place_path()).get("place") or ""))


def _read(source: Path) -> dict[str, Any]:
    """``source``'s JSON; ``{}`` when it is not there, or is none. Tried again while Windows says it
    is busy, as it does for a moment while another window replaces it. Any other ``OSError`` is
    raised: a file that cannot be read now is not one with nothing in it."""
    try:
        said = paths.despite_windows_contention(lambda: source.read_text(encoding="utf-8"))
        found = json.loads(said)
    except (FileNotFoundError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def kept(week: Highlight, names: bool) -> dict[str, object]:
    """``week`` as JSON, with what was done, by name, left out; its projects only with ``names``."""
    body = asdict(replace(week, done=(), projects=week.projects if names else ()))
    body["since"], body["until"] = week.since.isoformat(), week.until.isoformat()
    body["hands_off"] = week.hands_off.total_seconds()
    return body


def week_from(body: Mapping[str, Any]) -> Highlight | None:
    """:func:`kept`'s JSON as figures again; ``None`` when it is not that."""
    try:
        fields = dict(body)
        period: Period = "month" if fields["period"] == "month" else "week"
        before = fields.get("before")
        busiest = fields.get("busiest_day")
        return Highlight(
            **{
                **fields,
                "period": period,
                "since": datetime.fromisoformat(fields["since"]),
                "until": datetime.fromisoformat(fields["until"]),
                "hands_off": timedelta(seconds=fields["hands_off"]),
                "hours": tuple(tuple(Hour(**hour) for hour in day) for day in fields["hours"]),
                "projects": tuple(fields["projects"]),
                "notes": tuple(fields["notes"]),
                "done": (),
                "roles": tuple((role, many) for role, many in fields["roles"]),
                "before": None if before is None else Before(**before),
                "busiest_day": None if busiest is None else (busiest[0], busiest[1]),
            }
        )
    except (KeyError, TypeError, ValueError):
        return None


# --- what it hands in -------------------------------------------------------------------------


@dataclass(frozen=True)
class Version:
    """One version of the words, at each network's length."""

    name: str
    linkedin: str
    x: str
    story: str

    def text(self, network: Network) -> str:
        if network == "linkedin":
            return self.linkedin
        return self.x if network == "x" else self.story


@dataclass(frozen=True)
class Made:
    """What it made: the card's options and three versions of the words."""

    key: str
    """The period it is of (``Highlight.key``)."""
    first_line: str
    line: str
    sky: Sky
    shape: Shape
    versions: tuple[Version, ...]
    at: str = ""
    check: tuple[str, ...] = ()
    """What the person should look at before posting: a number their figures do not hold."""


_TOKEN = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?|[a-z]+")
_UNITS = {
    "pr": "pull requests", "prs": "pull requests", "task": "tasks", "tasks": "tasks",
    "hour": "hours", "hours": "hours", "h": "hours", "hrs": "hours",
    "minute": "minutes", "minutes": "minutes", "min": "minutes", "mins": "minutes",
    "prompt": "prompts", "prompts": "prompts", "agent": "agents", "agents": "agents",
    "week": "weeks", "weeks": "weeks", "day": "days", "days": "days", "session": "sessions",
    "sessions": "sessions",
}  # fmt: skip
"""What a number in the words can be a number of."""
_UNIT_NEAR = 2
"""How many words may stand between a number and what it counts: ``14 merged pull requests``."""
_LABEL_UNITS = {
    "Prompts you typed": "prompts", "Most agents at once": "agents", "Agents started": "agents",
    "Agent hours by day": "hours", "Outcome": "hours",
}  # fmt: skip
"""What the numbers of a figure count where its value does not say: ``71 of those while you typed
nothing``."""
_SMALL = (
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen",
    "nineteen",
)  # fmt: skip
_TENS = ("twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")
_WORTH = {
    **{word: at for at, word in enumerate(_SMALL)},
    **{word: 10 * at for at, word in enumerate(_TENS, start=2)},
    "dozen": 12, "hundred": 100, "thousand": 1000,
}  # fmt: skip


@dataclass(frozen=True)
class Counted:
    """One number in the words, and what it counts where they say."""

    value: str
    unit: str = ""
    said: str = ""


def _number_at(tokens: Sequence[str], at: int) -> tuple[str, int]:
    """The number that starts at ``tokens[at]``, in digits or in words, and where it ends; ``""``
    when none does."""
    if tokens[at][0].isdigit():
        return tokens[at].replace(",", ""), at + 1
    total = part = 0
    end = at
    while end < len(tokens) and tokens[end] in _WORTH:
        worth = _WORTH[tokens[end]]
        if worth in (12, 100, 1000) and tokens[end] != "twelve":
            part = max(part, 1) * worth
            if worth == 1000:
                total, part = total + part, 0
        else:
            part += worth
        end += 1
    return (str(total + part), end) if end > at else ("", at)


def counted_in(text: str) -> list[Counted]:
    """The numbers ``text`` says, each with what it counts. One in words counts only with that, or
    from ten up: ``one of us`` is no figure."""
    plain = re.sub(r"pull[ -]requests?", "prs", text.lower()).replace("-", " ")
    plain = re.sub(r"\bweek (?=\d)", "weeknumber ", plain)  # week 50, and not ``last week: 14``
    tokens = _TOKEN.findall(plain)
    found: list[Counted] = []
    at = 0
    while at < len(tokens):
        if at and tokens[at - 1] == "weeknumber" and tokens[at].isdigit():
            found.append(Counted(tokens[at], "the week's number", f"week {tokens[at]}"))
            at += 1
            continue
        value, end = _number_at(tokens, at)
        if not value:
            at += 1
            continue
        unit, last = "", end
        for near in range(end, min(end + _UNIT_NEAR + 1, len(tokens))):
            if tokens[near][0].isdigit() or tokens[near] in _WORTH:
                break
            if tokens[near] in _UNITS:
                unit, last = _UNITS[tokens[near]], near + 1
                break
        in_digits = tokens[at][0].isdigit()
        if in_digits or unit or int(value) >= 10:
            number = tokens[at] if in_digits else " ".join(tokens[at:end])
            found.append(Counted(value, unit, f"{number} {unit}".strip() if last > end else number))
        at = end
    return found


def numbers_not_in(text: str, week: Highlight, *, names: bool = False) -> list[str]:
    """The numbers ``text`` says that the figures do not, as it says them: one that counts
    something is held to the figures that count the same, so ``50 pull requests`` is none of
    ``week 50``."""
    known: set[tuple[str, str]] = set()
    for label, value in given(week, names=names):
        if label != "Project names":
            unit = _LABEL_UNITS.get(label, "")
            known |= {(one.value, one.unit or unit) for one in counted_in(value)}
    for angle in words.angles(week):
        known |= {(one.value, one.unit) for one in counted_in(angle.said)}
    values = {value for value, unit in known if unit != "the week's number"}
    wrong = [
        one.said
        for one in counted_in(text)
        if ((one.value, one.unit) not in known if one.unit else one.value not in values)
    ]
    return list(dict.fromkeys(wrong))


def _words_checked(value: object, most: int, what: str, wrong: list[str]) -> str:
    said = redact(value.strip(), RedactionLevel.strict) if isinstance(value, str) else ""
    if not said:
        wrong.append(f"{what} is missing")
    elif len(said) > most:
        wrong.append(f"{what} is {len(said)} characters: at most {most}")
    elif "!" in said:
        wrong.append(f"{what} has an exclamation mark")
    return said


def made_from(body: object, week: Highlight, choices: CardChoices) -> Made:
    """The draft in ``body``, checked whole. Raises :class:`MakerError` with everything to fix."""
    if not isinstance(body, dict):
        raise MakerError(f"{DRAFT_NAME} holds no JSON object")
    wrong: list[str] = []
    offered = [angle.key for angle in words.angles(week)]
    first = body.get("first_line")
    if first not in offered:
        wrong.append(f"first_line is one of: {', '.join(offered)}")
    sky = next((key for key in card.SKIES if key == body.get("sky")), None)
    if sky is None:
        wrong.append(f"sky is one of: {', '.join(card.SKIES)}")
    shape = next((key for key in card.SIZES if key == body.get("shape")), None)
    if shape is None:
        wrong.append(f"shape is one of: {', '.join(card.SIZES)}")
    line = _words_checked(body.get("line"), words.LINE_LIMIT, "line", wrong)
    rows = body.get("versions")
    versions: list[Version] = []
    if not isinstance(rows, list) or len(rows) != VERSIONS:
        wrong.append(f"versions holds exactly {VERSIONS}")
        rows = []
    for at, row in enumerate(rows, start=1):
        found = row if isinstance(row, dict) else {}
        versions.append(
            Version(
                _words_checked(found.get("name"), NAME_MOST, f"version {at}'s name", wrong),
                *(
                    _words_checked(found.get(key), most, f"version {at}'s {key}", wrong)
                    for key, most in LIMITS.items()
                ),
            )
        )
    if wrong or sky is None or shape is None or not isinstance(first, str):
        raise MakerError("; ".join(wrong))
    said = " . ".join([line, *(getattr(one, key) for one in versions for key in LIMITS)])
    check = tuple(
        f"\u201c{number}\u201d is not in your figures"
        for number in numbers_not_in(said, week, names=choices.names)
    )
    return Made(week.key, first, line, sky, shape, tuple(versions), _now().isoformat(), check)


def _now() -> datetime:
    return datetime.now(tz=UTC)


def _making() -> tuple[Highlight, CardChoices]:
    return _card_in(_read(_kept_path()))


def _card_in(body: Mapping[str, Any]) -> tuple[Highlight, CardChoices]:
    week = week_from(body.get("week") or {})
    if week is None:
        raise MakerError("there is no card being made: it starts from Your week")
    return week, _choices_in(body)


def hand_in(file: Path) -> Made:
    """Take the draft in ``file``, which is the agent's own :data:`DRAFT_NAME` and no other file.
    Raises :class:`MakerError` with everything to fix."""
    ours = project().root / DRAFT_NAME
    try:
        if file.resolve() != ours or file.is_symlink():
            raise MakerError(f"only {DRAFT_NAME} in its own folder is taken")
        raw = ours.read_bytes()[: DRAFT_MOST + 1]
    except OSError as exc:
        raise MakerError(f"{DRAFT_NAME} cannot be read ({exc.strerror or exc})") from exc
    if len(raw) > DRAFT_MOST:
        raise MakerError(f"{DRAFT_NAME} is too long")
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise MakerError(f"{DRAFT_NAME} is not JSON ({exc})") from exc
    week, choices = _making()
    made = made_from(body, week, choices)
    _write(made_path(), asdict(made))
    return made


def made_for(key: str) -> Made | None:
    """What was made for the period ``key``, when there is something. Raises ``OSError`` when it
    cannot be read."""
    body = _read(made_path())
    if body.get("key") != key:
        return None
    try:
        versions = tuple(Version(**row) for row in body["versions"])
        return Made(**{**body, "versions": versions, "check": tuple(body.get("check", ()))})
    except (KeyError, TypeError):
        return None


def made_at() -> float | None:
    """When something was last handed in, as its file says: what the app watches for."""
    try:
        return made_path().stat().st_mtime
    except OSError:
        return None


# --- the person's go-ahead --------------------------------------------------------------------

_VERSION = (
    r"(?:(?:version|number|option|v) ?(?P<{0}>[1-9])"
    r"|the (?P<{0}_word>first|second|third|1st|2nd|3rd)(?: one| version)?)"
)
_PLACE_WORDS: dict[str, Network] = {
    "linkedin": "linkedin", "linked in": "linkedin", "x": "x", "twitter": "x",
    "instagram story": "instagram", "instagram": "instagram", "insta": "instagram",
    "story": "instagram",
}  # fmt: skip
_A_PLACE = rf"(?:{'|'.join(_PLACE_WORDS)})\b"
_GOOD = (
    r"(?:ok|okay|yes|yep|yeah|sure|good|great|nice|perfect|lovely|cool|fine|thanks|thank you|done"
    r"|all good|love it|i love it|i like it|good job|nice work|well done|that works|works for me"
    r"|please|now)"
)
_SAID_YES = re.compile(
    rf"{_GOOD}"
    rf"|(?:(?:it|this|that|{_VERSION.format('liked')})(?: is|'s))? ?"
    r"(?:looks )?(?:good|great|fine|perfect|lovely|the one|the best|best)"
)
"""A clause that only says they are content."""
_INSTRUCTION = re.compile(
    rf"(?:{_GOOD} (?=(?:and|now|then|please|go) ))?"
    r"(?:(?:ok|okay|yes|and|now|then|so|please|just|let's|go ahead and) )*"
    r"(?P<verb>post|share|publish|upload|open|tweet)"
    r"(?: (?:it|this|that|them|this one|that one|the post|the card|the picture|the draft))?"
    rf"(?: (?:(?:with|as|use) )?{_VERSION.format('version')})?"
    rf"(?P<places>(?: (?:and |& )?(?:(?:on|to|in|onto|as) )?(?:my |the |a )?{_A_PLACE})*)"
    rf"(?: (?:(?:with|as|use) )?{_VERSION.format('late')})?"
    r"(?: (?:there|now|please|again|for me|then|thanks))*"
)
"""A clause that tells it to open a place, in words that can mean nothing else."""
CLAUSE_ENDS = r"[,.;:!\n\u2014]+"
_WHICH = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3}


@dataclass(frozen=True)
class GoAhead:
    """What a person's message told it to open."""

    places: tuple[Network, ...] = ()
    """The places it names; none: the one they last chose."""
    version: int | None = None
    """The version it names."""


def go_ahead_in(text: str) -> GoAhead | None:
    """The go-ahead in a person's ``text``; ``None`` when it is not one.

    It is one only when the whole message is: an instruction to post, share or open, with at most
    a place, a version and a word that they are content. ``post it on LinkedIn``, ``great, open X
    with version 2``. A message that says anything else besides is not, whatever words are in it:
    an edit (``make the post shorter``), a question (``is this ready to post?``), a condition, a
    no. What it costs is that they say it once more, on its own, with the last words seen."""
    said = text.lower().replace("\u2019", "'")
    named: list[Network] = []
    version: int | None = None
    told = False
    for clause in filter(None, (" ".join(one.split()) for one in re.split(CLAUSE_ENDS, said))):
        if found := _INSTRUCTION.fullmatch(clause):
            here = [_PLACE_WORDS[word] for word in re.findall(_A_PLACE, found["places"])]
            if found["verb"] == "tweet":
                here.append("x")
            if found["verb"] == "open" and not here:
                return None  # open what?
            told = True
            named += here
        elif not (found := _SAID_YES.fullmatch(clause)):
            return None
        for key, value in found.groupdict().items():
            if value and key not in ("verb", "places"):
                version = _WHICH.get(value) or int(value)
    return GoAhead(tuple(dict.fromkeys(named)), version) if told else None


def go_ahead(
    store: ContextStore,
    network: Network,
    version: int,
    environ: Mapping[str, str],
    now: datetime,
) -> str:
    """The go-ahead this command runs on: what names it, from the turn the person started by typing
    in this agent's pane, as an instruction to open ``network`` (:func:`go_ahead_in`) and with
    ``version`` if they named one. Raises :class:`NotAsked`, saying why, for anything else."""
    row = store.get_fleet_agent(environ.get(AGENT_ENV, "")) if environ.get(AGENT_ENV) else None
    if row is None or row.ended_at is not None or row.project_id != project().id:
        raise NotAsked("only the agent started from Your week can open it, in its own pane")
    if row.session_id is None:
        raise NotAsked("the person has typed nothing here yet")
    turns = [
        turn
        for turn in store.outcome_turns(now - GO_AHEAD_LASTS, now + PROMPT_NEAR)
        if turn.session_id == row.session_id
    ]
    name = places.NETWORKS[network].name
    ask = f'if they want it opened, ask them to type "post it on {name}" here and nothing else'
    if not turns:
        raise NotAsked(f"the person has asked for nothing in the last few minutes: {ask}")
    turn = max(turns, key=lambda one: one.started_at)
    if turn.origin != prompt_origin.HUMAN_TYPED or turn.ended_at is not None:
        raise NotAsked(f"the person did not start this turn by typing here: {ask}")
    # Its hook stamps the turn and then keeps the words, so the turn's own come after its start;
    # those kept just before it are another turn's.
    kept_words = [
        prompt
        for prompt in store.recent_prompts(turn.project_id, limit=10)
        if timedelta(0) <= prompt.created_at - turn.started_at <= PROMPT_NEAR
    ]
    if not kept_words:
        raise NotAsked("rlx kept no words of what they typed: they open it in Your week")
    told = go_ahead_in(min(kept_words, key=lambda prompt: prompt.created_at).text)
    if told is None or (told.places and network not in told.places):
        raise NotAsked(f"what they typed does not tell you to open {name}: {ask}")
    if not told.places:
        last = last_chosen()
        if last is None:
            raise NotAsked("they did not say where: ask them which, LinkedIn, X or Instagram")
        if last != network:
            raise NotAsked(f"they did not say where, and last chose {places.NETWORKS[last].name}")
    if told.version not in (None, version):
        raise NotAsked(f"they asked for version {told.version}: --version {told.version}")
    return f"{row.session_id}:{turn.started_at.isoformat()}:{network}"


def _spent_path() -> Path:
    return paths.share_dir() / "opened.json"


def _spend(key: str) -> None:
    """A go-ahead opens a place once."""
    used = _read(_spent_path()).get("used")
    kept_keys = [one for one in used if isinstance(one, str)] if isinstance(used, list) else []
    if key in kept_keys:
        raise NotAsked("that was opened once already: they ask again for another")
    _write(_spent_path(), {"used": [*kept_keys, key][-20:]})


def place_named(value: str) -> Network | None:
    """The place ``value`` names, of those that can be opened."""
    return next((place for place in places.NETWORKS if place == value.strip().lower()), None)


def open_for_person(
    network: Network, version: int, *, environ: Mapping[str, str] | None = None
) -> places.Opened:
    """Open ``network`` with a version of what was handed in, on the person's go-ahead alone
    (:func:`go_ahead`): the picture on the clipboard, the page with the words. Raises
    :class:`NotAsked` or :class:`MakerError`."""
    env = os.environ if environ is None else environ
    with store_session() as store:
        key = go_ahead(store, network, version, env, _now())
    body = _read(_kept_path())  # once: what may be named and what is shown go together
    week, choices = _card_in(body)
    made = made_for(week.key)
    if made is None:
        raise MakerError(
            f"nothing is handed in yet: {prog.words('share', 'draft', DRAFT_NAME)} first"
        )
    if not 1 <= version <= len(made.versions):
        raise MakerError(f"--version is 1 to {len(made.versions)}")
    shape = "story" if network == "instagram" else made.shape
    # The look is the agent's until the page has shown it; from then on it is the page's.
    seen = made.at and body.get("seen") == made.at
    picked = choices if seen else card_choices(made, choices)
    text = made.versions[version - 1].text(network)
    named = [] if picked.names else _named_in(f"{text}\n{picked.line}", body.get("told"))
    if named:
        raise MakerError(
            f"version {version} names {', '.join(named)}, and Name my projects is off now: write "
            "it without, hand it in, and ask them again"
        )
    _spend(key)
    png = card.draw_card(week, shape, picked)
    chose(network)
    return places.take_to(network, text, png, places.picture_name(week, shape))


def _named_in(text: str, told: object) -> list[str]:
    """The projects ``text`` names, of those the agent was told."""
    known = [one for one in told if isinstance(one, str)] if isinstance(told, list) else []
    return [one for one in known if re.search(rf"(?<!\w){re.escape(one)}(?!\w)", text, re.I)]


def words_of(network: Network, version: int) -> str | None:
    """A version's words for ``network``, of what was handed in; ``None`` when there is none, or it
    cannot be read."""
    try:
        made = made_for(_making()[0].key)
    except (MakerError, OSError):
        return None
    if made is None or not 1 <= version <= len(made.versions):
        return None
    return made.versions[version - 1].text(network)


def card_choices(made: Made, choices: CardChoices) -> CardChoices:
    """The card as it was made: its first line, its second, its sky; the person's own ticks kept."""
    return replace(choices, angle=made.first_line, line=made.line, sky=made.sky)


def summary_of(made: Made) -> Sequence[str]:
    """What the agent is told it handed in."""
    lines = [f"Taken. {len(made.versions)} versions are in Your week, with the card."]
    if made.check:
        lines.append(
            f"Check: {'; '.join(made.check)}. Take them out, unless the person gave them to you."
        )
    return lines
