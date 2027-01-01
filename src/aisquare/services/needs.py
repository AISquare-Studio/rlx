"""What needs the person on one project: the one rule every place that says so reads.

The board's needs-you lane, the board's bell, the sidebar's bell and its needs-you marks (the
project card, the group header) each asked their own question until 0.10.3, and they disagreed:
the lane read the stored session row, the sidebar the fleet's derived state, so a permission the
person had granted still said "waits for you in its pane" on the lane until the turn's Stop
(RA2), and the lane listed cards that wait on another agent, in review or blocked (RA1). Now each
asks :func:`project_needs`, or for one fleet row :func:`agent_need`, so they cannot disagree.

The owner's relax principle (#6683, #7005; the needs-you audit): the bell and the lane flag
only when rlx itself failed and a person has to act; waiting is never a need, but for one that
the person asked to finish and that cannot without them (``answer``). The kinds today:

- ``waiting``: an agent waits in its pane on a human gate (a permission prompt, an MCP form, a
  Codex approval) or stopped on auto-mode refusals: its fleet row's DERIVED state is
  ``attention`` (``fleet._derive``). That clears the moment the pane moves on after a grant,
  where the stored row stays ``attention`` until the turn ends: rlx installs no PostToolUse
  hook for Claude Code. So does one held before or outside a turn, where no hook runs (RA8,
  RA9): Claude Code's folder-trust question or its first-run Security notes, a Codex dialog
  before its first hook, a first message no turn took (``unsent``), and a Claude Code dialog
  its screen reader does not know (Teach auto mode). Its row says which (:func:`waiting_said`).
- ``answer`` (MM2): a manager its person told to wrap up has asked them something, and cannot
  quit until it is answered or the wrap-up is taken back (``FleetAgentStatus.wrapping``). Nothing
  broke: it rings no bell, and silence hides it. What a manager asks at any other time is none.
- ``failed``: an agent whose turn ended on an API error (a login that expired, credit run out,
  the API overloaded past Claude Code's retries) and that has waited at its prompt since
  (RA3, ``FleetAgentStatus.turn_failed``). Nothing retries it, but a turn that failed on the
  network, which rlx continues once its API can be found again (NR1, ``services.net_back``):
  while its API's network is down that one is no need (rlx picks it up; its row says it
  waits), and once the Mac only remembers the API as not found, the flush is the person's. It
  clears with the next turn's first hook, or the agent's end.
- ``handover``: an agent at its usage limit whose automatic hand-over failed with no reset to
  resume at (#104, ``FleetAgentStatus.handover_failed``).
- ``not_restarted``: an agent a hand-over stopped and whose replacement did not start, with
  no live manager to take it (RA6, ``FleetAgentStatus.not_restarted``): its ended row stays in
  the listing while it needs the person, so Restart has a row. It clears when a row of its
  label starts again, its task closes, or an hour after its end. Of several managers it is the
  agent's own that takes it, and one of them that did not start again is one too, for a day,
  or until a person stops it.
- ``killed_again`` (PK1): an agent a signal from outside rlx ended again within 10 minutes of
  rlx bringing it back (``FleetAgentStatus.killed_again``, ``services.revive``): left for the
  person, its row where *Restart (resume)* is. The first such death raises nothing while rlx
  brings it back (``FleetAgentStatus.reviving``): rlx acts, not the person.
- ``lost`` (RA4): an agent whose pane is gone, or out of reach on another tmux server
  (``FleetAgentStatus.held``).
- ``crashed`` (RA4): an agent whose process exited with a failing status, its window still
  standing (the 💤 row): nobody asked it to stop.
- ``manager_down`` (RA5): the project's manager lost or crashed, with no manager running,
  paused or at its limit to replace it, and no hand-over moving it. ONE row for the project,
  in place of the manager's own ``lost`` or ``crashed``.
- ``fleet_down`` (RA5): tmux is not answering for the project: no server of any of its live
  rows could be asked on this read (``FleetAgentStatus.unheard``). ONE row for the project.
  A read that failed outright is not this: it is said as a quiet notice by its host (the bell
  core's rule), since a store locked for a moment fails it as well as tmux would.

Kept out on purpose: a card in review or blocked (another agent acts: Work lists them), a
question an agent or the manager asks the owner on the board (RA7: no rlx failure; its ❓ line
on the board's Stream says it, and the Stream's filter finds it), a usage limit with a known
reset (``⏳``, waiting), a hand-over that resumes by itself at the reset, an agent the person or
its manager stopped (``ended_by`` ``stopped``: its window goes with it), a clean exit 0 (a
worker that finished), a paused agent, and the row a stop or a hand-over is ending
(``fleet._handed_over``): its pane may read dead or gone for the seconds the stop takes, and its
server gone with it.

Silence mode (OA2) hears none of them: no bell, and no needs-you dot. With *Critical needs still
show while silenced* ticked (SM1, ``[ui] critical_while_silenced``) it still hears the
:data:`CRITICAL` ones, every kind but ``waiting`` and ``answer``: rlx failed there, where an agent
waiting on the person is only waiting (:func:`heard_kinds`).

Nothing here reads a pane, the store, the board or the network: an agent's need is read off
the row the fleet already derived for the sidebar (``fleet._with_session_failures`` flags
``failed`` and ``not_restarted``). A project's need (``manager_down``, ``fleet_down``) is read
off the same rows, all of them at once (:func:`agent_needs`).
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

from aisquare.core import netcheck
from aisquare.core.agent_adapters import claude_provider, claude_screen
from aisquare.core.claude_accounts import format_reset
from aisquare.core.config import SILENCE_ALL, SILENCE_CRITICAL, Silence
from aisquare.services import held_wakes, managers, questions
from aisquare.services import team as team_service

if TYPE_CHECKING:
    from aisquare.models import FleetAgent, FleetAgentStatus

WAITING = "waiting"
ANSWER = "answer"
FAILED = "failed"
HANDOVER = "handover"
NOT_RESTARTED = "not_restarted"
KILLED_AGAIN = "killed_again"
LOST = "lost"
CRASHED = "crashed"
MANAGER_DOWN = "manager_down"
FLEET_DOWN = "fleet_down"

KINDS: tuple[str, ...] = (
    FLEET_DOWN,
    MANAGER_DOWN,
    WAITING,
    ANSWER,
    FAILED,
    LOST,
    CRASHED,
    HANDOVER,
    NOT_RESTARTED,
    KILLED_AGAIN,
)
"""Every kind of need, in the order the lane lists them: the project's first, a whole fleet
being the larger failure."""

AGENT_KINDS: frozenset[str] = frozenset(
    {WAITING, ANSWER, FAILED, HANDOVER, NOT_RESTARTED, KILLED_AGAIN, LOST, CRASHED}
)
"""The kinds one fleet row raises (:func:`agent_need`): what the sidebar's :data:`MARK` shows."""

PROJECT_KINDS: frozenset[str] = frozenset({MANAGER_DOWN, FLEET_DOWN})
"""The kinds a project raises, one row for it whatever its rows say (:func:`agent_needs`)."""

RINGS: frozenset[str] = frozenset(
    {WAITING, FAILED, NOT_RESTARTED, KILLED_AGAIN, LOST, CRASHED, MANAGER_DOWN, FLEET_DOWN}
)
"""The kinds whose arrival sounds the terminal bell (:func:`rings`), once per flip: rlx failed
and a person must act. A failed hand-over at a usage limit counts in the card's :data:`MARK` and
has its lane row, but has never sounded the bell, and nor does :data:`ANSWER`: nothing broke."""

ONLY_WAITING: frozenset[str] = frozenset({WAITING, ANSWER})
"""The kinds where an agent waits on the person's answer and nothing broke (a permission, a
dialog, a first message no turn took; what a manager that wraps up asks): those a person
heads-down silences."""

CRITICAL: frozenset[str] = frozenset(KINDS) - ONLY_WAITING
"""The kinds silence's critical-only choice still hears (SM1, :func:`heard_kinds`): rlx itself
failed and a person must act, the relax principle's needs. A kind added later is critical unless
it is taken out here by name (:data:`ONLY_WAITING`)."""


def heard_kinds(silence: Silence) -> frozenset[str]:
    """The kinds whose arrival may ring the bell (:data:`RINGS` among them) and whose need draws
    the project's dot, at ``silence`` (``core.config.UiSettings.silence``): every kind with
    silence off, the :data:`CRITICAL` ones in silence's critical-only choice, none in silence
    (OA2). What needs the person is the same at each: this is what is heard and drawn of it."""
    if silence == SILENCE_ALL:
        return frozenset()
    if silence == SILENCE_CRITICAL:
        return CRITICAL
    return frozenset(KINDS)


PROJECT_KEY = "project:"
"""What a project's need is keyed by in a :func:`frame`, before its id: no agent id starts so."""

FLEET_SUBJECT = "tmux"
"""The subject of a ``fleet_down`` need: no agent, since none of them could be seen. Its words
start with it."""

MANAGER_SUBJECT = "the manager"
"""What a ``manager_down`` need's words start with, whichever agent held the seat; one of
several goes by its own name (:func:`agent_said`). The lane cuts it in its middle when the row
is too narrow, as it cuts an agent's name (:func:`named`)."""

MARK = "●"
"""How a need is drawn wherever rlx shows one (OA3): the project card, the group header, an
agent's row, the lane, ``fleet ls``, ``board -w``. One cell, no count: it replaced the bell emoji
and the count beside it (the owner's ask: calmer, still a signal). Each surface draws it in the
theme's error at a muted level (``cli.ui.theme.needs_you_colour``), or under a theme of the
terminal's own colours in the terminal's red."""

WORDS = "needs you"
"""What :data:`MARK` says, in words: beside it where a surface has room (the legend, the feed,
the board's team block), in the tooltip where it has none (the card, the group header, the row).
A screen reader reads these where the mark alone reads as a shape."""


@dataclass(frozen=True)
class Need:
    """One thing that needs the person: its kind, and whom it is about."""

    kind: str
    """One of :data:`KINDS`."""
    subject: str
    """The agent's name as asq's left pane shows it, the fleet row's label, for an agent's need;
    what a project's need's words start with for a project's. The lane's row selects the agent
    by it."""
    agent_id: str | None = None
    """The fleet row's id, for an agent's need and ``manager_down`` (``None`` for
    ``fleet_down``, which names no agent)."""
    said: str = ""
    """What the lane's row says of an agent's or a project's need (:func:`agent_said`): what
    happened, then the one thing to do. It starts with its name (:func:`named`), which the lane
    cuts in its middle when the row is too narrow, never the rest (``board_parts.fit_need``)."""


MANAGER_DOWN_SAID = f"{MANAGER_SUBJECT} is down: open it to restart it"
MANAGER_AWAY_SAID = f"{MANAGER_SUBJECT} is out of reach: open it to see why"
"""``manager_down`` for a manager held as another tmux server's (out of reach, not gone)."""
FLEET_DOWN_SAID = f"{FLEET_SUBJECT} isn't answering: open it to see what to do"


def named(kind: str, subject: str, said: str = "") -> str:
    """The name a need's words (:attr:`Need.said`) start with, for the lane to cut in its middle
    when its row is too narrow, never what to do: the agent's label for an agent's need,
    :data:`MANAGER_SUBJECT` for ``manager_down`` (whose subject is the manager's label, the row
    it selects), unless its words (``said``) name it as one of several, and
    :data:`FLEET_SUBJECT` for ``fleet_down``."""
    if kind == MANAGER_DOWN and not said.startswith(f"{subject} "):
        return MANAGER_SUBJECT
    return subject


def agent_need(status: FleetAgentStatus, *, now: datetime | None = None) -> str | None:
    """The need one fleet row raises, by the state the fleet DERIVED for it (never its stored
    session row): ``waiting`` while its state is ``attention``; ``failed`` while it waits since
    its turn ended on an API error (RA3); ``handover`` while its failed hand-over stands
    (#104); ``not_restarted`` for the ended row of a hand-over that could not start the
    replacement (RA6); ``lost`` while its pane is gone or out of reach, ``crashed`` once it
    exited with a failing status (RA4); ``answer`` while a manager that wraps up and runs waits
    for its person's (MM2); else none. A row a stop or a hand-over is ending raises
    no ``lost`` or ``crashed``: that is rlx at work, not rlx failing. ``now`` decides the mark's
    grace (``fleet.HANDOVER_GRACE``)."""
    if status.state == "attention":
        return WAITING
    if status.turn_failed is not None and not _waits_for_the_network(status):
        return FAILED
    if status.handover_failed:
        return HANDOVER
    if status.not_restarted:
        return NOT_RESTARTED
    if status.killed_again:
        return KILLED_AGAIN
    if status.reviving:
        return None  # rlx brings it back within seconds: nothing for the person to do
    failed = _failure(status)
    if failed is None and status.wrapping == managers.YOUR_ANSWER:
        return ANSWER if status.state in ("working", "waiting") else None
    if failed is None or _moving(status, now):
        return None
    return failed


def _waits_for_the_network(status: FleetAgentStatus) -> bool:
    """A turn that failed on the network while its API's network is down (NR1), or whose
    continue rlx typed and is still sending (its Enter pressed once the pane answers): rlx
    picks it up by itself (``services.net_back``), so it waits on nothing of the person's; its
    row says which (``netcheck.WAITS_DETAIL``, ``netcheck.SENDING_DETAIL``)."""
    failure = status.turn_failed or ""
    waits = (netcheck.OFFLINE, netcheck.SENDING)
    return status.net in waits and netcheck.network_failure(failure)


def waiting_said(status: FleetAgentStatus) -> str:
    """What the lane says of an agent whose need is :data:`WAITING`: what holds it, read off
    the detail the fleet derived (``fleet._with_trust_prompts``, ``fleet._with_first_prompts``,
    ``fleet._derive``), and the one thing to do, in plain words and no command (R13). Each is
    short enough that the lane draws it whole at 60 columns for a label of up to 10
    characters, and its row whole at 100, its key's words too, for ``coder-1``; at 70-80
    columns the lane says its short form (:func:`short_said`, :data:`SHORTER`)."""
    from aisquare.services import fleet as fleet_service  # its constants; nothing is read

    label = status.agent.label
    detail = status.detail or ""
    if detail.startswith(fleet_service.TRUST_PROMPT):
        return f"{label} asks for folder trust: open it to answer"
    if detail == fleet_service.SECURITY_NOTES_DETAIL:
        return f"{label} shows Security notes: open it to go on"
    if detail.startswith(fleet_service.AT_A_DIALOG):
        return f"{label} is at a dialog: open it to answer"
    if detail == questions.RUN_ANYWAY:
        return f"{label} asks to run what was blocked: open it to answer"
    if detail.startswith(held_wakes.CANT_BE_WOKEN):
        return _held_wake_said(label, detail)
    if detail.startswith(fleet_service.UNREAD_DIALOG):
        return _unread_dialog_said(label, detail.removeprefix(fleet_service.UNREAD_DIALOG))
    if fleet_service.UNSEEN in detail:
        return f"{label} didn't load rlx's plugin: open it"
    if detail.startswith(fleet_service.NEW_SETTINGS_DETAIL):
        return f"{label} follows new settings: open it"
    if detail.startswith(fleet_service.UNCHECKED_DETAIL):
        return f"{label} runs without rlx's checks: restart it"
    if status.agent.first_prompt == "unsent":
        return f"{label} missed its message: open it to resend"
    return f"{label} waits for you in its pane"


def _held_wake_said(label: str, detail: str) -> str:
    """The lane's words for ``label``, whose wake is held back (``held_wakes.with_the_person``), and
    by what, in few words. The row's detail has the dialog's own name."""
    why = detail.removeprefix(f"{held_wakes.CANT_BE_WOKEN}: ")
    return f"{label}{_CANT_BE_WOKEN}{_HELD_BY.get(why, _HELD_BY_A_DIALOG)}: open it"


_CANT_BE_WOKEN = f" {held_wakes.CANT_BE_WOKEN}"
_HELD_BY = {
    held_wakes.A_DRAFT: ", a draft is there",
    held_wakes.NO_ANSWER: ", it takes no text",
    held_wakes.THE_HOUR: ", no wakes left",
    claude_screen.RATING_SAID: ", a survey is up",
}
_HELD_BY_A_DIALOG = ", a dialog is up"


def _unread_dialog_said(label: str, asking: str) -> str:
    """The lane's words for ``label`` at a dialog no hook reported, ``asking`` the screen
    reader's words for it after the detail's ``": "``: "rlx doesn't know" only for the chooser
    it reads by its box alone (review of #774, NIT 3). Claude Code's auto-mode setup says what
    it asks; any other dialog it names (before the first hook) as a Codex dialog does."""
    asking = asking.removeprefix(": ")
    if asking == claude_screen.TEACH_AUTO_MODE_SAID:
        return f"{label} asks to teach auto mode: open it"
    if asking == claude_screen.UNKNOWN_DIALOG_SAID:
        return f"{label} is at a dialog rlx doesn't know: open it"
    return f"{label} is at a dialog: open it to answer"


_SIGNED_OUT = re.compile(r"auth|login|unauthori[sz]ed|credential", re.IGNORECASE)
"""A failed turn's error that a sign-in mends: Claude Code's ``authentication_failed``, Codex's
``unauthorized``."""
_OUT_OF_CREDIT = re.compile(r"billing|credit|payment", re.IGNORECASE)
"""A failed turn's error that another account mends: Claude Code's ``billing_error``."""
_NO_MODEL = re.compile(r"model_unavailable")
"""A failed turn's error that another model mends, and no retry: the account does not have the one
the agent was started on (``AgentEvent.error``)."""


def failed_turn_said(
    label: str, failure: str, *, provider: str | None = None, net: str | None = None
) -> str:
    """What the lane says of ``label``'s failed turn (``failure``: its ``turn_failed`` line,
    ``<error>: <message>``): what happened, and the one thing to do, read off the error alone
    (the message is the API's, and may say anything), but for Kimi's own words for a plan without
    Kimi Code, a login on the wrong workspace or plan (``core.kimi_accounts.refused_words``),
    which no retry mends and the agent's view says the fix of. A login that expired is signed in
    again
    in its pane; credit run out is mended on another account, as its Move does; a model its
    account does not have is mended by picking another in its pane; anything else
    (overloaded, a server error) is tried again. Short enough that the lane draws its row whole
    at 100 columns, its key's words too, for a label of up to 10 characters.

    An agent on another provider's key (a Kimi Code key, an Amazon Bedrock key: ``provider``,
    its launch spec's ``LaunchSpec.provider``) has no login to sign in again: the key was
    refused, and a new one goes in on the Accounts page (its row's *Replace key*). A sign-in in
    its pane would put an Anthropic login into the slot (RR1 of 0.10.3, MINOR 8).

    A failure that was the network's (NR1, ``net``: what the network check found of its own
    API's host while the outage lasts, ``FleetAgentStatus.net``) says what holds it: offline, it
    waits, and rlx picks it up once the network is back (``services.net_back``; no need then, so
    these words are its row's, not the lane's); back online with the Mac still remembering the
    API as not found, a DNS flush is the one thing to do (the app's command palette, the menu
    bar); once rlx typed its continue and gave up pressing its Enter, the line is in its box, and
    pressing Enter there sends it. Behind a proxy, for an API whose host rlx does not know, and
    once the network is back, it is a turn to retry again."""
    held = (netcheck.OFFLINE, netcheck.STALE, netcheck.UNSENT)
    if net in held and netcheck.network_failure(failure):
        if net == netcheck.OFFLINE:
            return f"{label} {netcheck.WAITS_DETAIL}"
        if net == netcheck.UNSENT:
            return f"{label}: open it and press Enter to continue"
        return f"{label} can't find the API: flush DNS"
    from aisquare.core import kimi_accounts

    error, _, said = failure.partition(":")
    error = error.strip()
    if kimi_accounts.refused_words(said):  # Kimi's words for a plan without Kimi Code
        return f"{label} has no Kimi Code: open it to see why"
    if _SIGNED_OUT.search(error):
        found = claude_provider.provider_row(provider) if provider is not None else None
        if found is not None:
            # The provider's short name (Kimi key, Ergo key): "Bedrock key" ran the row to 51
            # cells at a 10-character label, past the lane's 48 (the tester's U7 on #146).
            return f"{label}'s {found.short} key was refused: open Accounts"
        return f"{label}'s login expired: open it to sign in"
    if _OUT_OF_CREDIT.search(error):
        return f"{label} is out of credit: open it to move it"
    if _NO_MODEL.search(error):
        return f"{label} lacks its model: open it to pick one"
    return f"{label}'s turn failed: open it to retry"


def not_restarted_said(label: str) -> str:
    """What the lane says of an agent a hand-over stopped and could not start again: its row is
    where Restart is. As short as :func:`failed_turn_said`'s."""
    return f"{label} didn't restart: open it to restart it"


BEFORE_IT_QUITS = " before it quits"


def answer_said(label: str) -> str:
    """The lane's words for a manager that wraps up and waits for its person's answer. Opening
    it is where it is answered, or its wrap-up is taken back."""
    return f"{label} waits for {managers.YOUR_ANSWER}{BEFORE_IT_QUITS}"


def killed_again_said(label: str) -> str:
    """What the lane says of an agent killed again soon after rlx brought it back (PK1): its row
    is where *Restart (resume)* is. As short as :func:`not_restarted_said`'s."""
    return f"{label} was killed again: open it to resume it"


def handover_said(
    label: str, *, no_room: bool, room_at: datetime | None, now: datetime | None = None
) -> str:
    """What the lane says of ``label``'s failed hand-over: only what opening it offers (RA16),
    by whether another account of its agent can take it by hand now (``no_room``: none can,
    ``FleetAgentStatus.handover_no_room``) and when one can (``room_at``):

    - one can: ``couldn't be moved: open it to move it`` (``team.handover_failed_said``), and
      asq's agent view offers *Move*;
    - none can until a limit lifts: ``can't be moved: open it in 3h 10m``, when the view
      offers *Move*, and says so meanwhile;
    - none can, and none will by itself: ``can't be moved: open it to see why``, where the
      view says that no other account can take it, and what would.

    The last two share their short form (:func:`short_said`), ``can't be moved: open it``,
    which the lane draws whole with a name cut to its fewest cells at 70 columns. As short as
    :func:`failed_turn_said`'s, a distance of the longest (``in 12h 05m``) included."""
    moment = now or datetime.now(tz=UTC)
    if not no_room or (room_at is not None and room_at <= moment):
        return team_service.handover_failed_said(label)
    if room_at is not None:
        when = format_reset(room_at, now=moment, clock=False)
        return f"{label} can't be moved{ACTION} {when}"
    return f"{label} can't be moved{ACTION} to see why"


def lost_said(label: str, *, held: bool = False) -> str:
    """A lost agent's row: its pane gone (Restart, on its row, starts it again), or out of
    reach on another tmux server (its row says why)."""
    if held:
        return f"{label} is out of reach: open it to see why"
    return f"{label} is lost: open it to restart it"


def crashed_said(label: str) -> str:
    """A crashed agent's row; its exit status is in the agent's view, and in a pick's detail."""
    return f"{label} crashed: open it to restart it"


def agent_said(status: FleetAgentStatus, kind: str, *, now: datetime | None = None) -> str:
    """The lane's words for the need ``kind`` that ``status`` raises (:func:`agent_need`), or,
    for ``manager_down``, that its manager row raises for the project; a distance in them
    measured from ``now``."""
    label = status.agent.label
    if kind == MANAGER_DOWN:
        said = MANAGER_AWAY_SAID if status.held else MANAGER_DOWN_SAID
        if status.agent.manager is None:
            return said
        return f"{label}{said.removeprefix(MANAGER_SUBJECT)}"  # one of several: which one
    if kind == LOST:
        return lost_said(label, held=status.held)
    if kind == CRASHED:
        return crashed_said(label)
    if kind == FAILED:
        spec = status.agent.launch_spec
        provider = claude_provider.provider_named(spec.provider if spec is not None else None)
        return failed_turn_said(label, status.turn_failed or "", provider=provider, net=status.net)
    if kind == HANDOVER:
        return handover_said(
            label,
            no_room=status.handover_no_room,
            room_at=status.handover_room_at,
            now=now,
        )
    if kind == NOT_RESTARTED:
        return not_restarted_said(label)
    if kind == KILLED_AGAIN:
        return killed_again_said(label)
    if kind == ANSWER:
        return answer_said(label)
    return waiting_said(status)


ACTION = ": open it"
"""How each need's words ask for the one thing to do, after what happened (R13: plain words,
no command): ``coder-1 didn't restart: open it to restart it``. What follows says what for."""

SHORTER = {
    " asks for folder trust": " asks for trust",
    " shows Security notes": " has notes to read",
    " didn't load rlx's plugin": " isn't seen by rlx",
    " missed its message": " missed a message",
    " asks to teach auto mode": " is at a dialog",
    " is at a dialog rlx doesn't know": " is at a dialog",
    " asks to run what was blocked": " is at a dialog",
    **{f"{_CANT_BE_WOKEN}{why}": _CANT_BE_WOKEN for why in (*_HELD_BY.values(), _HELD_BY_A_DIALOG)},
}
"""What happened, said shorter in a short form, where the words of :func:`waiting_said` are
too long for the lane at 70 columns even without what the action is for (RA8, RA9): the
folder-trust question, the Security notes, an agent rlx's plugin does not report, a message
no turn took, the dialogs no hook
reported, each then just a dialog, as a Codex dialog is, and a wake held back, without what
holds it."""


def short_said(said: str) -> str:
    """``said`` without what its action is for: ``coder-1 didn't restart: open it``. The lane
    says this where the whole sentence does not fit even with the name at its fewest cells
    (#7544: asq at 70-80 columns, its sidebar shown, gives the lane 38-47 cells); the action
    itself always stays. What happened is said shorter where :data:`SHORTER` has it
    (``coder-1 asks for trust: open it``), so each fits 38 cells. Words with no
    :data:`ACTION` are their own short form, but for :data:`BEFORE_IT_QUITS`."""
    head, action, _ = said.partition(ACTION)
    if not action:
        return said.removesuffix(BEFORE_IT_QUITS)
    for whole, shorter in SHORTER.items():
        if head.endswith(whole):
            head = head.removesuffix(whole) + shorter
            break
    return f"{head}{action}"


def _failure(status: FleetAgentStatus) -> str | None:
    """``lost`` or ``crashed`` by the row alone, before the hand-over check."""
    agent = status.agent
    if agent.ended_at is None and (status.state == "lost" or status.held):
        return LOST
    if (
        status.state == "exited"
        and agent.paused_at is None
        and agent.ended_by != "stopped"
        and agent.exit_status not in (0, None)
    ):
        return CRASHED
    return None


def _moving(status: FleetAgentStatus, now: datetime | None) -> bool:
    """Whether a stop or a hand-over in flight is ending ``status``'s row: its session holds
    the mark both set (``fleet._handed_over``)."""
    from aisquare.services import fleet  # lazy: the fleet's module, read only for a failure

    return fleet._handed_over(status.agent, status.session, now or datetime.now(UTC))


def _is_manager(status: FleetAgentStatus) -> bool:
    return team_service.base_role(status.agent.role) == team_service.MANAGER_ROLE


def _replaces_a_manager(status: FleetAgentStatus) -> bool:
    """Whether ``status`` is a manager that holds the project's seat: one running (any process
    state, ``unknown`` too: tmux could not say it is gone), paused, or at its limit, OA7's
    "active" manager. Never one held as another server's: out of reach, it is ``lost``."""
    from aisquare.services import fleet  # lazy, as in :func:`_moving`

    return (
        _is_manager(status)
        and not status.held
        and (status.state in fleet.PROCESS_STATES or status.state == "paused")
    )


_SEAT: Final = "/"
"""Between a project's id and a manager's name in :func:`_seat`: in neither."""


def _seat(agent: FleetAgent) -> str:
    """The manager's seat ``agent`` holds or held: its project's one, by the project's id, or,
    of several (MM1), its own by its name."""
    if agent.manager is None:
        return agent.project_id
    return f"{agent.project_id}{_SEAT}{agent.manager}"


def _assess(
    statuses: Iterable[FleetAgentStatus], *, now: datetime | None
) -> tuple[list[tuple[FleetAgentStatus, str | None]], dict[str, Need | None]]:
    """Each row with its need, and each project's (``None`` for a project seen with none).

    A row's ``lost`` or ``crashed`` is dropped when a newer row of its project holds its label
    (a restart or a respawn took it on), and a manager's goes to its project as
    ``manager_down`` when no manager holds the seat (:func:`_replaces_a_manager`): one row for
    the project, never one for the row as well. Of several managers each has a seat of its own
    (:func:`_seat`): one that is up hides none that is down. A project whose every live row's
    server went unasked (``unheard``) is ``fleet_down``, the rows a stop or a hand-over is ending
    left out."""
    rows = list(statuses)
    newest: dict[tuple[str, str], datetime] = {}
    for status in rows:
        key = (status.agent.project_id, status.agent.label)
        newest[key] = max(newest.get(key, status.agent.created_at), status.agent.created_at)
    seated = {_seat(status.agent) for status in rows if _replaces_a_manager(status)}
    assessed: list[tuple[FleetAgentStatus, str | None]] = []
    projects: dict[str, Need | None] = {}
    for status in rows:
        project_id = status.agent.project_id
        projects.setdefault(project_id, None)
        if _is_manager(status):
            projects.setdefault(_seat(status.agent), None)  # seen, so its going down rings
        kind = agent_need(status, now=now)
        if kind in (LOST, CRASHED):
            newer = newest[(project_id, status.agent.label)] > status.agent.created_at
            if newer:
                kind = None
            elif _is_manager(status):
                seat = _seat(status.agent)
                if seat not in seated and projects.get(seat) is None:
                    projects[seat] = Need(
                        MANAGER_DOWN,
                        status.agent.label,
                        agent_id=status.agent.id,
                        said=agent_said(status, MANAGER_DOWN, now=now),
                    )
                kind = None
        assessed.append((status, kind))
    by_project: dict[str, list[FleetAgentStatus]] = {}
    for status in rows:
        # A row a stop or a hand-over is ending is out of the count: its server may go with
        # its last window (`exit-empty`), and the rows on it then read unheard.
        if status.agent.ended_at is None and not status.held and not _moving(status, now):
            by_project.setdefault(status.agent.project_id, []).append(status)
    silent = {pid for pid, live in by_project.items() if all(s.unheard for s in live)}
    for project_id in silent:
        # tmux silent says more than a manager down it could not see: the one row is this one.
        for seat in [key for key in projects if key.startswith(f"{project_id}{_SEAT}")]:
            projects[seat] = None
        projects[project_id] = Need(FLEET_DOWN, FLEET_SUBJECT, said=FLEET_DOWN_SAID)
    return assessed, projects


def agent_needs(statuses: Iterable[FleetAgentStatus], *, now: datetime | None = None) -> list[Need]:
    """The needs the fleet's rows raise, each project's first, then each row's in the rows'
    order: what the sidebar's :data:`MARK` shows, and the lane's rows."""
    assessed, projects = _assess(statuses, now=now)
    found = [need for need in projects.values() if need is not None]
    found += [
        Need(
            kind,
            status.agent.label,
            agent_id=status.agent.id,
            said=agent_said(status, kind, now=now),
        )
        for status, kind in assessed
        if kind is not None
    ]
    return found


def session_state(stored: str, status: FleetAgentStatus | None) -> str:
    """The state a board's team block shows for a session row stored ``stored``, whose fleet
    row is ``status`` (``None``: no fleet row for it was read). Its :data:`MARK` is this
    model's, as the lane's and the bell's are: a stored ``attention`` shows ``attention`` only
    while that row's need is :data:`WAITING`. One the fleet derived past (a granted permission:
    the pane moved on) shows the derived state; one with no fleet row (a session started by
    hand, or a fleet that could not be read) shows ``waiting``, as the lane and the bell leave
    it out. Any other stored state shows as stored."""
    if stored != "attention":
        return stored
    if status is None:
        return "waiting"  # the state at its prompt, not the need
    return "attention" if agent_need(status) == WAITING else status.state


def drawn(statuses: Iterable[FleetAgentStatus], *, silenced: bool) -> list[FleetAgentStatus]:
    """The rows as a surface draws them: as they are, or while silence mode is on (OA2, the
    bottom bar's toggle, ``[ui] bell`` off) with no :data:`MARK` to draw: a row whose derived
    state is ``attention`` reads ``waiting``, the state it waits at. For drawing alone. What
    needs the person is unchanged, and the bell compares the rows as they are (:func:`frame`),
    so turning silence off brings each mark back without a ring for a flip it already saw."""
    if not silenced:
        return list(statuses)
    return [
        status.model_copy(update={"state": "waiting"}) if status.state == "attention" else status
        for status in statuses
    ]


def frame(
    statuses: Iterable[FleetAgentStatus], *, now: datetime | None = None
) -> dict[str, str | None]:
    """One frame as the bell compares them (:func:`rings`): each row's need, by its agent id,
    ``None`` for a row seen with none, and each project's (``manager_down``, ``fleet_down``) by
    :data:`PROJECT_KEY` and its id, ``None`` for a project seen with none."""
    assessed, projects = _assess(statuses, now=now)
    seen: dict[str, str | None] = {status.agent.id: kind for status, kind in assessed}
    for project_id, need in projects.items():
        seen[PROJECT_KEY + project_id] = need.kind if need is not None else None
    return seen


def rings(
    before: Mapping[str, str | None],
    after: Mapping[str, str | None],
    *,
    heard: Collection[str] = RINGS,
) -> bool:
    """Whether ``after`` sounds the terminal bell: an agent, or a project, ``before`` saw now
    raises a need of :data:`RINGS` it did not raise then. Never on the first frame (nothing
    changed: the person just opened the app), for an agent first seen, or again while its need
    stays; and never for a need going (a pane back, a manager restarted, tmux answering).
    ``heard``: the kinds silence still hears (:func:`heard_kinds`); a kind it does not hear
    rings nothing."""
    return any(
        kind in RINGS and kind in heard and agent_id in before and before[agent_id] != kind
        for agent_id, kind in after.items()
    )


def remember(
    before: Mapping[str, str | None], after: Mapping[str, str | None]
) -> dict[str, str | None]:
    """What the bell compares the next frame with: ``after``, and each agent ``before`` saw
    that ``after`` does not show, with the need it was last seen with. A row a hand-over
    stopped leaves the listing while its replacement starts; when none does it comes back as
    ``not_restarted``, an agent seen before, whose flip rings (RA6). So does one a collapsed
    group hid, or a project whose read failed, whose need is new once it shows again."""
    return {**before, **after}


FORGET_AFTER = timedelta(hours=1)
"""How long the bell keeps an agent no frame shows (:class:`Bell`): as long as an ended row can
come back as a need (``fleet.NOT_RESTARTED_WINDOW``, RA6). Past it, a row seen again is one
first seen, heard silently unless its agent was spawned since the bell's first frame."""


@dataclass
class Bell:
    """The bell between frames, as the sidebar and ``board -w`` keep it: each agent seen, with
    the need it was last seen with (:func:`remember`), and since when each one no frame shows
    has been gone, so it is forgotten past :data:`FORGET_AFTER` rather than kept for as long as
    asq runs (#7491, NIT 2)."""

    seen: dict[str, str | None] = field(default_factory=dict)
    gone_since: dict[str, datetime] = field(default_factory=dict)
    opened: datetime | None = None
    """When it heard its first frame, which rings nothing (the person just opened the app): a row
    first seen later rings only for an agent spawned since (:meth:`ring`)."""

    def ring(
        self,
        after: Mapping[str, str | None],
        now: datetime,
        *,
        born: Mapping[str, datetime] | None = None,
        heard: Collection[str] = RINGS,
    ) -> bool:
        """Whether the frame ``after`` sounds the bell, seen at ``now``; it is remembered for the
        next. A seen agent's flip rings (:func:`rings`). So does, once, as any new need does, an
        agent first seen with a need of :data:`RINGS` that was spawned after the bell's first
        frame (``born``: each row's ``FleetAgent.created_at``, :func:`born`): a spawn whose
        first frame finds it at its folder trust (RA9b). A row first seen any other way had its
        need before the person looked (a project whose first read failed, then worked; a
        folded group opened again past :data:`FORGET_AFTER`): it is heard, silently.

        ``heard``: the kinds silence still hears (:func:`heard_kinds`); one it does not hear
        rings nothing. The frame is remembered all the same, so a need that started while it
        was not heard rings no later, when silence goes off or its choice changes (SM1)."""
        opened = self.opened
        first_seen = (
            opened is not None
            and born is not None
            and any(
                kind in RINGS
                and kind in heard
                and agent_id not in self.seen
                and agent_id in born
                and born[agent_id] > opened
                for agent_id, kind in after.items()
            )
        )
        rung = rings(self.seen, after, heard=heard) or first_seen
        if opened is None:
            self.opened = now
        self.seen = remember(self.seen, after)
        for agent_id in after:
            self.gone_since.pop(agent_id, None)
        for agent_id in self.seen.keys() - after.keys():
            if now - self.gone_since.setdefault(agent_id, now) > FORGET_AFTER:
                del self.seen[agent_id], self.gone_since[agent_id]
        return rung


def born(statuses: Iterable[FleetAgentStatus]) -> dict[str, datetime]:
    """When each row's agent was spawned (``FleetAgent.created_at``), by its agent id: how the
    bell tells a spawn from a row that stood before it was first heard (:meth:`Bell.ring`)."""
    return {status.agent.id: status.agent.created_at for status in statuses}


def project_needs(
    statuses: Iterable[FleetAgentStatus] | None, *, now: datetime | None = None
) -> list[Need]:
    """Everything that needs the person on one project, in :data:`KINDS`' order.

    ``statuses``: the project's fleet rows as the fleet derived them (``fleet.list_agents``, the
    sidebar's frame); ``None`` while no frame has come, which raises no need: a stored row alone
    is not one (RA2). What the board holds raises none: a question to the owner is its asker's
    ❓ line on the Stream (RA7), a card in review or blocked another agent's (RA1).
    """
    found = agent_needs(statuses or (), now=now)
    order = {kind: place for place, kind in enumerate(KINDS)}
    return sorted(found, key=lambda need: order[need.kind])
