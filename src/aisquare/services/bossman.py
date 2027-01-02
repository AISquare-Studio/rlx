"""Bossman: one agent of a project who talks to all its managers for the person.

A project with two or more managers has one, once its person opens its tab. It takes what they
say, passes it to the right manager, asks them, and brings their answers back in one message.
It is no manager: it has no board, no agents and no tasks, and it is no gate, as the person
and the managers go on talking to each other as they do without it.

**Whose word it is.** All it writes to a manager is a ``fleet tell``, and rlx says in it who
speaks (:func:`passed_on`): its person, in their whole message, which rlx has looked up in its
conversation, of a long one what stands around them; or Bossman itself. It posts nothing else on
the board (``managers.refuse_note``), and does to a manager only what its person asks for in that
turn (``managers.refuse_agent``).

**What wakes it.** Its person's message, and a post addressed to it
(:func:`unread_by_bossman`). What else happens on the managers' boards it reads when its person
asks.

**While it runs.** It starts as its tab is opened (:func:`start_bossman`), and rlx stops it, its
conversation kept, once one manager is left (:func:`settle_bossman`).
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Collection, Iterable, Sequence
from datetime import datetime, timedelta
from typing import Final, NamedTuple

from aisquare.core import event_time, prompt_origin
from aisquare.core import program as prog
from aisquare.core.store import ContextStore, Relevance, store_session
from aisquare.core.tmux import TmuxError
from aisquare.models import BOSSMAN, FleetAgent, ProjectInfo, TeamEvent
from aisquare.services import autostop, managers
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service

__all__ = [
    "BOSSMAN",
    "handed_with",
    "is_resting",
    "on_top",
    "passed_on",
    "running_bossman",
    "settle_bossman",
    "start_bossman",
    "stopped_bossman",
    "unread_by_bossman",
    "wake_bossmen",
    "with_its_persons_word",
]

RESTS: Final = "bossman-rests:"
"""``team_meta`` key prefix, then a fleet row's id: rlx stopped that Bossman, as one manager was
left, and no person did (:func:`settle_bossman`)."""

HANDED: Final = "bossman-handed:"
"""``team_meta`` key prefix, then Bossman's session and a manager's name: which message of its
person's a note handed that manager last (:func:`handed_with`)."""

A_TURN: Final = timedelta(minutes=30)
"""How long a turn that has said nothing since is waited for before it is stopped."""


# --- starting and stopping ---------------------------------------------------------------------


def running_bossman(project: ProjectInfo) -> FleetAgent | None:
    """``project``'s Bossman, while it runs."""
    with store_session() as store:
        return _bossmans_row(store, project.id)


def _bossmans_row(store: ContextStore, project_id: str) -> FleetAgent | None:
    row = store.fleet_agent_by_label(project_id, BOSSMAN, live_only=True)
    return row if row is not None and row.is_bossman else None


def start_bossman(
    project: ProjectInfo,
    *,
    opened: bool = False,
    size: tuple[int, int] | None = None,
    press: fleet_service.PersonsPress | None = None,
) -> fleet_service.SpawnReceipt | fleet_service.RestartReceipt | None:
    """Start ``project``'s Bossman, with the conversation it had before if there is one. ``None``:
    it runs already.

    ``opened``: nobody pressed Start, its tab was opened. One that its person stopped is then
    left as it is, and the answer is ``None`` too; one that rlx stopped goes on. ``press``: the
    person's, who may have to be asked about the project's own code first
    (``fleet.ProjectAsked``)."""
    with store_session() as store:
        row = store.fleet_agent_by_label(project.id, BOSSMAN, live_only=False)
        rests = row is not None and store.get_meta(RESTS + row.id) is not None
    if row is None or not row.is_bossman:
        return fleet_service.spawn(project, BOSSMAN, size=size, press=press)
    if row.ended_at is None and fleet_service.status_of(row).state != "lost":
        return None
    if opened and fleet_service.stopped_for_good(row) and not rests:
        return None
    return fleet_service.restart(project, BOSSMAN, size=size, agent_id=row.id, press=press)


def settle_bossman(store: ContextStore, project_id: str, now: datetime) -> FleetAgent | None:
    """``project_id``'s Bossman where it runs and one manager is left to talk to, for
    :func:`stop_bossman`: that one's tab is the first again, and the person talks to it. Not in the
    middle of a turn, which it may be ending with what became of the last of the others."""
    row = _bossmans_row(store, project_id) if len(store.manager_boards(project_id)) < 2 else None
    session = store.get_session(row.session_id) if row is not None and row.session_id else None
    at_it = session is not None and session.state == "working"
    if session is not None and at_it and now - session.last_seen_at < A_TURN:
        return None
    return row


def stop_bossman(row: FleetAgent) -> None:
    """Stop the Bossman ``row``, for want of a second manager, once its window is free
    (:func:`_held_by`; until then the net asks again): its conversation is kept, and goes on as its
    tab is opened once there are several again. Marked first: cut off here, it is still one that
    rlx stopped. One that is not stopped after all is left unmarked: its person may stop it."""
    if _held_by(row) is not None:
        return
    with store_session() as store:
        project = store.get_project(row.project_id)
        if project is None:
            return
        store.set_meta(RESTS + row.id, "1")
    stopped = False
    try:
        receipt = fleet_service.stop(
            project,
            row.label,
            agent_id=row.id,
            nudge=False,
            live_only=True,
            actor="rlx",
            reason="one manager is left, whom its person talks to directly",
        )
        stopped = receipt.agent.ended_at is not None
    finally:
        if not stopped:
            with store_session() as store:
                store.delete_meta(RESTS + row.id)


def stopped_bossman(project: ProjectInfo) -> FleetAgent | None:
    """``project``'s last Bossman where it does not run because it was stopped, by its person or by
    rlx, and not of itself."""
    with store_session() as store:
        row = store.fleet_agent_by_label(project.id, BOSSMAN, live_only=False)
    stopped = row is not None and row.is_bossman and fleet_service.stopped_for_good(row)
    return row if stopped else None


def is_resting(row: FleetAgent) -> bool:
    """Whether rlx stopped the Bossman ``row``, for want of a second manager
    (:func:`stop_bossman`)."""
    with store_session() as store:
        return store.get_meta(RESTS + row.id) is not None


def _held_by(row: FleetAgent) -> str | None:
    """Why ``row`` is not stopped now, as its window shows it, or ``None``: nobody pressed Stop,
    so what its person is asked there, or has half typed, is not taken from them. What auto-stop
    asks (``autostop.pane_refusal``), of each agent as its screen can say."""
    status = fleet_service.status_of(row)
    agent = status.agent  # its place: its launch record's
    if status.state in ("exited", "lost"):
        return None  # nobody writes there any more
    if status.state not in ("waiting", "limited"):
        return f"it is {status.state}"
    try:
        lines: list[str] = fleet_service.server_of(agent).capture(agent.pane_id).lines
    except (TmuxError, OSError) as exc:
        return f"tmux would not show its pane ({exc})"
    return autostop.pane_refusal(agent, lines) or autostop.running_refusal(agent, lines)


def on_top(store: ContextStore, project_id: str) -> list[FleetAgent]:
    """Whom to talk to about the whole project, for who asks for all of them (the captain, later):
    Bossman where there are several managers and it runs, else the manager or managers that run,
    else the agents that do."""
    rows = store.fleet_agents(project_id, live_only=True)
    several = len(store.manager_boards(project_id)) > 1
    return (
        [row for row in rows if row.is_bossman and several]
        or [row for row in rows if row.is_manager]
        or [row for row in rows if not row.is_bossman]
    )


# --- what wakes it ------------------------------------------------------------------------------


def unread_by_bossman(store: ContextStore, project_id: str) -> tuple[FleetAgent, TeamEvent] | None:
    """``project_id``'s Bossman and the oldest post addressed to it that it has not read, or line of
    ``rlx watch``'s about a manager that cannot read it itself; ``None`` where there is none, or it
    does not run."""
    row = _bossmans_row(store, project_id)
    session = store.get_session(row.session_id) if row is not None and row.session_id else None
    if row is None or session is None or session.ended_at is not None:
        return None
    named = (BOSSMAN, *sorted(team_service.session_ids(session.id)))
    posts = store.events_since(
        session.project_id,
        session.cursor,
        exclude_session=session.id,
        include_kinds={*team_service.NOTE_KINDS, "watch"},
        relevant=Relevance(names=named, decisions=False),
        limit=1,
    )
    return (row, posts[0]) if posts else None


def wake_bossmen(project_ids: Iterable[str]) -> int:
    """Wake each project's Bossman that waits at its prompt with a post for it unread
    (:func:`unread_by_bossman`); how many were. One in a turn reads it as that ends. Never
    raises."""
    woken = 0
    try:
        with store_session() as store:
            asked = (unread_by_bossman(store, each) for each in project_ids)
            found = [one for one in asked if one is not None]
        for row, post in found:
            woken += fleet_service.wake_for_answer(row, post.created_at)
    except Exception:
        return woken
    return woken


# --- whose word it is ---------------------------------------------------------------------------

SHORT: Final = 4000
"""How many characters a message of its person's has at the most that is always passed on whole."""
_IN_A_LINE: Final = 180
"""What they may cost at the most to stand in the one line that a manager is handed of a note
(``team.short_line``, ``team.output_cost``), with the beginning of what rlx says after them."""

_PASTE: Final = re.compile(r"<pasted_content\b[^>]*>(.*?)</pasted_content[^>]*>", re.DOTALL)
_MARKS: Final = str.maketrans("\u2018\u2019\u201c\u201d", "''\"\"")
_BLANK: Final = re.compile(r"\n(?:[^\S\n]*\n)+")
_ENDED: Final = re.compile(r"[.!?…][\"'\u201d\u2019)\]*_`]*$")
_AN_ITEM: Final = re.compile(
    r"[^\S\n]|(?:[-*+\u2022\u2023\u25e6\u00b7\u2013\u2014]|\(?\w{1,3}[.)]|\[[ xX]?\])\s"
)
"""How a paragraph begins that is an item of a list, or goes on under one."""
_A_LINE: Final = 160
"""How many characters a paragraph has at the most that goes with those around it: one that says "Do
none of this until I say so.", and each thing that follows it, may be a paragraph of its own."""
_LEFT_OUT: Final = "…"


def passed_on(
    project: ProjectInfo,
    manager: str,
    text: str | None,
    *,
    quote: str | None = None,
    session_ref: str | None = None,
) -> str:
    """What a ``fleet tell`` of ``text`` to ``manager`` says there. Bossman's says first whose word
    it is: its person's, ``quote``, which rlx looks up in its conversation, or its own; and how it
    is answered. Anyone else's is ``text`` as it stands. No agent's own words may read as what rlx
    says there of whose they are. ``fleet.FleetError`` where it is refused."""
    with store_session() as store:
        row = managers.bossman_acting(store, session_ref)
        if row is None:
            _refuse_as_another(store, text, quote, session_ref)
            return text or ""
        if managers.reads_as_signed(text or ""):
            raise fleet_service.FleetError(
                "rlx itself says whose word it is: write yours alone, and pass on your person's "
                "with --quote"
            )
        seat = store.fleet_agent_by_label(project.id, manager)
        said = _persons_word(store, row, quote) if quote is not None else None
    lines = [said] if said is not None else []
    more = (text or "").strip()
    if more:
        lines.append(
            f"{BOSSMAN} adds: {more}" if said is not None else f"{managers.ITS_OWN}: {more}"
        )
    if not lines:
        raise fleet_service.FleetError("say what to tell the manager")
    whose = f" --as {team_service.short_id(seat.session_id)}" if seat and seat.session_id else ""
    lines.append(f'Answer: `{prog.word()} note "…" --to {BOSSMAN}{whose}`')
    return "\n".join(lines)


def _refuse_as_another(
    store: ContextStore, text: str | None, quote: str | None, session_ref: str | None
) -> None:
    if quote is not None:
        raise fleet_service.FleetError(
            f"--quote is {BOSSMAN}'s, which passes on what its person said: say it in the message"
        )
    if not text:
        raise fleet_service.FleetError("say what to tell the agent")
    try:
        managers.refuse_as_signed(store, text, session_ref)
    except managers.NotYours as exc:
        raise fleet_service.FleetError(str(exc)) from exc


def with_its_persons_word(
    store: ContextStore, text: str, session_id: str | None, *, since: str | None = None
) -> str | None:
    """``text``, which rlx writes to a manager for a command that a person decides and Bossman,
    ``session_id``, ran for its person. That person's own words come first, where rlx has them: the
    message its turn answers, whole, if it is short (:data:`SHORT`). A manager is handed the note's
    first line, and a "not before" in them is there; or that they said more, or something that rlx
    cannot pass on; and whether that turn has read others of theirs before this one, but for what
    the manager was handed by then, up to ``since`` (:func:`handed_with`). ``None`` where another
    ran it."""
    row = managers.bossman_acting(store, session_id)
    if row is None:
        return None
    read = managers.persons_messages(store, row.session_id or "")
    asked, before = next(read, None), next(read, None)
    more = before is not None and (since is None or before > datetime.fromisoformat(since))
    earlier = f" They wrote more before this: ask {BOSSMAN}." if more else ""
    wrote = next(managers.what_a_person_wrote(store, row.session_id or ""), None)
    if asked is not None and wrote is not None and wrote.at >= asked and wrote.words is not None:
        every = _paragraphs(prompt_origin.HARNESS_BLOCK.sub(" ", wrote.words))
        typed = [at for at, one in enumerate(every) if not one.pasted]
        if typed and sum(len(every[at].text) for at in typed) <= SHORT:
            lines = _lines_of(every, typed)
            words = " / ".join(line.strip() for line in lines if line.strip())
            left_out = f"They pasted more, which is not here: ask {BOSSMAN}."
            beside = f" {left_out}" if len(typed) < len(every) else ""
            if team_service.output_cost(words + beside + earlier) <= _IN_A_LINE:
                return f'{managers.PERSONS_THROUGH}: "{words}"{beside}{earlier} {text}'
            return (
                f"{managers.MORE_THROUGH}: read it before you begin.{earlier} "
                f"{text}\n{_quoted(managers.PERSONS_THROUGH, lines)}"
                + (f"\n{left_out}" if beside else "")
            )
    return (
        f"{managers.DECIDED_THROUGH}. What else they said cannot be passed on here: ask "
        f"{BOSSMAN}. {text}"
    )


def handed_with(store: ContextStore, name: str, session_id: str | None) -> tuple[str, str] | None:
    """What ``team_meta`` holds, by its key, once the manager ``name`` was handed the message that
    the turn of Bossman, ``session_id``, answers: which one it is, by when it was sent, as two may
    read alike. ``None`` where another runs the command."""
    row = managers.bossman_acting(store, session_id)
    asked = managers.persons_message(store, row.session_id or "") if row is not None else None
    if row is None or asked is None:
        return None
    return f"{HANDED}{row.session_id}:{name}", asked.isoformat()


def _persons_word(store: ContextStore, row: FleetAgent, quote: str) -> str:
    """What passes on the message of its person's to Bossman, ``row``, that has ``quote`` in it
    (:func:`_with_what_belongs`), and when they wrote it, where that was before the message this
    turn answers. The newest of them, where several have it."""
    wanted = _quote_folded(quote).strip("\"' ")
    if re.search(r"\w", wanted) is None:
        raise fleet_service.FleetError("--quote takes your person's own words")
    session_id = row.session_id or ""
    asked = managers.persons_message(store, session_id)
    unread = False
    for wrote in managers.what_a_person_wrote(store, session_id):
        if wrote.words is None:
            unread = True
            continue
        words = prompt_origin.HARNESS_BLOCK.sub(" ", wrote.words)
        found = _with_what_belongs(words, wanted)
        if found is not None:
            pasted, lines = found
            now = asked is not None and wrote.at >= asked
            when = "" if now else f" ({event_time.stamp(wrote.at)})"
            head = managers.PASTED_THROUGH if pasted else managers.PERSONS_THROUGH
            return _quoted(f"{head}{when}", lines)
    why = (
        "those words are in none of the last messages that are surely your person's: quote them as "
        "they wrote them, or leave --quote out and say it as your own"
    )
    if unread:
        why += (
            ". One of the messages cannot be read here, as one with a picture in it: "
            f"{managers.WRITE_IT_AGAIN}"
        )
        raise fleet_service.FleetError(why)
    raise fleet_service.FleetError(managers.a_persons(store, why, session_id))


def _quoted(head: str, lines: Sequence[str]) -> str:
    if len(lines) == 1:
        return f'{head}: "{lines[0].strip()}"'
    return "\n".join([f"{head}:", *(f"> {line}".rstrip() for line in lines)])


def _quote_folded(text: str) -> str:
    """``text`` as a quote of it is compared: its spaces, its case and its quote marks aside."""
    return " ".join(prompt_origin.as_kept(text).split()).translate(_MARKS).casefold()


class _Paragraph(NamedTuple):
    """One paragraph of a message."""

    text: str
    part: int
    """Which part of the message it is in: what was typed, each paste, and what was typed after."""

    @property
    def pasted(self) -> bool:
        return self.part % 2 == 1


def _paragraphs(words: str) -> list[_Paragraph]:
    found = []
    for part, text in enumerate(_PASTE.split(words)):
        lines = "\n".join(line.rstrip() for line in text.splitlines())
        found += [_Paragraph(one, part) for one in _BLANK.split(lines.strip("\n")) if one.strip()]
    return found


def _goes_on(above: _Paragraph, below: _Paragraph) -> bool:
    """Whether ``below`` may say what it says only with ``above``, or the other way round: it is a
    list, or goes on under one, or in the middle of a sentence; no sentence ends above it ("Only
    when it is green:"); or one of the two is a line or two (:data:`_A_LINE`)."""
    begins = below.text[0]
    return (
        min(len(above.text), len(below.text)) <= _A_LINE
        or _ENDED.search(above.text) is None
        or _AN_ITEM.match(below.text) is not None
        or begins.islower()
    )


def _holding(every: Sequence[_Paragraph], having: Collection[int], wanted: str) -> set[int]:
    """Which of ``every`` paragraph ``wanted``, folded, is in: of those in ``having``, one after
    the other."""
    folds = [_quote_folded(one.text) if at in having else "\0" for at, one in enumerate(every)]
    found = re.search(rf"(?<!\w){re.escape(wanted)}(?!\w)", " ".join(folds))
    held, begins = set(), 0
    for at, fold in enumerate(folds):
        if found is not None and begins < found.end() and begins + len(fold) > found.start():
            held.add(at)
        begins += len(fold) + 1
    return held


def _with_those_beside(having: Sequence[int], hit: Collection[int]) -> set[int]:
    """``hit``, with the one before it and the one after, of those in ``having``."""
    beside = [pair for pair in itertools.pairwise(having) if pair[0] in hit or pair[1] in hit]
    return {*hit, *itertools.chain.from_iterable(beside)}


def _spread(every: Sequence[_Paragraph], having: Sequence[int], hit: Collection[int]) -> set[int]:
    """``hit``, with all that goes on from one of them, or that one of them goes on from."""
    kept = set(hit)
    links = [(a, b) for a, b in itertools.pairwise(having) if _goes_on(every[a], every[b])]
    for above, below in links:
        kept |= {below} if above in kept else set()
    for above, below in reversed(links):
        kept |= {above} if below in kept else set()
    return kept


def _with_what_belongs(words: str, wanted: str) -> tuple[bool, list[str]] | None:
    """The lines of the message ``words`` that pass on ``wanted``, folded, and whether they are out
    of a paste; ``None`` where it is not there. So that a "not" or an "only when" goes with what
    it is about, a short message (:data:`SHORT`) is passed on whole, and of another never less than
    the paragraph with the one before it and the one after, what those go on from and what goes on
    from them. What was typed is looked in first, and passed on without the pastes in it; a paste
    goes with what was typed just before it and after. … stands for what is left out."""
    every = _paragraphs(words)
    typed = [at for at, one in enumerate(every) if not one.pasted]
    having, hit = typed, _holding(every, typed, wanted)
    pasted = not hit
    if pasted:
        having = list(range(len(every)))
        hit = _holding(every, having, wanted)
        if not hit:
            return None
    if sum(len(every[at].text) for at in having) <= SHORT:
        return pasted, _lines_of(every, set(having))
    kept = _with_those_beside(having, hit)
    if pasted:  # "Do none of this:", and a paste of ten paragraphs
        before = [at for at in typed if at < min(hit)]
        after = [at for at in typed if at > max(hit)]
        kept |= {*before[-1:], *after[:1]}
    return pasted, _lines_of(every, _spread(every, having, kept))


def _lines_of(every: Sequence[_Paragraph], kept: Collection[int]) -> list[str]:
    """The lines of the paragraphs ``kept``, with … where one was left out."""
    lines: list[str] = []
    for at, one in enumerate(every):
        if at in kept:
            lines += [""] * (at - 1 in kept) + one.text.split("\n")
        elif not lines or lines[-1] != _LEFT_OUT:
            lines.append(_LEFT_OUT)
    return lines
