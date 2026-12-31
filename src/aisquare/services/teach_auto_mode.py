"""Claude Code's question "Teach auto mode about your environment?", closed by rlx (TA1).

Claude Code asks it by itself at the end of a turn, and no hook tells of it: an agent stood at it
for as long as nobody opened its window. Its own switch keeps it from coming up in what rlx starts
(``ClaudeCodeAdapter.tool_policy``). This closes it where it stands all the same: an agent started
before that, one launched with settings of its own, a Claude Code that asks regardless. The answer
is the question's least one, Esc: nothing is read, scanned or saved.

**One question.** No other is answered here, and none may be added by loosening a check: Esc
answers a permission with no, stops a turn, and clears what a person was typing.

:func:`close_waiting` looks every :data:`EVERY` seconds, from the pass that sends held-back nudges:
the rlx service's, or asq's where no service runs. A look costs one ``list-panes`` per server, and
one capture per change of a pane, none while it prints or where asq's listing has read it. The key
goes only when all of this holds (:func:`_holds_the_key`, :func:`_press_once`):

- the agent is Claude Code, in its own pane's foreground;
- its screen shows this question whole, where Claude Code draws it (``claude_screen.
  teach_auto_mode_stands``), with nothing in the input box under it;
- nobody typed there within :data:`TYPED_WITHIN`, in asq or in a terminal attached to it, and
  nobody left it scrolled back, where tmux would take the key and Claude Code get none;
- tmux itself finds, in the one command that presses, that the pane has printed nothing since
  that screen was read, still shows the question and is not scrolled back
  (``PlacedPane.press_if_still``).

Once per question: the mark (``team_meta``, :data:`MARK` and the agent's row id) is taken before
the key and stands until the question is seen gone. One that does not go away is left for the
person, whose need shows as it always did. Until then, and for :data:`QUIET_FOR` at most, the
agent raises none (:func:`as_shown`). Closed, the board gets one line, and an agent with a note it
could not be handed is woken for it.

``[fleet] close_teach_auto_mode`` off: none of this, and the question waits for the person.
:func:`close_question` is ``rlx fleet dismiss``, the same checks for one agent.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final, NamedTuple

from aisquare.core import claude_screen
from aisquare.core.agent_adapters import recorded_adapter
from aisquare.core.config import load_config
from aisquare.core.store import ContextStore, Relevance, store_session
from aisquare.models import FleetAgent, ProjectInfo

if TYPE_CHECKING:
    from aisquare.services.fleet import Placed

_log = logging.getLogger(__name__)

EVERY: Final = 20.0
"""Seconds between two looks at the agents' panes. With the 5 s a pane must be still, a question is
closed within half a minute."""
SOON: Final = 3.0
"""Seconds from a key to the look that says whether the question went."""
TYPED_WITHIN: Final = 60.0
"""Seconds since a person last typed in the pane, within which rlx presses nothing there."""
QUIET_FOR: Final = timedelta(seconds=90)
"""How long a question that rlx may still close raises no need: some four looks."""
SAME: Final = timedelta(seconds=60)
"""A question back within this of the key that closed one is that one, not closed again."""
MARK: Final = "teach-auto-mode:"
"""``team_meta``: ``<state> <when>`` by the agent's row id."""

PRESSED: Final = "pressed"
STANDS: Final = "stands"
"""The key was pressed and the question is still there: the person's."""
CLOSED: Final = "closed"

CLOSING_DETAIL: Final = "rlx is closing a question of Claude Code's"
"""The detail of an agent at the question while rlx may still close it (:func:`as_shown`)."""
SAID: Final = (
    'rlx closed Claude Code\'s question "Teach auto mode about your environment?" in '
    "{label}'s window: nothing was read or saved, and there is nothing to do"
)
"""The board's one line, for the person alone."""


class Mark(NamedTuple):
    state: str
    at: datetime

    def as_stored(self) -> str:
        return f"{self.state} {self.at.isoformat()}"


def _read_mark(raw: str | None) -> Mark | None:
    state, _, at = (raw or "").partition(" ")
    try:
        return Mark(state, datetime.fromisoformat(at))
    except ValueError:
        return None


class Refused(RuntimeError):
    """``rlx fleet dismiss`` pressed nothing, or its key closed nothing. ``code`` is one word for a
    program, ``showing`` what is on the screen instead."""

    def __init__(self, code: str, said: str, showing: str | None = None) -> None:
        super().__init__(said)
        self.code = code
        self.showing = showing


# --- the looks -----------------------------------------------------------------------------------

_next_look = 0.0
"""When this process looks again (``time.monotonic``)."""
_not_it: dict[str, datetime] = {}
"""The last output of each agent's pane, by row id, whose screen then showed no such question."""
_since: dict[str, datetime] = {}
"""When this process first saw each agent, by row id, stand at the question: a repaint of it, as
the window is resized or an arrow key is pressed, is not a new one."""


def closing_is_on() -> bool:
    """``[fleet] close_teach_auto_mode``; off where the config cannot be read, as then nobody can
    say that the person wants a key pressed."""
    try:
        return load_config().fleet.close_teach_auto_mode
    except Exception:
        return False


def close_waiting() -> int:
    """Look at every Claude Code agent's pane, when it is time to, and press the one key at a
    question that stands there. How many were seen closed. Never raises."""
    global _next_look
    if time.monotonic() < _next_look:
        return 0
    _next_look = time.monotonic() + EVERY
    try:
        if not closing_is_on():
            return 0
        return _look_at_all()
    except Exception:
        _log.warning("the look for Claude Code's auto-mode question failed", exc_info=True)
        return 0


def _look_at_all() -> int:
    global _next_look
    from aisquare.services import fleet

    with store_session() as store:
        rows = store.live_fleet_agents()
        marks = store.list_meta(MARK)
        live = {row.id for row in rows}
        for key in marks:
            if key.removeprefix(MARK) not in live:
                store.delete_meta(key)
    for gone in _not_it.keys() - live:
        del _not_it[gone]
    asked = [
        placement
        for row in rows
        if isinstance(placement := fleet.resolve_place(row), fleet.Placed)
        and placement.rewritten is None
        and _is_claude_code(placement.agent)
    ]
    printed = fleet.last_printed(asked)
    closed = 0
    for placement in asked:
        last = printed.get(placement.row.id)
        if last is None:
            continue  # tmux did not say: how still the pane is, nobody knows
        try:
            seen = _look_at_one(placement, last, marks.get(MARK + placement.row.id))
        except Exception:  # one pane that will not be read keeps none of the others waiting
            _log.debug("%s's pane was not looked at", placement.row.label, exc_info=True)
            continue
        if seen == PRESSED:
            _next_look = min(_next_look, time.monotonic() + SOON)
        closed += seen == CLOSED
    return closed


def _is_claude_code(agent: FleetAgent) -> bool:
    """Whether ``agent`` is one whose screen this question is drawn on: Claude Code, known as such.
    Every other agent's pane is not even read."""
    from aisquare.services import fleet

    adapter = recorded_adapter(agent.agent) if agent.agent is not None else None
    return adapter is not None and fleet.claude_box_of(adapter)


def _look_at_one(placement: Placed, last: datetime, raw: str | None) -> str | None:
    """One look at ``placement``'s pane, which last printed at ``last``, with its mark as stored:
    :data:`PRESSED` when the key went, :data:`CLOSED` when a pressed one is seen gone."""
    from aisquare.services import fleet

    row, mark = placement.row, _read_mark(raw)
    now = datetime.now(tz=UTC)
    if raw is None and (
        now - last <= fleet.ACTIVITY_WINDOW
        or _not_it.get(row.id) == last
        or fleet.read_without_the_question(placement, last)
    ):
        return None
    lines = placement.pane.captured()
    if not claude_screen.teach_auto_mode_stands(lines):
        _not_it[row.id] = last
        return _seen_gone(placement, lines, raw, mark)
    if raw is not None and not _is_a_new_one(row, raw, mark, now):
        return None
    if now - last <= fleet.ACTIVITY_WINDOW or _holds_the_key(placement, last) is not None:
        return None
    return PRESSED if _press_once(placement, last, None) else None


def _is_a_new_one(row: FleetAgent, raw: str, mark: Mark | None, now: datetime) -> bool:
    """Whether the question on the screen is another than the one ``mark`` is of, which is then
    forgotten. One whose key was pressed and that is still there is marked as standing."""
    key = MARK + row.id
    if mark is not None and mark.state == STANDS:
        return False
    if mark is not None and now - mark.at < timedelta(seconds=SOON):
        return False
    with store_session() as store:
        if mark is not None and mark.state == CLOSED and now - mark.at >= SAME:
            return store.delete_meta(key, expected=raw)
        store.compare_meta(key, raw, Mark(STANDS, now).as_stored())
    return False


def _seen_gone(
    placement: Placed, lines: Sequence[str], raw: str | None, mark: Mark | None
) -> str | None:
    """The question is not on the screen (any more): :data:`CLOSED` for the one looker that sees
    rlx's key to have closed it, which says so and wakes the agent for what it missed."""
    if raw is None or (mark is not None and mark.state == CLOSED):
        return None
    if claude_screen.input_text(lines) is None:
        return None  # no input box in sight: another dialog, or a pane too small to tell
    row = placement.row
    if mark is None or mark.state != PRESSED:
        with store_session() as store:
            store.delete_meta(MARK + row.id, expected=raw)
        return None
    with store_session() as store:
        closed = Mark(CLOSED, datetime.now(tz=UTC)).as_stored()
        if not store.compare_meta(MARK + row.id, raw, closed):
            return None
    _say_and_wake(placement.agent)
    return CLOSED


def _holds_the_key(placement: Placed, last: datetime) -> str | None:
    """What keeps rlx from pressing a key in ``placement``'s pane, whose screen was read since it
    last printed at ``last``: ``person_typing``, ``scrolled_back``, ``screen_moved`` or
    ``not_showing``."""
    from aisquare.services import delivery, fleet

    pane = placement.pane
    facts = pane.facts()
    if facts is None or not fleet.runs_its_agent(placement.agent, facts):
        return "not_showing"
    if delivery.human_typing(pane.server(), pane.pane_id, quiet=TYPED_WITHIN):
        return "person_typing"
    if pane.typed_in_a_terminal(within=TYPED_WITHIN):
        return "person_typing"
    if facts.in_mode:
        return "scrolled_back"  # tmux's copy mode takes every key: a person is at the pane
    return "screen_moved" if facts.last_output != last else None


def _press_once(placement: Placed, last: datetime, raw: str | None) -> bool:
    """Take the question for this process, over its mark ``raw``, and press the key: whether it
    went. A mark whose key tmux held back is given back; one that tmux did not answer about stays,
    as the key may have gone."""
    key = MARK + placement.row.id
    mine = Mark(PRESSED, datetime.now(tz=UTC)).as_stored()
    with store_session() as store:
        taken = (
            store.set_meta_once(key, mine) if raw is None else store.compare_meta(key, raw, mine)
        )
    if not taken:
        return False
    adapter = recorded_adapter(placement.agent.agent)
    assert adapter is not None  # `_is_claude_code`
    if placement.pane.press_if_still(
        adapter.dismiss_key, since=last, showing=claude_screen.TEACH_AUTO_MODE_WORDS
    ):
        return True
    with store_session() as store:
        if raw is None:
            store.delete_meta(key, expected=mine)
        else:
            store.compare_meta(key, mine, raw)
    return False


def _say_and_wake(agent: FleetAgent) -> None:
    """The board's one line, and ``agent`` woken at its prompt for a note addressed to it that it
    has not read: a tell that came while the question stood was filed as one, and nothing else
    would hand it over before the next prompt. By the rules of every wake for a note to one agent
    (``team.wake_for_notes``: the person's switch, the hourly limit, a paused fleet), which a
    manager and Bossman have none of. A manager's held-back nudge goes out by itself."""
    from aisquare.services import fleet
    from aisquare.services import team as team_service

    _since.pop(agent.id, None)
    if agent.session_id is None:
        return
    with store_session() as store:
        session = store.get_session(agent.session_id)
        waits = _note_not_read(store, agent)
    if session is None:
        return
    team_service.hook_notice(
        session.project_id, SAID.format(label=agent.label), session_id=session.id
    )
    if not (agent.is_manager or agent.is_bossman):
        team_service.wake_for_notes(agent)
    elif waits is not None:
        fleet.wake_for_answer(agent, waits)


def _note_not_read(store: ContextStore, agent: FleetAgent) -> datetime | None:
    """When the oldest note addressed to ``agent`` by its name was written that it has not read."""
    from aisquare.services import team as team_service

    session = store.get_session(agent.session_id) if agent.session_id else None
    if session is None or session.ended_at is not None:
        return None
    posts = store.events_since(
        session.project_id,
        session.cursor,
        exclude_session=session.id,
        include_kinds=team_service.NOTE_KINDS,
        relevant=Relevance(
            names=(agent.label, *sorted(team_service.session_ids(session.id))), decisions=False
        ),
        limit=1,
    )
    return posts[0].created_at if posts else None


# --- what a listing shows meanwhile --------------------------------------------------------------


def still_closing(agent: FleetAgent, printed: datetime | None, now: datetime) -> bool:
    """Whether ``agent``, at the question in a pane that last printed at ``printed``, needs nobody
    yet: rlx may still close it. Not once its key went and the question stayed, nor
    :data:`QUIET_FOR` after it came up, whatever kept rlx from it (a person who types there, a
    draft in the box, no rlx service and no asq to look)."""
    if printed is None or not _is_claude_code(agent) or not closing_is_on():
        return False
    since = _since.setdefault(agent.id, printed)
    if since > printed:
        since = _since[agent.id] = printed
    if now - since >= QUIET_FOR:
        return False
    try:
        with store_session() as store:
            mark = _read_mark(store.get_meta(MARK + agent.id))
    except Exception:
        return False
    return mark is None or mark.state != STANDS


def left_it(agent: FleetAgent) -> None:
    """``agent`` was seen away from the question: the next one is a new one."""
    _since.pop(agent.id, None)


# --- `rlx fleet dismiss` -------------------------------------------------------------------------


def close_question(project: ProjectInfo, label: str, *, by_an_agent: bool = False) -> FleetAgent:
    """Close the question in ``label``'s window now, with every check of the looks, and wait
    :data:`SOON` for it to go. :class:`Refused` with nothing pressed where something else, or
    nothing, stands there; ``still_showing`` when the key closed nothing. ``by_an_agent``: a
    manager or Bossman asked, who leave it alone while the person has this switched off."""
    from aisquare.services import fleet

    if by_an_agent and not closing_is_on():
        raise Refused(
            "off",
            f"your person has switched this off: {label}'s question is theirs to answer",
        )
    placement = fleet.placed_agent(project, label)
    if not _is_claude_code(placement.agent):
        raise Refused("not_showing", f"{label} is not Claude Code, and has no such question")
    last = _wait_until_still(placement, label)
    raw = _raw_mark(placement.row)
    why = _holds_the_key(placement, last)
    if why is None and not _press_once(placement, last, raw):
        why = "screen_moved"
    if why is not None:
        raise Refused(why, _NOT_PRESSED[why].format(label=label))
    until = time.monotonic() + SOON
    while time.monotonic() < until:
        time.sleep(0.2)
        lines = placement.pane.captured()
        if not claude_screen.teach_auto_mode_stands(lines):
            pressed = _raw_mark(placement.row)
            _seen_gone(placement, lines, pressed, _read_mark(pressed))
            return placement.agent
    now = datetime.now(tz=UTC)
    with store_session() as store:
        store.set_meta(MARK + placement.row.id, Mark(STANDS, now).as_stored())
    raise Refused(
        "still_showing",
        f"Esc was pressed in {label}'s window and the question is still there: it is your "
        "person's to answer",
        claude_screen.TEACH_AUTO_MODE_SAID,
    )


_NOT_PRESSED: Final = {
    "not_showing": "{label}'s window does not show it now: nothing was pressed",
    "person_typing": "someone typed in {label}'s window within the last minute: nothing was "
    "pressed. It is theirs to answer",
    "scrolled_back": "{label}'s window was left scrolled back, where a key does not reach Claude "
    "Code: nothing was pressed. Once someone presses q there, ask again",
    "screen_moved": "{label}'s window changed as rlx looked: nothing was pressed. Look again",
}


def _raw_mark(row: FleetAgent) -> str | None:
    with store_session() as store:
        return store.get_meta(MARK + row.id)


def _wait_until_still(placement: Placed, label: str) -> datetime:
    """When ``placement``'s pane last printed, once it has shown the question unchanged for a
    moment: tmux says it in whole seconds, so one that printed this second may print again in it.
    :class:`Refused` as soon as its screen shows anything but the question."""
    from aisquare.services import fleet
    from aisquare.services.captain import screen as pane_screen

    until = time.monotonic() + 2 * SOON
    while True:
        facts = placement.pane.facts()
        lines = placement.pane.captured()
        if facts is None or not claude_screen.teach_auto_mode_stands(lines):
            shown = pane_screen.typing_refused(placement.agent, lines) if facts else None
            if shown is None:
                raise Refused("not_showing", _NOT_PRESSED["not_showing"].format(label=label))
            raise Refused(
                "other_question",
                f"{label}'s window shows {shown}, and this closes only a whole "
                "'Teach auto mode' question over an empty input box: nothing was pressed. It is "
                "your person's to answer",
                shown,
            )
        last = facts.last_output
        if last is not None and datetime.now(tz=UTC) - last > fleet.ACTIVITY_WINDOW:
            return last
        if time.monotonic() >= until:
            raise Refused("screen_moved", _NOT_PRESSED["screen_moved"].format(label=label))
        time.sleep(0.5)
