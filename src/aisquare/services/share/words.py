"""The highlight's words: the card's headline and the post's text.

**The headline is two lines.** The first is measured: what your agents did (:func:`angles`, the
ones this period's figures bear out, the strongest first). The second is yours: ``I`` and what you
did meanwhile (:data:`MEANWHILE` to start from, or your own). It answers the question every card
ends on, :data:`QUESTION`, and is what makes each card its owner's. Left empty it is a true line of
its own (:func:`typed_line`); nothing is ever made up for you.

**The post** (:func:`post`) is a start, yours to change before anything is opened: up to three
voices a network (:func:`voices_for`), within its length. It adds to the picture and never repeats
its headline, so ten people's posts do not read as one; it ends on the tag and on nothing that
sells. It says nothing the figures do not, names no project unless you turned the names on, and
claims nothing of yours but the lines you wrote.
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
"""What every card asks back."""

LINK = "aisquare.studio/rlx"
"""Where a reader finds rlx, beside its mark on the card: the post itself sells nothing."""

TAG = "#ThenRelax"
"""The one tag every post ends on, rlx's own line (*Tell the manager the goal. Then relax.*), so
they can be found together; the person can delete it."""

MEANWHILE: tuple[str, ...] = (
    "made ramen",
    "went for a walk",
    "took a nap",
    "read a book",
    "hit the gym",
    "played with the dog",
    "watched the sunset",
    "had dinner with my family",
)
"""What you did meanwhile, to start from: each follows ``I``."""

LINE_LIMIT = 44
"""The most of your line the card has room for."""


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
    if hours < 1:
        return count(max(1, int(hours * 60)), "minute")
    return count(int(hours), "hour")


def stretch_said(stretch: timedelta) -> str:
    return hours_said(stretch.total_seconds() / 3600)


def minutes_said(minutes: float) -> str:
    """What one prompt bought: ``47 min``, ``2 h 5 min``."""
    whole = int(minutes)
    if whole < 60:
        return f"{max(whole, 1)} min"
    hours, rest = divmod(whole, 60)
    return f"{hours} h {rest} min" if rest else f"{hours} h"


def angles(week: Highlight) -> list[Angle]:
    """The headlines ``week`` bears out, the one the card opens on first."""
    found: list[Angle] = []

    def add(key: str, name: str, *lines: str) -> None:
        found.append(Angle(key, name, lines, " ".join(lines)))

    hours = hours_said(week.agent_hours)
    add("hours", "Hours worked", "My agents", f"worked {hours}.")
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
    if week.tasks_done >= 3:
        add("tasks", "Tasks done", "My agents finished", f"{count(week.tasks_done, 'task')}.")
    if week.prs_merged is not None and week.prs_merged >= 2:
        add("merged", "Merged", f"{week.prs_merged:,} pull requests", "merged.")
    return found


def typed_line(week: Highlight, angle: str = "hours") -> str:
    """The second line with none of yours: how often you typed; beside the hours you did not
    prompt in, that they went on."""
    if angle == "hands-off":
        return "They kept going."
    if week.prompts <= 0:
        return "I relaxed."
    return f"I typed {count(week.prompts, 'prompt')}."


def your_line(answer: str, week: Highlight, angle: str = "hours") -> str:
    """``answer`` as the second line: ``I made ramen.``; :func:`typed_line` for none. A line that
    starts with ``I`` already, or ends in a mark of its own, is left as it is."""
    said = " ".join(answer.split())
    if not said:
        return typed_line(week, angle)
    if said.split()[0] not in ("I", "I'm", "I\u2019m", "We"):
        said = f"I {said}"
    return said if said[-1] in ".!?…" else f"{said}."


def small_line(week: Highlight, angle: str = "hours") -> str:
    """The card's one small figure, never the headline's own again."""
    if angle != "prompt" and week.minutes_per_prompt is not None and week.minutes_per_prompt >= 5:
        return f"1 prompt = {minutes_said(week.minutes_per_prompt)} of work"
    if angle != "tasks" and week.tasks_done:
        return f"{count(week.tasks_done, 'task')} done"
    if angle != "hours":
        return f"{hours_said(week.agent_hours)} of agent work"
    return f"{count(week.sessions, 'session')}" if week.sessions else ""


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
    week: Highlight, *, answer: str = "", angle: Angle | None = None, hours: bool = True
) -> str:
    """The card in words, for people who hear it: what it says, then what its picture shows."""
    chosen = angle if angle is not None else angles(week)[0]
    parts = [f"A card from rlx for {week.label}.", chosen.said, your_line(answer, week, chosen.key)]
    if hours:
        worked = sum(1 for day in week.hours for hour in day if hour.agents > 0.02)
        typed = sum(1 for day in week.hours for hour in day if hour.typed)
        parts.append(
            "The picture is a low sun over water. The lights on the water are the week, hour by "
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
    whole = max(1, int(minutes))
    if whole < 60:
        return count(whole, "minute")
    hours, rest = divmod(whole, 60)
    return count(hours, "hour") + (f" {count(rest, 'minute')}" if rest else "")


def post(
    week: Highlight,
    network: Network = "linkedin",
    voice: Voice = "playful",
    *,
    answer: str = "",
    helped: str = "",
    names: bool = False,
    hours: bool = True,
) -> str:
    """The post's text to start from. ``answer``: what you did meanwhile, left out when you did not
    say. ``helped``: what helped most, for LinkedIn's *Numbers*. ``names``: say which projects (you
    turned it on). ``hours``: the picture shows your hours, so the words may say what its lights
    are."""
    mine = your_line(answer, week) if answer.strip() else ""
    worked = hours_said(week.agent_hours)
    typed = count(week.prompts, "prompt")
    if voice not in voices_for(network):
        voice = "playful"
    if network in ("instagram", "tiktok"):
        if voice == "playful":
            said = "The agents are at work. I am also at work. This is work."
        elif hours:
            said = _sentences(
                "Every light is an hour my agents worked. The white ones are me.", mine
            )
        else:
            said = _sentences(f"My agents worked {worked} {week.this}.", mine)
        return _paragraphs(said, TAG)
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
        return _paragraphs(said, TAG)
    where = f"On {', '.join(week.projects[:3])}." if names and week.projects else ""
    return _paragraphs(*_linkedin(week, voice, mine, helped, worked, typed), where, TAG)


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
        rest = "I'm still working out what to do with the rest of the time."
        return opening, _sentences(mine, rest), "How do you spend yours?"
    if voice == "playful":
        put_in = f"My agents put in {worked} {week.this}."
        if _turn_of(week) % 2:
            return (
                "One of us is getting promoted and it's not clear who.",
                _sentences(put_in, mine),
            )
        return "Fairly sure I'm the junior on this team now.", _sentences(put_in, mine)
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


def _turn_of(week: Highlight) -> int:
    """A number that goes up by one each week, or each month: which of two lines is its turn."""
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
