"""*Your week*'s words: the card's two lines, the summary to copy, and a post to start from.

**The card's first line** is measured: what your agents did (:func:`angles`, the ones this period's
figures bear out, the strongest first).

**Its second line is yours** to change. It starts as one of :func:`suggestions`: up to five, each
built from this period's own figures and from nothing else, so no two people's are alike and no
number in them is made up. Any other words may take its place, or none: an empty line is no line.

**The summary** (:func:`summary`) is the week as plain text, projects and finished tasks by name,
for a stand-up or a weekly note. It is copied when asked for and goes nowhere else.

**The post** (:func:`post`) is a start: up to three voices a network (:func:`voices_for`), within
its length. It adds to the picture and never repeats its first line, so ten people's posts do not
read as one, and it sells nothing. It says nothing the figures do not, and names no project unless
the names were turned on.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Literal

from aisquare.services.share.highlight import Highlight

Network = Literal["linkedin", "x", "instagram", "tiktok"]
Voice = Literal["calm", "playful", "numbers"]

VOICES: tuple[Voice, ...] = ("calm", "playful", "numbers")
VOICE_LABELS: dict[Voice, str] = {"calm": "Calm", "playful": "Playful", "numbers": "Numbers"}

QUESTION = "How do you relax at work?"
"""What a card asks back, beside rlx's mark; it goes with the mark."""

LINK = "aisquare.studio/rlx"
"""Where a reader finds rlx, beside its mark on the card: the post itself sells nothing."""

TAG = "#ThenRelax"
"""The one tag a post may end on, rlx's own line (*Tell the manager the goal. Then relax.*), so
they can be found together. It goes with rlx's mark, and where posts are found by their tags
(:data:`TAGGED`); the page says it is a suggestion like the rest."""

TAGGED: frozenset[Network] = frozenset(("x", "instagram", "tiktok"))
"""The networks a post starts out with :data:`TAG` on."""

SUGGESTIONS = 5
"""The most lines that are suggested."""

LINE_LIMIT = 44
"""The most the card's second line has room for."""


@dataclass(frozen=True)
class Angle:
    """One measured headline: ``lines`` as the card breaks it, ``said`` as a sentence."""

    key: str
    name: str
    """What the app calls it."""
    lines: tuple[str, ...]
    said: str


def count(number: int, one: str, many: str | None = None) -> str:
    """``1 task``, ``23 tasks``, ``1,204 tasks``."""
    return f"{number:,} {one if number == 1 else many or one + 's'}"


def hours_said(hours: float) -> str:
    """``96 hours``, ``1 hour``, ``40 minutes``: never more than was measured (rounded down)."""
    if hours >= 1:
        return count(int(hours), "hour")
    minutes = int(hours * 60)
    return count(minutes, "minute") if minutes else "under a minute"


def stretch_said(stretch: timedelta) -> str:
    return hours_said(stretch.total_seconds() / 3600)


def minutes_said(minutes: float) -> str:
    """What one prompt bought: ``47 min``, ``2 h 5 min``."""
    whole = int(minutes)
    if whole < 60:
        return f"{whole} min" if whole else "under 1 min"
    hours, rest = divmod(whole, 60)
    return f"{hours} h {rest} min" if rest else f"{hours} h"


def angles(week: Highlight) -> list[Angle]:
    """The headlines ``week`` bears out, the one the card opens on first: never none. Hours are
    said only where some were measured: a week of tasks alone opens on its tasks."""
    found: list[Angle] = []

    def add(key: str, name: str, *lines: str) -> None:
        found.append(Angle(key, name, lines, " ".join(lines)))

    if week.agent_hours > 0:
        add("hours", "Hours worked", "My agents", f"worked {hours_said(week.agent_hours)}.")
    if week.hands_off >= timedelta(hours=2):
        add(
            "hands-off", "Hands off", f"{stretch_said(week.hands_off)} without", "a prompt from me."
        )
    if week.night_hours >= 2:
        add("night", "Overnight", "My agents worked", f"{hours_said(week.night_hours)} overnight.")
    if week.minutes_per_prompt is not None and week.minutes_per_prompt >= 5:
        add(
            "prompt",
            "One prompt",
            "One prompt.",
            f"{minutes_said(week.minutes_per_prompt)} of work.",
        )
    if week.tasks_done >= (3 if found else 1):
        add("tasks", "Tasks done", "My agents finished", f"{count(week.tasks_done, 'task')}.")
    if week.prs_merged is not None and week.prs_merged >= (2 if found else 1):
        add("merged", "Merged", count(week.prs_merged, "pull request"), "merged.")
    if not found:
        add("quiet", "A quiet one", f"A quiet {week.period}.")
    return found


@dataclass(frozen=True)
class Suggestion:
    """One second line, from the period's own figures."""

    key: str
    line: str


def suggestions(week: Highlight, angle: str = "hours") -> list[Suggestion]:
    """Up to :data:`SUGGESTIONS` lines for the card's second, the best first: each one a figure of
    ``week`` as it was measured (an hour is rounded down, as everywhere), none of them what the
    first line (``angle``) says already."""
    found: list[Suggestion] = []

    def add(key: str, line: str, *, unless: str = "") -> None:
        if angle != (unless or key) and len(line) <= LINE_LIMIT:
            found.append(Suggestion(key, line))

    def part(hours: float, rest: str) -> str:
        """``71 of them overnight.`` after the hours; ``71 hours overnight.`` after another."""
        of_them = angle == "hours" and hours < week.agent_hours
        return f"{int(hours):,} of them {rest}" if of_them else f"{hours_said(hours)} {rest}"

    if week.unattended_hours >= 2:
        add("unattended", part(week.unattended_hours, "while I typed nothing."))
    if week.hands_off >= timedelta(hours=2):
        said = f"{stretch_said(week.hands_off)} straight without a prompt from me."
        add("stretch", said, unless="hands-off")
    if any("biggest week" in note for note in week.notes):
        add("record", "Their biggest week yet.")
    if week.busiest_day is not None and week.busiest_day[1] >= 2 and week.period == "week":
        day, hours = week.busiest_day
        add("day", f"{day} alone was {hours_said(hours)}.")
    if week.prs_merged is not None and week.prs_merged >= 2:
        add("merged", f"{week.prs_merged:,} pull requests merged.")
    if week.night_hours >= 2:
        add("night", part(week.night_hours, "overnight."))
    if week.tasks_done >= 2:
        add("tasks", f"{count(week.tasks_done, 'task')} done.")
    if week.prompts:
        add("prompts", f"I typed {count(week.prompts, 'prompt')}.", unless="prompt")
    return found[:SUGGESTIONS]


def second_line(words: str) -> str:
    """``words`` as the card's second line: as they were typed, with a full stop when they end in
    no mark of their own; none for none."""
    said = " ".join(words.split())
    return said if not said or said[-1] in ".!?\u2026" else f"{said}."


def small_line(week: Highlight, angle: str = "hours") -> str:
    """The card's one small figure, never the headline's own again."""
    if angle != "prompt" and week.minutes_per_prompt is not None and week.minutes_per_prompt >= 5:
        return f"1 prompt = {minutes_said(week.minutes_per_prompt)} of work"
    if angle != "tasks" and week.tasks_done:
        return f"{count(week.tasks_done, 'task')} done"
    if angle != "hours" and week.agent_hours > 0:
        return f"{hours_said(week.agent_hours)} of agent work"
    return f"{count(week.sessions, 'session')}" if week.sessions else ""


# --- the outcomes, as the page and the summary say them ----------------------------------------


@dataclass(frozen=True)
class Outcome:
    """One outcome: its figure, what it counts, and how it stands against the period before."""

    figure: str
    what: str
    change: str = ""


def _change(now: int, then: int | None, week: Highlight) -> str:
    """``3 more than the week before``; the same point of it while this one runs."""
    if then is None:
        return ""
    last = f"the {week.period} before"
    point = " by now" if week.in_progress else ""
    if now == then:
        return f"as many as {last}{point}"
    more = "more" if now > then else "fewer"
    return f"{abs(now - then):,} {more} than {last}{point}"


def outcomes_of(week: Highlight) -> list[Outcome]:
    """What the period came to, what got done first. What was not measured is left out."""
    then = week.before
    found: list[Outcome] = []
    if week.prs_merged:
        before = then.prs_merged if then is not None else None
        what = "pull request merged" if week.prs_merged == 1 else "pull requests merged"
        found.append(Outcome(f"{week.prs_merged:,}", what, _change(week.prs_merged, before, week)))
    if week.tasks_done:
        before = then.tasks_done if then is not None else None
        what = "task done" if week.tasks_done == 1 else "tasks done"
        found.append(Outcome(f"{week.tasks_done:,}", what, _change(week.tasks_done, before, week)))
    if week.agent_hours >= 1:
        before = int(then.agent_hours) if then is not None else None
        hours = int(week.agent_hours)
        what = "hour of agent work" if hours == 1 else "hours of agent work"
        found.append(Outcome(f"{hours:,}", what, _change(hours, before, week)))
    elif week.agent_hours > 0:
        figure, unit = hours_said(week.agent_hours).split(" ", 1)
        found.append(Outcome(figure, f"{unit} of agent work"))
    if week.unattended_hours >= 1:
        hours = int(week.unattended_hours)
        found.append(Outcome(f"{hours:,}", "of those while you typed nothing"))
    if week.hands_off >= timedelta(hours=1):
        figure, unit = stretch_said(week.hands_off).split(" ", 1)
        found.append(Outcome(figure, f"{unit} straight with no prompt from you"))
    return found


def notes_for(week: Highlight) -> list[str]:
    """What is worth noting in it: its records and firsts, then its busiest day."""
    said = list(week.notes)
    if week.busiest_day is not None and week.busiest_day[1] >= 1:
        day, hours = week.busiest_day
        said.append(f"{day} was the busiest day: {hours_said(hours)} of agent work.")
    return said


def summary(week: Highlight) -> str:
    """The period as plain text, with its projects and finished tasks by name: for a stand-up or a
    weekly note, when the person copies it."""
    title = week.label[0].upper() + week.label[1:]
    lines = [title, ""]
    for outcome in outcomes_of(week):
        change = f" ({outcome.change})" if outcome.change else ""
        lines.append(f"- {outcome.figure} {outcome.what}{change}")
    for project in week.done:
        merged = (
            f": {count(project.prs_merged, 'pull request')} merged" if project.prs_merged else ""
        )
        lines += ["", f"{project.name}{merged}"]
        lines += [f"- {task}" for task in project.tasks]
    return "\n".join(lines) + "\n"


# --- the style, and the picture in words ------------------------------------------------------


def style_of(week: Highlight) -> str:
    """One true label for how the period went, by a rule anyone can check: what a month's card
    says beside its name. Never a rank: rlx has nobody to compare you with."""
    weekend = sum(hour.agents for day in week.hours[5:] for hour in day)
    all_days = sum(hour.agents for day in week.hours for hour in day)
    if week.night_share > 0.5:
        return "Night shift"
    if week.side_by_side >= 8:
        return "Conductor"
    if week.minutes_per_prompt is not None and week.minutes_per_prompt >= 60:
        return "Long leash"
    if all_days and weekend / all_days > 1 / 3:
        return "Weekender"
    if week.minutes_per_prompt is not None and week.minutes_per_prompt < 10:
        return "Close collaborator"
    return "Steady hand"


def alt_text(
    week: Highlight, *, line: str = "", angle: Angle | None = None, hours: bool = True
) -> str:
    """The card in words, for people who hear it: what it says, then what its picture shows."""
    chosen = angle if angle is not None else angles(week)[0]
    parts = [f"A card for {week.label}.", chosen.said]
    if line.strip():
        parts.append(second_line(line))
    if hours and week.agent_hours > 0:
        worked = sum(1 for day in week.hours for hour in day if hour.agents > 0.02)
        typed = sum(1 for day in week.hours for hour in day if hour.typed)
        shown = "the week" if week.period == "week" else "an average week of the month"
        parts.append(
            f"The picture is a low sun over water. The lights on the water are {shown}, hour by "
            f"hour: agents were at work in {worked} of its 168 hours, and I typed in {typed}."
        )
    else:
        parts.append("The picture is a low sun over water.")
    small = small_line(week, chosen.key)
    if small:
        parts.append(f"{small}.")
    return " ".join(parts)


# --- the post -------------------------------------------------------------------------------


def voices_for(network: Network) -> tuple[Voice, ...]:
    """The voices ``network`` is offered: a caption has no use for a list of numbers."""
    return VOICES if network in ("linkedin", "x") else ("calm", "playful")


def minutes_long(minutes: float) -> str:
    """:func:`minutes_said` as a sentence says it: ``47 minutes``, ``1 hour 15 minutes``."""
    whole = int(minutes)
    if whole < 60:
        return count(whole, "minute") if whole else "under a minute"
    hours, rest = divmod(whole, 60)
    return count(hours, "hour") + (f" {count(rest, 'minute')}" if rest else "")


def post(
    week: Highlight,
    network: Network = "linkedin",
    voice: Voice = "playful",
    *,
    line: str = "",
    helped: str = "",
    names: bool = False,
    hours: bool = True,
    mark: bool = True,
) -> str:
    """The post's text to start from. ``line``: the card's second, left out when it is empty.
    ``helped``: what helped most, for LinkedIn's *Numbers*. ``names``: say which projects (you
    turned it on). ``hours``: the picture shows your hours, so the words may say what its lights
    are. ``mark``: the card has rlx's mark, so the post may have :data:`TAG`."""
    mine = second_line(line)
    tag = TAG if mark and network in TAGGED else ""
    where = f"On {', '.join(week.projects[:3])}." if names and week.projects else ""
    if not week.agent_hours > 0:
        opening = f"{_got_done(week) or 'Not much'} {week.this}."
        said = _sentences(opening, "" if mine.rstrip(".") in opening else mine)
        return _paragraphs(said, where if network == "linkedin" else "", tag)
    worked = hours_said(week.agent_hours)
    typed = count(week.prompts, "prompt")
    if voice not in voices_for(network):
        voice = "playful"
    if network in ("instagram", "tiktok"):
        if voice == "playful":
            there = "I was there for some of it." if week.prompts else ""
            said = _sentences(f"{worked} of agent work {week.this}.", mine, there)
        elif hours:
            total = f"{worked} of work from my agents {week.this}."
            said = _sentences(total, mine, "Every light is an hour of it. The white ones are me.")
        else:
            said = _sentences(f"My agents worked {worked} {week.this}.", mine)
        return _paragraphs(said, tag)
    if network == "x":
        if voice == "calm" and week.prompts:
            said = _sentences(f"{typed} from me. {worked} of work from my agents.", mine)
        elif voice == "numbers" and week.minutes_per_prompt is not None:
            said = _sentences(
                f"Averaged over {_over(week)}: 1 prompt from me, "
                f"{minutes_long(week.minutes_per_prompt)} of work from my agents.",
                _stretch(week),
            )
        else:
            tired = "We are both very tired." if mine else "They are not even tired."
            said = _sentences(f"My agents worked {worked} {week.this}.", mine, tired)
        return _paragraphs(said, tag)
    return _paragraphs(*_linkedin(week, voice, mine, helped, worked, typed), where, tag)


def _linkedin(
    week: Highlight, voice: Voice, mine: str, helped: str, worked: str, typed: str
) -> tuple[str, ...]:
    """LinkedIn's paragraphs: its first line is all most people see, so it is never the headline
    the picture already says."""
    if voice == "calm":
        opening = f"My coding agents worked {worked} {week.this}."
        if week.prompts:
            opening = (
                f"I typed {typed} {week.this}. My coding agents turned "
                f"{'it' if week.prompts == 1 else 'them'} into {worked} of work."
            )
        done = _got_done(week, less=mine)
        return opening, mine, f"Also {week.this}: {done}." if done else ""
    if voice == "playful":
        openings = _playful(week, worked)
        opening = openings[_turn_of(week) % len(openings)]
        # Their line may be ``71 of them overnight``: it follows the hours it is part of.
        total = "" if worked in opening else f"In all, they worked {worked}."
        return opening, _sentences(total, mine)
    measured = f"{worked} of agent work{f', {typed} from me' if week.prompts else ''}."
    if week.minutes_per_prompt is not None:
        measured += f" That is {minutes_long(week.minutes_per_prompt)} of work per prompt"
        long = week.hands_off >= timedelta(hours=2)
        measured += (
            f", and the longest stretch without one was {stretch_said(week.hands_off)}."
            if long
            else "."
        )
    best = " ".join(helped.split())
    if best:
        best = f"What helped most: {best if best[-1] in '.!?' else best + '.'}"
    return f"I measured a {week.period} of running coding agents.", measured, best


def _playful(week: Highlight, worked: str) -> list[str]:
    """Openings from this period's figures, one a week: dry, and of the person's own work alone."""
    found = [f"My agents put in {worked} {week.this}, and none of them asked about overtime."]
    if week.hands_off >= timedelta(hours=2):
        long = stretch_said(week.hands_off)
        found.append(
            f"My agents went {long} {week.this} without hearing from me. "
            "I like to think they noticed."
        )
    if week.night_hours >= 2:
        night = hours_said(week.night_hours)
        found.append(
            f"{night} of my agents' work {week.this} happened overnight. "
            "I can't say I was much help."
        )
    return found


def _got_done(week: Highlight, *, less: str = "") -> str:
    """``14 pull requests merged, 23 tasks done``, as measured: but for what ``less`` says."""
    done = []
    if week.prs_merged:
        done.append(count(week.prs_merged, "pull request") + " merged")
    if week.tasks_done:
        done.append(count(week.tasks_done, "task") + " done")
    return ", ".join(one for one in done if one not in less)


def _turn_of(week: Highlight) -> int:
    """A number that goes up by one each week, or each month: whose turn it is of a few lines."""
    if week.period == "month":
        return week.since.month
    return int(week.since.date().isocalendar()[1])


def _over(week: Highlight) -> str:
    """``last week``, ``this month``, ``November``: the period as ``averaged over`` takes it."""
    return week.this.removeprefix("in ")


def _stretch(week: Highlight) -> str:
    if week.hands_off < timedelta(hours=2):
        return ""
    return f"Longest stretch without one: {stretch_said(week.hands_off)}."


def _sentences(*said: str) -> str:
    return " ".join(one for one in said if one)


def x_weight(text: str) -> int:
    """How long X counts ``text``: a link as 23, an emoji or a CJK letter as 2."""
    total = 0
    for index, word in enumerate(text.replace("\n", " ").split(" ")):
        total += 1 if index else 0
        is_link = "." in word.strip(".") and "/" in word
        total += 23 if is_link else sum(2 if ord(letter) > 0x2FFF else 1 for letter in word)
    return total


def _paragraphs(*parts: str) -> str:
    return "\n\n".join(part for part in parts if part)
