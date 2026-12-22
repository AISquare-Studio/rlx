"""The live board (``aisquare board --watch``).

Two implementations behind one entry point:

- **Interactive TUI** (needs the ``tui`` extra: ``pip install
  aisquare-cli[tui]``): board on the left (sessions + task table), a
  bot-style agent feed on the right, and a detail bar at the bottom —
  click/select any task or feed line to see its full, unclipped content.
  The feed scrolls; the board collapses on narrow terminals (or with ``b``).
  The widgets are ``cli.ui.board.BoardPanel`` — the same panel the fleet UI
  shows as a project's Board tab (docs/plans/fleet-tui.md §4.2); this module
  hosts it under a footer, the theme picker and its autosave.
- **Rich fallback** (no extra deps): a full-screen frame that refreshes in
  place and sizes the feed to the terminal height.

Only presentation lives here; all data comes from ``services.team``. The pure
renderers (``feed_line``, ``_session_lines``, the detail texts, the transcript
helpers) live here rather than beside the widgets because the fallback needs
them without Textual, and ``_load_saved_theme`` and the theme's key are imported
by the fleet UI, which reuses the theme persistence verbatim (the saver itself is
``cli.ui.theme.theme_autosave``'s, for both apps).
"""

from __future__ import annotations

import functools
import logging
import re
import time
from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from rich.cells import cell_len
from rich.text import Text

from aisquare.cli import board_names
from aisquare.cli.common import format_reset
from aisquare.core import event_time, harness, paths
from aisquare.core import program as prog
from aisquare.core.config import SILENCE_ALL, Silence, silence_of
from aisquare.core.console import stderr_console, stdout_console
from aisquare.core.state_file import read_state
from aisquare.core.store import unmet_needs
from aisquare.models import FleetAgentStatus, ProjectInfo, TeamEvent, TeamSession, TeamTask
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import model_memory
from aisquare.services import needs as needs_model
from aisquare.services import settings as settings_service
from aisquare.services import team as team_service

if TYPE_CHECKING:
    from textual.app import App

_log = logging.getLogger(__name__)


def role_icon(role: str) -> str:
    """The role's icon as asq's left pane draws it (``cli.ui.icons.role_icon``: one cell, the
    app's own mark, IC1), so a board line and the agent's row in the sidebar show one icon for
    one role (B1 #13), in the person's set (``[ui] icons``), which the shell, or
    :func:`run_watch` for ``board -w``, applied as it started: read here, it was read at the
    import of any module that draws a mark at its top level. Imported on first use: nothing
    under ``cli.ui`` loads at ``cli.app``'s import."""
    from aisquare.cli.ui import icons

    return icons.role_icon(role)


_ROLE_STYLE = {
    "planner": "cyan",
    "coder": "magenta",
    "runner": "green",
    "tester": "green",
    "debugger": "yellow",
    "remote": "yellow",
}
ROLE_STYLE_NONE = ""
"""The style of a role :data:`_ROLE_STYLE` gives no colour: none, so the text colour of the theme
or the terminal. It was Rich's ``white``, 1.03:1 to 1.33:1 on every light theme (#99)."""
_KIND_VERB = {
    "note": ("💬", "noted"),
    "decision": ("💡", "decided"),
    "question": ("❓", "asked"),
    "result": ("📊", "reported"),
    "join": ("👋", "joined the team"),
    "end": ("🚪", "left the team"),
    "focus": ("🎯", "is focusing on"),
    "activate": ("⚡", "activated the orchestrator"),
    "task_added": ("📌", "added"),
    "task_claimed": ("🤝", "claimed"),
    # Sent, as its author did it: 👀 is the reviewer's own icon (``role_icon``), and a line in a
    # coder's run, its author left blank, led with it as if the reviewer wrote it (BF10).
    "task_review": ("📤", "sent to review"),
    "task_done": ("✅", "finished"),
    "task_blocked": ("🧱", "hit a wall on"),
    "task_reopened": ("↩️", "bounced back"),
    "task_released": ("🔓", "released"),
    "task_dropped": ("🗑️", "dropped"),
    # The eight a feed line named by their bare kind (the board audit, B1 #5).
    "stale": ("🔕", "went quiet"),
    "signal": ("🚦", "set a signal"),
    "persona_attached": ("🎭", "attached a persona"),
    "mcp_pull": ("📥", "pulled context"),
    "captain_action": ("⚓", "had the captain act"),
    "capacity_freed": ("🟢", "freed capacity"),
    "brief_created": ("📝", "wrote a brief"),
    "fleet": ("🚢", "acted on the fleet"),
    # The fleet's own lines, which a Stream chip showed by their raw kind (B2's tester, #695).
    "agent_exited": ("💤", "exited"),
    "agent_paused": ("⏸", "paused"),  # Q4: ⏸ means paused everywhere
    "agent_renamed": ("🏷", "was renamed"),
    "restarted": ("🔁", "restarted"),
    "switched": ("⇄", "switched accounts"),
    "limited": ("⏳", "hit a usage limit"),
    "limited_handing_over": ("⏳", "hit a usage limit, moving"),
    "handover_failed": ("🚫", "could not be moved"),
    "before_limit": ("⏳", "nears a usage limit"),
    "attention": (needs_model.MARK, needs_model.WORDS),
    "notice": ("📣", "said"),
    "prompt_unsent": ("📭", "did not start its prompt"),
    "linked": ("🔗", "linked"),
    "linked_all_done": ("🔗", "finished its linked tasks"),
}
"""kind → (emoji, verb): how a feed line says what happened. A kind without one shows ``•``
and the kind itself. No kind's emoji is an author's icon (a role's, or the person's ⌨️): a line
that continues its author's run leaves the author out, and its kind's emoji is then the first
mark on it (BF10)."""

MARKED_KINDS: frozenset[str] = frozenset(
    kind for kind, (emoji, _verb) in _KIND_VERB.items() if emoji == needs_model.MARK
)
"""The kinds whose line draws the needs-you mark: in silence mode (OA2) their words alone."""


def clock(when: datetime, *, seconds: bool = False, now: datetime | None = None) -> str:
    """``when`` as the board writes a time: ``14:05`` today, ``Nov 24 14:05`` another day,
    ``2025-11-24 14:05`` another year (``core.event_time``, the text board's rule too): a bare
    ``14:05`` from yesterday read as today's (B1 #6)."""
    return event_time.stamp(when, seconds=seconds, now=now)


def one_row(text: str) -> str:
    """``text`` on one row: its lines joined by ``⏎`` (blank ones dropped), so a feed line is
    never taller than one row (B1 #4). The detail pane shows it whole."""
    return " ⏎ ".join(line.strip() for line in text.splitlines() if line.strip())


def _who(
    event: TeamEvent,
    roles: dict[str, str],
    names: Mapping[str, str] | None = None,
    *,
    role_styles: Mapping[str, str] | None = None,
) -> tuple[str, str, str]:
    """(emoji, name, style) for the author of an event: the name asq's left pane gives its
    agent (``names``, ``cli.board_names``, #140), the role's emoji and colour beside it; for a
    line no session wrote, the person (``team.PERSON``). A session the board's list no longer
    holds is named by its short id. A role with no colour of its own (a manager, a reviewer,
    one unassigned) is in the text colour (:data:`ROLE_STYLE_NONE`). ``role_styles``: each
    role's style where the host has its own, as :func:`_session_lines` takes it (the board's
    theme inks, BF13)."""
    if team_service.written_by_rlx(event):  # rlx's own line (PK1's revive): never the person's
        return "⚙️", team_service.RLX_AUTHOR, "dim"
    if event.session_id is None:
        return "⌨️", team_service.PERSON, "dim"
    role = roles.get(event.session_id, "unassigned")
    name = (names or {}).get(event.session_id) or team_service.short_id(event.session_id)
    style = (role_styles or {}).get(role) or _ROLE_STYLE.get(role, ROLE_STYLE_NONE)
    return role_icon(role), name, style


def same_author_run(before: TeamEvent | None, event: TeamEvent) -> bool:
    """Whether ``event``, shown right after ``before``, continues its run: one author (the same
    session, or the person for both) on one day. A line that does leaves its author out, which
    the run's first line names (the owner's feedback 2, B2: "anything that is repeated a lot can
    be hidden"); a new day names it again, as its time is dated then (:func:`clock`). ``None``,
    nothing shown before it: the first line of what a feed shows always names its author."""
    if before is None or before.session_id != event.session_id:
        return False
    return before.created_at.astimezone().date() == event.created_at.astimezone().date()


def author_cell(text: str, style: str, *, follows: bool) -> Text:
    """A feed line's author column: ``text`` in ``style``, or, on a line that continues its
    author's run (:func:`same_author_run`), as many blank cells, so its text stays in line with
    the run's first line."""
    return Text(" " * cell_len(text)) if follows else Text(text, style=style)


def _named(session_id: str, names: Mapping[str, str] | None) -> str:
    """``coder-auth (7188d074)``: a session's name with its short id, where a detail keeps the
    id reachable (#140)."""
    short = team_service.short_id(session_id)
    name = (names or {}).get(session_id)
    if name and name.endswith(f"({short})"):
        return name  # told apart by its short id already: said once (#140's nit, R13b)
    return f"{name} ({short})" if name else short


SWITCH_TAIL = re.compile(
    r"(?: — |; )`[^`]*\bfleet switch [^`]*` moves it"
    r"(?: again| by hand| to the account with the most headroom \(or wait for the reset\))?"
    r"(?: \(`before_limit = \"warn\"`\))?"
)
"""The ``fleet switch`` a stored usage-limit line names: ``limited``, ``before_limit`` and
``handover_failed`` (``services.hooks``, ``team._limited_text``)."""

RESUME_TAIL = re.compile(r"; `[^`]*\bfleet resume\b[^`]*` brings it back")
"""The ``fleet resume`` a stored ``agent_paused`` line names (``fleet.pause_agent``)."""

STORED_TAILS: dict[str, re.Pattern[str]] = {
    "limited": SWITCH_TAIL,
    team_service.BEFORE_LIMIT_KIND: SWITCH_TAIL,
    "handover_failed": SWITCH_TAIL,
    "agent_paused": RESUME_TAIL,
}
"""The stored lines that name a command, by kind, and the command's clause in each. Agents act
on it, so the stored text keeps it; asq's board leaves it out (:func:`shown_text`, R13 design
A.3)."""


def shown_text(event: TeamEvent) -> str:
    """``event``'s text as this board shows it: in asq, and ``board -w``, without the command
    its kind's line names (:data:`STORED_TAILS`), and rlx's own lines in rlx's words
    (``board_words.said_in_rlx``: a refusal a failed hand-over stored says where in rlx to act,
    never a command, #85 round 2); whole at a shell, where none of it is worked out (reviewer
    #5721, nit 5)."""
    if not prog.in_app():
        return event.text
    from aisquare.services import board_words

    tail = STORED_TAILS.get(event.kind)
    if tail is None and event.kind not in board_words.SAID_IN_RLX:
        return event.text
    cut = event.text if tail is None else tail.sub("", event.text)
    return board_words.said_in_rlx(event.kind, cut)


def shown_why(status: str, why: str) -> str:
    """``why``, the note that put a task in ``status`` (``team.stopped_because``: its board
    line's text after the title), as this board shows it: in asq, rlx's part in rlx's words, as
    that line is said (:func:`shown_text`; a brief correction's reopen without its "; read `asq
    brief show B1`", reviewer #5889), an author's reason whole; at a shell, whole, as ``task
    show`` prints it."""
    if not prog.in_app():
        return why
    from aisquare.services import board_words

    kind = team_service.STATUS_EVENT_KIND.get(status)
    return why if kind is None else board_words.said_in_rlx(kind, why)


def feed_line(
    event: TeamEvent,
    roles: dict[str, str],
    names: Mapping[str, str] | None = None,
    *,
    follows: bool = False,
    mark_style: str | None = None,
    quiet: bool = False,
    role_styles: Mapping[str, str] | None = None,
) -> Text:
    """One bot-style feed line: ``□ coder-auth 🤝 claimed: wire auth``, on one row (its text's
    lines joined, :func:`one_row`), its time dated when it is not today's (:func:`clock`);
    ``follows``, a line that continues its author's run, with the author left blank
    (:func:`author_cell`). ``mark_style``: the needs-you mark's ink, as the app's theme draws it
    (``cli.ui.theme.needs_you_style``, the board's select mode); none, :func:`state_chip`'s
    (the terminal's red, for the plain board). ``quiet``: silence mode (OA2), the words with no
    mark. ``role_styles``: :func:`_who`'s, the board's select mode passing its theme's inks."""
    emoji, name, style = _who(event, roles, names, role_styles=role_styles)
    verb_emoji, verb = _KIND_VERB.get(event.kind, ("•", event.kind))
    line = Text(no_wrap=True, overflow="ellipsis")
    line.append(f"{clock(event.created_at)} ", style="dim")
    line.append(author_cell(f"{emoji} {name} ", style, follows=follows))
    if verb_emoji == needs_model.MARK and quiet:
        line.append(f"{verb}: ", style="bold")  # silence mode (OA2): no mark
    else:
        if verb_emoji == needs_model.MARK:  # the needs-you dot in its colour, as the team block's
            line.append(verb_emoji, style=mark_style or state_chip("attention")[1])
            verb_emoji = ""
        line.append(f"{verb_emoji} {verb}: ", style="bold")
    line.append(one_row(shown_text(event)))
    if event.to_role:
        line.append(f" → {event.to_role}", style="italic yellow")
    return line


def _event_detail(
    event: TeamEvent,
    roles: dict[str, str],
    names: Mapping[str, str] | None = None,
    *,
    role_styles: Mapping[str, str] | None = None,
) -> Text:
    _, name, style = _who(event, roles, names, role_styles=role_styles)
    if event.session_id is not None:
        name = _named(event.session_id, names)  # the id, a detail away (#140)
    text = Text()
    text.append(f"{event.kind}", style="bold")
    text.append(f" by {name}", style=style)
    text.append(f" at {clock(event.created_at, seconds=True)} (seq {event.seq})\n", style="dim")
    text.append(shown_text(event))
    if event.task_id:
        text.append(f"\ntask: {event.task_id}", style="dim")
    if event.to_role:
        text.append(f"\naddressed to: {event.to_role}", style="yellow")
    return text


STOPPED_BECAUSE: dict[str, tuple[str, str]] = {
    "blocked": ("blocked because", "red"),
    "done": ("done", "green"),
    "todo": ("reopened because", "yellow"),
}
"""status → (how the detail introduces the note that put the task there, its style): the reason
``task block``, ``task done --note`` and ``task reopen`` left (``team.stopped_because``)."""


def _task_detail(
    task: TeamTask,
    statuses: dict[str, str],
    names: Mapping[str, str] | None = None,
    *,
    why: str | None = None,
    now: datetime | None = None,
) -> Text:
    """A task in full: its title, then ``#12 · doing · tsk_… · claimed by …`` — what the
    board's table leaves out (the number and an icon are all a row shows) — then ``why``, the
    note that put it in its status (B1 #3, :data:`STOPPED_BECAUSE`), as this board says it
    (:func:`shown_why`), then the rest. A claim's lease is said only while it is ahead of
    ``now`` (this moment unless given): a lapsed one bound nothing (BF9, the B3 audit's item 8).
    The task's key, its title's slug for an idempotent re-add, is ``task show``'s to print,
    not this reader's: here it only said the title again (BF9)."""
    text = Text()
    text.append(f"{task.title}\n", style="bold")
    if task.number is not None:
        text.append(f"#{task.number} · ", style="bold")
    text.append(task.status, style="bold")
    text.append(f" · {task.id}", style="dim")
    if task.claimed_by:
        text.append(f" · claimed by {_named(task.claimed_by, names)}")
        lease = task.claim_expires_at
        if lease is not None and lease > (now or datetime.now(UTC)):
            text.append(f" (lease until {clock(lease, now=now)})", style="dim")
    if task.role:
        text.append(f" · for {task.role}", style="dim")
    said = STOPPED_BECAUSE.get(task.status)
    if why and said is not None:
        lead, style = said
        text.append(f"\n{lead}: ", style=f"bold {style}")
        text.append(shown_why(task.status, why))
    if task.needs:
        waiting = set(unmet_needs(task, statuses))
        text.append("\nneeds: ")
        for index, need in enumerate(task.needs):
            if index:
                text.append(", ")
            done = need not in waiting
            text.append(f"{need[-8:]} {'✓' if done else '⧗'}", style="green" if done else "red")
    if task.detail:
        text.append(f"\n{task.detail}")
    return text


_SWITCHING_CHIP = ("⇄", "magenta dim")
"""``switching``'s mark: a session state the sidebar's fleet rows never take."""


def state_chip(state: str, styles: Mapping[str, str] | None = None) -> tuple[str, str]:
    """(chip, style) for a session's state: the sidebar's mark and colour for it
    (``cli.ui.sidebar.STATE_CHIP``) and the board's word (``team.STATE_WORDS``, the text
    board's too), so one state reads one way everywhere (B1 #13). A state neither knows is its
    bare word, dimmed. ``styles``, by state, overrides a colour: the board's, in its theme's
    ink for the needs-you mark (``cli.ui.theme.needs_you_style``)."""
    from aisquare.cli.ui.sidebar import STATE_CHIP

    word = team_service.STATE_WORDS.get(state)
    if word is None:
        return state, "dim"
    glyph, style = STATE_CHIP.get(state) or _SWITCHING_CHIP
    return f"{glyph} {word}", (styles or {}).get(state, style)


def _session_lines(
    sessions: list[TeamSession],
    labels: Mapping[int, str] | None = None,
    *,
    role_styles: Mapping[str, str] | None = None,
    switches: Mapping[str, str] | None = None,
    names: Mapping[str, str] | None = None,
    fleet: Sequence[FleetAgentStatus] = (),
    standing: Collection[str] = frozenset(),
    styles: Mapping[str, str] | None = None,
) -> Text:
    """The sessions block: who is here, in what state, on which account, how long ago — one row
    each, its focus last on it (B1 #12). Each by the name asq's left pane gives its agent
    (``names``, ``cli.board_names``, #140), with the icon that pane gives its role (#13).

    ``fleet``: the fleet rows the board last read, as the fleet derived them. A session stored
    ``attention`` shows the needs-you mark only while the needs model finds its row waiting
    (``needs.session_state``), so the mark here comes and goes with the lane's, the sidebar's
    and the bell's: a permission the person granted shows the state its pane moved on to
    (Claude Code fires no hook until the turn's Stop, RA2), and a session with no fleet row
    (started by hand, or the fleet not read) shows ``waiting``. ``styles``: each state's
    colour where the host has its own (:func:`state_chip`).

    A ``limited`` session is told the ``fleet switch`` that moves it, from ``switches``
    (``team_service.fleet_switches``): its own fleet row's project and label. Alone, the
    command switched the active project's agent (review of #259, round 21); named by the
    board's project, it was the hub's under ``AISQUARE_TEAM_HUB``, where no agent is (round
    22). A session with none shows the chip alone.

    A session quiet past 30 minutes is marked ``(stale)``, unless it is on standby
    (``standing``, the board read's ``team.standing_by``): then ``(on standby)``, and no red. One
    whose fleet row reads gone in ``fleet`` (``team.gone_in``: lost, exited, out of reach) is no
    standby, whatever mark outlived it.

    The account is named by ``labels`` (``services.claude_accounts.slot_labels``
    — the alias, as every other surface shows it; review of #205, third round).
    A caller on an event loop passes its own map, read off that loop — the
    board panel does, and a read here was a store open and a directory scan on
    the UI thread at every tick (fourth round). Without one, as ``watch``'s
    Rich loop calls it, they are read here: once per render, and only once
    several accounts are in play.

    ``role_styles``: the style each role's name is drawn in where the host has its own: the
    Board's, the theme's ink of the role (``cli.ui.theme.role_ink``, the Stream's colour of it,
    BF13). A role not in it, as ``watch``'s Rich loop draws every role, takes the terminal's
    colour of it (:data:`_ROLE_STYLE`).
    """
    text = Text(no_wrap=True, overflow="ellipsis")
    live = [s for s in sessions if s.ended_at is None]
    if not live:
        text.append("(nobody here yet)", style="dim")
        return text
    now = datetime.now(tz=live[0].last_seen_at.tzinfo)
    accounts = len({s.account for s in live if s.account})
    if labels is None:
        labels = accounts_service.slot_labels() if accounts > 1 else {}
    rows = {status.agent.session_id: status for status in fleet if status.agent.session_id}
    standing = frozenset(standing) - team_service.gone_in(fleet)
    for session in live:
        emoji = role_icon(session.role)
        style = (role_styles or {}).get(session.role) or _ROLE_STYLE.get(
            session.role, ROLE_STYLE_NONE
        )
        minutes = max(0, int((now - session.last_seen_at).total_seconds() // 60))
        name = (names or {}).get(session.id) or team_service.board_name(session)
        text.append(f"{emoji} {name}", style=style)
        state = needs_model.session_state(session.state, rows.get(session.id))
        chip, chip_style = state_chip(state, styles)
        text.append(f"  {chip}", style=chip_style)
        switch = (switches or {}).get(session.id) if session.state == "limited" else None
        if switch is not None and (said := prog.shell_advice(f" — `{switch}`")):
            text.append(said, style=chip_style)  # a shell's: asq and board -w leave it out
        if session.state == "limited" and session.limit_resets_at is not None:
            text.append(f" (resets {format_reset(session.limit_resets_at)})", style="magenta")
        label = team_service.account_label(session.account, labels)
        # Only meaningful once the board spans several accounts.
        if label and accounts > 1:
            text.append(f"  {label}", style="cyan dim")
        if session.model:
            text.append(f"  {session.model}", style="dim cyan")
            off = harness.model_mismatch(session.role, session.model, agent=session.agent)
            if off:
                # A model the owner chose for it is off no ladder (#16): asked only for a
                # session off its ladder, never on every tick.
                off = harness.model_mismatch(
                    session.role,
                    session.model,
                    agent=session.agent,
                    chosen=model_memory.chosen_models(session),
                )
            if off:
                text.append("  ⚠ off-ladder", style="bold yellow")
        text.append(f"  {minutes}m", style="dim")
        if not team_service.present(session, now, standing):
            text.append(f"  {team_service.STALE_MARK}", style="red dim")
        elif session.id in standing:
            text.append(f"  {team_service.STANDBY_MARK}", style="dim")
        if session.focus:
            text.append(f"  🎯 {one_row(session.focus)}", style="italic")
        text.append("\n")
    return text


def transcript_line_near(path: Path, when: datetime) -> int:
    """The 1-based line of a Claude Code transcript nearest ``when``.

    Transcript JSONL lines carry ISO ``"timestamp"`` fields; returns the first
    line at/after the moment (so opening there shows the surrounding turn),
    or the last line when the moment is past the end. Never raises.
    """
    import re

    pattern = re.compile(r'"timestamp"\s*:\s*"([^"]+)"')
    best = 1
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            for number, line in enumerate(handle, start=1):
                best = number
                match = pattern.search(line)
                if match is None:
                    continue
                try:
                    stamp = datetime.fromisoformat(match.group(1).replace("Z", "+00:00"))
                except ValueError:
                    continue
                if when.tzinfo is not None and stamp.tzinfo is not None and stamp >= when:
                    return number
    except OSError:
        return 1
    return best


def _transcript_command(path: Path, line: int) -> list[str]:
    """How to open a transcript at a line: $EDITOR when it takes +line, else less."""
    import os
    import shutil as _shutil

    editor = os.environ.get("EDITOR", "").strip()
    program = Path(editor.split()[0]).name if editor else ""
    if program in ("vi", "vim", "nvim", "nano", "micro", "hx", "emacs", "emacsclient"):
        return [*editor.split(), f"+{line}", str(path)]
    if program == "code":
        return [*editor.split(), "-g", f"{path}:{line}"]
    pager = _shutil.which("less") or "more"
    return [pager, f"+{line}", str(path)]


# --- the interactive TUI --------------------------------------------------------

_THEME_KEY = "board_theme"


def _load_saved_theme() -> str | None:
    """The autosaved board theme from ``state.json``, if any.

    The file has one reader (``core.state_file``): a missing, corrupt or
    non-object file is no theme, never an exception — ``.get`` on a list used to
    raise ``AttributeError`` from here, one line into the fleet UI's mount.
    """
    value = read_state().get(_THEME_KEY)
    return value if isinstance(value, str) else None


def action_open_transcript(app: App[Any], command: list[str]) -> str | None:
    """Run ``command`` — a viewer on a transcript file — with the TUI suspended.

    Returns the error text when the viewer could not be started, ``None`` when
    it ran; the caller decides how to show that. Never raises: a board must not
    die over a pager.

    The name is a spawn-seam key. ``core.spawn.SEAMS`` rules on
    ``cli/watch.py::action_open_transcript`` — the ``BoardApp`` method this was
    before the widgets moved to ``cli.ui.board`` — and the registry keys on
    ``<module>::<enclosing function>``, so the one line that starts a process
    kept its module and its name while the widget that calls it moved.
    """
    import subprocess

    try:
        with app.suspend():
            subprocess.call(command)
    except Exception as exc:  # never crash the board over a viewer
        return str(exc)
    return None


FLEET_WORKER = "board-w-fleet"
"""``board -w``'s read of its project's fleet rows, off the UI thread (``BoardApp._read_fleet``)."""

FLEET_UNREAD = (
    "Couldn't read the agents just now, so the needs-you lane leaves them out. "
    "It tries again at each refresh."
)
"""What ``board -w`` says, once, when a read of its fleet fails (``BoardPanel.fleet_unread``): a
quiet notice, no bell and no lane row of its own."""

FLEET_UNREAD_PLAIN = (
    f"couldn't read the agents just now, so no {needs_model.MARK} shows here; it tries again"
)
"""What ``board -w``'s plain frame (:func:`board_frame`) says while it cannot read its fleet."""
FLEET_UNREAD_QUIET = "couldn't read the agents just now; it tries again"
""":data:`FLEET_UNREAD_PLAIN` in silence mode (OA2), where no mark shows either way."""


def _build_app_class(interval: float, project: ProjectInfo | None = None) -> Any:
    """Build the Textual app class (a factory so tests can drive it headless).

    The board itself is ``cli.ui.board.BoardPanel``; this app adds what a
    standalone board needs around it — a footer, the theme picker with its
    autosave, screenshots — and resolves the project once so a tick never
    costs a ``git rev-parse`` (mutating ``os.environ`` to pin it would leak
    process-wide).
    """
    from textual.app import ComposeResult
    from textual.binding import Binding
    from textual.containers import Vertical
    from textual.screen import ModalScreen
    from textual.widgets import Footer, OptionList, Static
    from textual.widgets.option_list import Option
    from textual.worker import Worker, WorkerState

    from aisquare.cli.ui.autosave import Autosave
    from aisquare.cli.ui.board import BoardHelp, BoardPanel
    from aisquare.cli.ui.clipboard import ClipboardApp
    from aisquare.cli.ui.theme import (
        RLX_CSS,
        register_themes,
        restore_theme,
        theme_autosave,
        theme_variable_defaults,
    )

    class ThemePicker(ModalScreen[None]):
        """A theme browser that STAYS OPEN: every highlight applies (and
        autosaves) instantly; ``Esc`` is the explicit close."""

        CSS = """
        ThemePicker { align: center middle; }
        #themebox { width: 44; height: 70%; border: heavy $accent;
                    background: $surface; padding: 1; }
        #themehint { height: 2; color: $text-muted; }
        #themelist { height: 1fr; }
        """
        BINDINGS: ClassVar = [("escape", "close_picker", "close")]

        def compose(self) -> ComposeResult:
            with Vertical(id="themebox"):
                yield Static(
                    "browse themes — ↑/↓ or click applies instantly (autosaved) · Esc closes",
                    id="themehint",
                )
                yield OptionList(id="themelist")

        def on_mount(self) -> None:
            picker = self.query_one("#themelist", OptionList)
            current = self.app.theme
            for index, name in enumerate(sorted(self.app.available_themes)):
                picker.add_option(Option(name, id=name))
                if name == current:
                    picker.highlighted = index
            picker.focus()

        def on_option_list_option_highlighted(self, event: Any) -> None:
            if event.option is not None and event.option.id is not None:
                self.app.theme = event.option.id  # applied live; watcher autosaves

        def on_option_list_option_selected(self, event: Any) -> None:
            # Enter/click applies too — and the picker deliberately stays open.
            self.on_option_list_option_highlighted(event)

        def action_close_picker(self) -> None:
            self.dismiss(None)

    class BoardApp(ClipboardApp[None]):
        TITLE = "rlx board"
        CSS = RLX_CSS
        # The footer fits 90 columns with the board's own keys before these (B1 #9): the
        # screenshot is on the ? screen, and in the palette, not in the footer.
        BINDINGS: ClassVar = [
            ("q", "quit", "quit"),
            ("t", "pick_theme", "theme"),
            Binding("s", "screenshot", "screenshot", show=False),
            Binding("question_mark", "help", "help", key_display="?"),
        ]

        def __init__(self) -> None:
            super().__init__()
            register_themes(self)  # rlx: the fleet UI's default, and a pick it may have saved
            self._fleet_said_unread = False
            ui = settings_service.ui_settings()
            self.silenced = ui.silenced
            """Silence mode (OA2): ``[ui] bell`` off, as asq's bottom-bar toggle or App
            settings ▸ Display saved it. No bell, and no needs-you mark (``theme.silenced``).
            Read at start, and again with each fleet read: a toggle in asq reaches this board
            within a tick."""
            self.silence: Silence = ui.silence
            """How silent (``UiSettings.silence``): silence's critical-only choice (SM1) still
            hears a critical need, its bell and the lane's (``theme.silence_level``). Read as
            :attr:`silenced` is."""
            self._ringing_for_a_need = False
            """Set while :meth:`need_bell` rings, so :meth:`bell` lets it through silence's
            critical-only choice."""
            from aisquare.cli.ui import icons

            icons.draw_style(ui.icons)  # the person's set of marks (IC1), as asq draws them

        def bell(self) -> None:
            """The terminal bell, unless silence mode is on (OA2): every bell this app sounds,
            the board's own (:meth:`need_bell`) and Textual's, comes through here. Silence's
            critical-only choice (SM1) lets a need's through, which the board's bell rang for a
            kind it hears (``needs.heard_kinds``); Textual's own stay silent in it."""
            if not self.silenced or (self._ringing_for_a_need and self.silence != SILENCE_ALL):
                super().bell()

        def need_bell(self) -> None:
            """The bell for a need the board's bell heard (``needs.Bell``, given the kinds
            :attr:`silence` hears): :meth:`bell`, told it is a need's, so a critical need rings
            through silence's critical-only choice (SM1), and nothing rings through silence."""
            self._ringing_for_a_need = True
            try:
                self.bell()
            finally:
                self._ringing_for_a_need = False

        def get_theme_variable_defaults(self) -> dict[str, str]:
            return {**super().get_theme_variable_defaults(), **theme_variable_defaults(self)}

        @property
        def board(self) -> BoardPanel:
            """The one board this app hosts (what tests and actions reach for)."""
            return self.query_one(BoardPanel)

        def _board_shown(self) -> BoardPanel | None:
            """The board, while this app is up and shows it: ``None`` once the app has begun to
            quit (``q``, or a failure: its ``return_code`` is set) or its screen holds no board.
            The fleet read is a thread, and it can land then (BW1): ``run_test`` ends an app by
            pruning its screens while the app still handles what is queued, and a read that
            landed there asked :attr:`board` for a board that was gone (``NoMatches``)."""
            if self.return_code is not None:
                return None
            return next(iter(self.query(BoardPanel)), None)

        def compose(self) -> ComposeResult:
            shown: ProjectInfo | None = project
            if shown is None:
                try:
                    shown = team_service.resolve_project(None)
                except Exception:
                    shown = None
            # Standalone: no Manager tab to point at, and no left pane to select an agent in.
            yield BoardPanel(shown, interval=interval, id="board-panel", standalone=True)
            yield Footer()

        def on_mount(self) -> None:
            # The fleet UI's restore, so the two apps share one default as well as the pick.
            restore_theme(self)
            self._theme_autosave = theme_autosave(self)
            self._theme_restored = True

        def on_unmount(self) -> None:
            # Started first, joined against one deadline; what did not land is said
            # by ``_run_tui`` once the screen is gone.
            self.unsaved = Autosave.flush_all(self)

        def on_board_panel_refreshed(self, event: BoardPanel.Refreshed) -> None:
            self.title = f"rlx board — {event.project.root.name or event.project.id}"
            self._read_fleet(event.project)

        def _read_fleet(self, project: ProjectInfo) -> None:
            """The board's project's fleet rows, read after each of its ticks and handed to it
            (``BoardPanel.show_agents``), as asq's shell hands it the frame it read for the
            sidebar: the needs-you lane and the bell read the state the fleet DERIVES, never the
            stored session row (``services.needs``, RA2). What ``fleet ls`` reads
            (``fleet.list_agents``): the store's rows, one ``list-panes`` per tmux server, and a
            pane's screen only where the fleet reads one for its state; it ends a dead pane's row
            as ``fleet ls`` does. Off the UI thread, one at a time: a tick that finds the last
            read still running asks nothing, and the tick after it ends reads again.

            A read that fails is said once, quietly (:data:`FLEET_UNREAD`, a notice, no bell
            and no lane row), and the lane drops the agents it can no longer vouch for
            (``BoardPanel.fleet_unread``) rather than freeze on the last read's. Each tick
            reads again; once one succeeds, the next failure is said again."""
            from aisquare.services import fleet as fleet_service

            if any(w.group == FLEET_WORKER and not w.is_finished for w in self.workers):
                return
            self.run_worker(
                functools.partial(_fleet_and_silence, fleet_service.list_agents, project),
                name=FLEET_WORKER,
                group=FLEET_WORKER,
                thread=True,
                exit_on_error=False,
            )

        def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
            if event.worker.group != FLEET_WORKER:
                return
            board = self._board_shown()
            if board is None:  # quit before the read landed: nothing to show it on, nor say
                return
            if event.state is WorkerState.SUCCESS and isinstance(event.worker.result, tuple):
                self._fleet_said_unread = False
                rows, setting = event.worker.result
                if setting is not None:  # unreadable: as shown
                    bell, critical = setting
                    self.silence = silence_of(bell, critical)  # before the rows can ring (SM1)
                    if bell == self.silenced:  # turned on or off in asq, or in the file
                        self.silenced = not bell
                        board.show_silence()
                board.show_agents(rows)
            elif event.state is WorkerState.ERROR:
                _log.warning("board -w could not read the fleet (%r)", event.worker.error)
                board.fleet_unread()
                if not self._fleet_said_unread:
                    self._fleet_said_unread = True
                    self.notify(FLEET_UNREAD, timeout=8, markup=False)

        def action_pick_theme(self) -> None:
            self.push_screen(ThemePicker())

        def action_help(self) -> None:
            """``?``: the board's keys and what each task icon means."""
            self.push_screen(
                BoardHelp(
                    (
                        ("t", "themes (applied live, autosaved)"),
                        ("s", "save a screenshot of the board"),
                        ("q", "quit"),
                    ),
                    standalone=True,
                )
            )

        def action_change_theme(self) -> None:
            # The command palette's "Change theme" lands here — route it to
            # our stays-open picker instead of textual's pick-and-close one.
            self.action_pick_theme()

        def action_screenshot(self, filename: str | None = None, path: str | None = None) -> None:
            """Save an SVG of the board to ~/.rlx/screenshots (always local —
            textual's own palette screenshot 'delivers' and can fail in plain
            terminals)."""
            try:
                target = Path(path) if path else paths.screenshots_dir()
                target.mkdir(parents=True, exist_ok=True)
                name = filename or f"board-{datetime.now():%Y%m%d-%H%M%S}.svg"
                file = target / name
                file.write_text(self.export_screenshot(), encoding="utf-8")
                self.notify(str(file), title="screenshot saved", timeout=6)
            except Exception as exc:  # never crash the board over a screenshot
                self.notify(f"screenshot failed: {exc}", severity="error", timeout=8)

        def watch_theme(self, theme_name: str) -> None:
            # Fires on ANY theme change (our picker or the command palette):
            # every change is the save — debounced and off the event loop, a
            # refusal said once. Restored on the next launch.
            parent = getattr(super(), "watch_theme", None)
            if parent is not None:
                parent(theme_name)
            if getattr(self, "_theme_restored", False):
                self._theme_autosave.remember(theme_name)

    return BoardApp


def _fleet_and_silence(
    list_agents: Any, project: ProjectInfo
) -> tuple[list[FleetAgentStatus], settings_service.SilenceSetting | None]:
    """``board -w``'s fleet read (``fleet.list_agents``, passed in as the app reads it), and
    ``[ui] bell`` and ``[ui] critical_while_silenced`` now (OA2: bell off is silence mode; SM1:
    its critical-only choice; ``None`` when the file cannot be read, and the board keeps what
    it shows): one read of the config file a tick, off the UI thread, beside the fleet's
    (``settings.silence_setting``)."""
    rows = list_agents(project)
    return rows, settings_service.silence_setting()


def _run_tui(interval: float, project: ProjectInfo | None = None) -> None:
    from aisquare.core import no_fork

    app = _build_app_class(interval, project)()
    with no_fork.while_drawing():  # a fork on macOS can print a line over the board
        app.run()
    for line in getattr(app, "unsaved", ()):
        stderr_console().print(f"⚠ {line}", markup=False, highlight=False)


# --- the Rich fallback ------------------------------------------------------------


def board_frame(height: int, width: int, project: ProjectInfo | None = None) -> Text:
    """One fallback frame: header, sessions, open tasks, then as many recent
    events as the remaining terminal rows can hold — the captain's audit left out,
    as ``aisquare board`` leaves it out (``team.CAPTAIN_AUDIT_KINDS``).

    The sessions' needs-you mark is the needs model's, as on the Textual board: the frame reads
    its project's fleet rows as ``BoardApp._read_fleet`` does (``fleet.list_agents``), and a
    read that fails leaves every mark out and says so in a dim line (:data:`FLEET_UNREAD_PLAIN`).
    In silence mode (OA2, ``[ui] bell`` off, read each frame) no mark is drawn at all.
    """
    from aisquare.services import fleet as fleet_service

    quiet = settings_service.ui_settings().silenced

    # Paged (#44): the open tasks, the archive counted, and the sessions the frame shows.
    read = team_service.board_read(
        events=200,
        project=project,
        exclude_kinds=team_service.CAPTAIN_AUDIT_KINDS,
        closed=False,
        sessions=(),
    )
    project, sessions, tasks, events, switches = read[:5]
    names = board_names.board_names(sessions, read.fleet_labels, cells=board_names.BOARD_NAME_CELLS)
    text = Text(no_wrap=True, overflow="ellipsis")
    text.append(
        f"rlx board — {project.root.name or project.id} — {datetime.now():%H:%M:%S}\n",
        style="bold",
    )
    live_sessions = [s for s in sessions if s.ended_at is None]
    text.append("sessions\n", style="bold cyan")
    fleet: list[FleetAgentStatus] = []
    unread = False
    if live_sessions:
        try:
            fleet = fleet_service.list_agents(project)
        except Exception as exc:  # the frame still draws: its bells left out, and said
            _log.warning("board -w could not read the fleet (%r)", exc)
            unread = True
        drawn = needs_model.drawn(fleet, silenced=quiet)
        text.append(
            _session_lines(
                sessions, switches=switches, names=names, fleet=drawn, standing=read.standing
            )
        )
        if unread:
            said = FLEET_UNREAD_QUIET if quiet else FLEET_UNREAD_PLAIN
            text.append(f"  {said}\n", style="dim")
    else:
        text.append("  (none live)\n", style="dim")
    statuses = read.statuses
    open_tasks = [t for t in tasks if t.status in ("todo", "doing", "review", "blocked")]
    done = read.closed.get("done", 0)
    text.append(f"tasks — {len(open_tasks)} open · {done} done\n", style="bold cyan")
    for task in open_tasks[:10]:
        holder = task.claimed_by
        claim = f" @{names.get(holder) or team_service.short_id(holder)}" if holder else ""
        marker = "⧗" if unmet_needs(task, statuses) else ""
        text.append(f"  {task.id[-8:]} [{task.status}{marker}{claim}] {task.title}\n")
    if len(open_tasks) > 10:
        text.append(f"  … {len(open_tasks) - 10} more\n", style="dim")
    used = 3 + max(len(live_sessions), 1) + unread + min(len(open_tasks), 10) + 2
    room = max(3, height - used - 1)
    text.append("updates (newest last)\n", style="bold cyan")
    roles = {s.id: s.role for s in sessions}
    before: TeamEvent | None = None  # the frame's first line names its author (B2)
    for event in events[-room:]:
        follows = same_author_run(before, event)
        text.append(feed_line(event, roles, names, follows=follows, quiet=quiet))
        text.append("\n")
        before = event
    return text


def _run_fallback(interval: float, project: ProjectInfo | None = None) -> None:
    from rich.live import Live

    console = stdout_console()
    try:
        with Live(console=console, screen=True, auto_refresh=False) as live:
            while True:
                frame = board_frame(console.size.height, console.size.width, project)
                live.update(frame, refresh=True)
                time.sleep(interval)
    except KeyboardInterrupt:
        return


def run_watch(interval: float, project: ProjectInfo | None = None) -> None:
    """The board watch entry point: interactive TUI, or Rich fallback; ``project``'s board,
    or the one for the working directory. Either draws the person's set of marks (``[ui]
    icons``, IC1), applied here as it starts."""
    from aisquare.cli.ui import icons

    icons.use_configured()
    try:
        import textual  # noqa: F401
    except ImportError:
        stderr_console().print(
            "tip: pip install 'aisquare-cli[tui]' for the interactive board "
            "(clickable tasks/feed, scrolling, detail bar)"
        )
        _run_fallback(interval, project)
        return
    _run_tui(interval, project)
