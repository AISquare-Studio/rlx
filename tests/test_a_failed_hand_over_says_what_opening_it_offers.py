"""RA11 and RA16: a failed hand-over's own sidebar row shows it, and its lane row promises only
what opening it offers.

RA11: a limited agent whose automatic hand-over failed with no reset to resume at (#104) puts
the needs-you mark (``needs.MARK``) on its project card, but its own row in the sidebar drew the
limited mark, as a merely limited one does. Its row now draws the lane's mark for that need
(``icons.NOT_MOVED_ICON``; OA3 keeps it for the lane's failed hand-over and draws only
``attention``'s as the dot), and the card's limited count counts the rows that draw it. Nothing new
rings: a failed hand-over has never sounded the bell (``needs.RINGS``).

RA16: its lane row said "open it to move it", but asq's agent view offers *Move* only when
another account of that agent can take it (``views.agent.move_offer``). Now the row says what
opening it offers, read off the fleet's row (``FleetAgentStatus.handover_no_room``,
``handover_room_at``: ``claude_accounts.move_room``): *Move*; the time *Move* is offered, which
the view says; or that no account can take it, which the view says, and what would. Each case
is read here on both sides, the lane's words and the view's offer, through the fleet's real
listing and the view's real *Move* offer over one scratch home's accounts.
"""

from __future__ import annotations

import gc
import weakref
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from rich.cells import cell_len
from textual.pilot import Pilot
from textual.widgets import Button, Static

from aisquare.cli.ui import board, icons
from aisquare.cli.ui.agent_menu import agent_menu_options
from aisquare.cli.ui.board_parts import LABEL_MIN, LaneRow
from aisquare.cli.ui.sidebar import CardChips
from aisquare.cli.ui.views.agent import MOVE, WAIT, AgentView
from aisquare.core import claude_accounts as accounts_core
from aisquare.core import tmux as tmux_core
from aisquare.core.claude_accounts import format_reset
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, FleetAgentStatus, ProjectInfo, TeamSession
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import fleet as fleet_service
from aisquare.services import needs as needs_model
from aisquare.services import settings as settings_service
from aisquare.services import team as team_service
from tests.test_codex_accounts import _codex_slot
from tests.test_the_bell_says_what_needs_you import ERRORED, _alphas_board, _line
from tests.test_ui_shell import (
    Script,
    card_for,
    composited,
    composited_text,
    drive,
    fleet_app,
    refreshed,
    row_for,
    seed,
    settle,
    shown,
    status,
)
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script
from tests.test_ui_tick_budget import TMUX_ONLY
from tests.test_ui_tick_budget import Panes as FakeServer
from tests.test_ui_unmount_agent_views import (
    coder,
    holders,
    leave_for,
    mounted,
    open_agent,
    stop_seen,
    two_projects,
)
from tests.test_usage_aware_accounts import _payload, _slot, _Usage
from tests.ui_workers import watch_until

#: Re-exported so pytest collects them here (the guard is autouse there, and here).
no_real_tmux = _no_real_tmux
script = _script

CODER_1 = "agt_coder_1"
"""The failed hand-over's row in the real listing (:func:`failed_fleet`)."""

ROOM = "room"
LIMIT = "a limit"
NONE = "no account"
CASES = [ROOM, LIMIT, NONE]
"""RA16's three cases: (a) another account can take it, (b) every other one is at a limit it
named, (c) it has no other account enabled and signed in."""


# --- the words, and what moves them -------------------------------------------------------------

AT = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
"""A time for the words read alone: the lane's and the view's distances are measured from it."""


def test_each_case_says_what_opening_it_offers_and_its_short_form_ends_at_the_action() -> None:
    """(a) the move rc promised; (b) when it can be moved, after the action; (c) why not, by
    opening it. A limit that has lifted is room again. The short form (``short_said``) of each
    ends at ``: open it``, which the lane draws at 70 and 80 columns."""
    said = needs_model.handover_said
    room = said("coder-1", no_room=False, room_at=None, now=AT)
    later = said("coder-1", no_room=True, room_at=AT + timedelta(hours=3, minutes=10), now=AT)
    none = said("coder-1", no_room=True, room_at=None, now=AT)

    assert room == "coder-1 couldn't be moved: open it to move it"
    assert later == "coder-1 can't be moved: open it in 3h 10m"
    assert none == "coder-1 can't be moved: open it to see why"
    assert [needs_model.short_said(words) for words in (room, later, none)] == [
        "coder-1 couldn't be moved: open it",
        "coder-1 can't be moved: open it",
        "coder-1 can't be moved: open it",
    ]
    assert said("coder-1", no_room=True, room_at=AT, now=AT) == room, "lifted: room again"
    assert said("coder-1", no_room=False, room_at=AT + timedelta(hours=1), now=AT) == room


def test_the_view_says_why_there_is_no_move_and_what_happens_next() -> None:
    """The view's line, read off the same row as the lane's words (``no_room_words``): when
    another account is free again and *Move* shows; or that none can take it, that it waits
    at its limit, and what would offer *Move*, naming no command (R13). None for a row whose
    hand-over did not fail, or that another account can take, or once the limit lifted."""
    from aisquare.cli.ui.views.agent import NO_ROOM, no_room_words

    row = status("prj_alpha", "coder-1", "coder", "limited")
    failed = row.model_copy(update={"handover_failed": True, "handover_no_room": True})
    soon = AT + timedelta(hours=3, minutes=10)

    yet = no_room_words(failed.model_copy(update={"handover_room_at": soon}), now=AT)
    assert yet == (
        f"No other account can take it yet: one is free {format_reset(soon, now=AT)}, "
        "and Move shows here then."
    )
    assert no_room_words(failed, now=AT) == NO_ROOM
    assert "Accounts page" in NO_ROOM and "waits at its limit" in NO_ROOM
    assert "`" not in NO_ROOM and "aisquare" not in NO_ROOM and "rlx " not in NO_ROOM
    assert no_room_words(failed.model_copy(update={"handover_room_at": AT}), now=AT) is None
    assert no_room_words(row.model_copy(update={"handover_no_room": True}), now=AT) is None
    assert no_room_words(failed.model_copy(update={"handover_no_room": False}), now=AT) is None


@pytest.fixture
def usage(fake_home: Path, monkeypatch: pytest.MonkeyPatch) -> _Usage:
    """The usage endpoint, scripted: the agent's account (slot 2) full, ``personal`` (slot 3)
    20% used. Its calls are recorded."""
    fetch = _Usage({"tok-work": _payload(100), "tok-personal": _payload(20)})
    monkeypatch.setattr(accounts_service, "http_get", fetch)
    return fetch


def _accounts(case: str) -> datetime | None:
    """The accounts of ``case``: the agent's own (slot 2, ``work``), and for (a) and (b)
    ``personal`` (slot 3), at a limit it named for (b), lifting three hours from now by the
    real clock (the lane's and the view's); that limit's end."""
    assert _slot("work@example.com", "tok-work").slot == 2
    if case == NONE:
        return None
    assert _slot("personal@example.com", "tok-personal").slot == 3
    if case == ROOM:
        return None
    until = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=3)
    accounts_service.remember_limit(3, "session", until)
    return until


def test_move_room_reads_no_usage_and_counts_only_an_account_a_move_could_take(
    usage: _Usage,
) -> None:
    """``move_room``: open with another account enabled and signed in at no limit; shut till
    the soonest end of the limits that shut them; shut with no time when there is none, or
    when the others are disabled or signed out. No usage is read: a move by hand takes the
    least-bad account whatever it reads."""
    room = accounts_service.move_room
    _accounts(NONE)
    assert room(2) == accounts_service.MoveRoom(False, None)
    personal = _slot("personal@example.com", "tok-personal")
    assert room(2) == accounts_service.MoveRoom(True)
    assert room(3) == accounts_service.MoveRoom(True), "the one it leaves is never counted"
    first = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=2)
    accounts_service.remember_limit(personal.slot, "session", first)
    accounts_service.remember_limit(personal.slot, "weekly", first + timedelta(days=1))
    assert room(2) == accounts_service.MoveRoom(False, first + timedelta(days=1)), "both lift"
    third = _slot("third@example.com", "tok-third")
    accounts_service.remember_limit(third.slot, "session", first)
    assert room(2) == accounts_service.MoveRoom(False, first), "the first account free"
    accounts_service.remember_limit(third.slot, "opus", first + timedelta(days=2))
    assert room(2, family="sonnet") == accounts_service.MoveRoom(False, first), "not its family"
    assert room(2, family="opus").at == first + timedelta(days=1), "its family's limit counts"
    accounts_service.set_disabled(str(third.slot), True)
    assert room(2) == accounts_service.MoveRoom(False, first + timedelta(days=1))
    accounts_service.set_disabled(str(personal.slot), True)
    assert room(2) == accounts_service.MoveRoom(False, None), "disabled: no account at all"
    assert usage.calls == [], usage.calls


def test_move_room_counts_only_the_agent_s_own_accounts(usage: _Usage) -> None:
    """Review of #787, m2: a Claude agent on slot 2 with a Codex account signed in beside it
    has no account to move to, as the pick has none: a move takes an agent to an account of
    its own agent. The same Codex account is room for a Codex agent. The view's pick leaves
    out what the lane does not count (``kept_from_a_move``): the account it leaves, and its
    agent's accounts that are disabled or not signed in, never another agent's."""
    _accounts(NONE)
    codex = _codex_slot("me@codex.example")
    assert codex.slot == 3 and codex.agent == "codex"

    assert accounts_service.move_room(2) == accounts_service.MoveRoom(False, None)
    assert accounts_service.move_room(2, agent="codex") == accounts_service.MoveRoom(True)
    kept = accounts_service.kept_from_a_move(2)
    assert 2 in kept and codex.slot not in kept, kept
    never = accounts_core.create_account()  # a Claude slot nobody signed in to
    assert accounts_service.kept_from_a_move(2) == kept | {never.slot}
    assert accounts_service.kept_from_a_move(2, agent="codex") == {2}
    assert usage.calls == [], usage.calls


# --- RA11: the row draws 🚫, the card agrees, nothing new rings -----------------------------------


def _rows(app: Any, rows: list[FleetAgentStatus]) -> dict[str, str]:
    return {row.agent.label: composited(row_for(app, row.agent.id)) for row in rows}


def _chips(app: Any) -> list[str]:
    return shown(card_for(app, "prj_alpha").query_one(CardChips)).split()


def _count(chips: list[str], mark: str) -> int:
    return next((int(chip.removeprefix(mark)) for chip in chips if chip.startswith(mark)), 0)


def test_a_failed_hand_overs_row_draws_its_mark_the_card_agrees_and_nothing_new_rings(
    tmp_path: Path, script: Script
) -> None:
    """Through asq's sidebar: ``coder-1`` and ``coder-2`` at their limits, each row ⏳. Then
    ``coder-1``'s hand-over fails: its row draws 🚫 and no ⏳, ``coder-2``'s keeps ⏳, and the
    card shows what the rows draw: the needs-you mark for ``coder-1``, ⏳1 for ``coder-2``. The
    bell does not ring for it, as it never has; a prompt that waits on the person after it
    rings once, as always (the spy is live)."""
    seed(tmp_path, ("prj_alpha", "alpha", None))
    manager = status("prj_alpha", "manager", "manager", "working")
    coder_1 = status("prj_alpha", "coder-1", "coder", "limited", minute=1)
    coder_2 = status("prj_alpha", "coder-2", "coder", "limited", minute=2)
    script["prj_alpha"] = [manager, coder_1, coder_2]
    failed = coder_1.model_copy(update={"handover_failed": True})
    rows = [coder_1, coder_2]

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        bells: list[str] = []
        app.bell = lambda: bells.append("rung")  # type: ignore[method-assign]
        seen: dict[str, Any] = {"before": _rows(app, rows), "chips before": _chips(app)}
        script["prj_alpha"] = [manager, failed, coder_2]
        await refreshed(app)
        await settle(app)
        seen |= {"after": _rows(app, rows), "chips": _chips(app), "rung": list(bells)}
        script["prj_alpha"] = [manager, failed, coder_2.model_copy(update={"state": "attention"})]
        await refreshed(app)
        await settle(app)
        seen["rung after a prompt"] = list(bells)
        return seen

    seen = drive(go)
    assert all(
        f"{icons.LIMITED_ICON}" in row and f"{icons.NOT_MOVED_ICON}" not in row
        for row in seen["before"].values()
    ), seen["before"]
    assert seen["chips before"] == ["3", "·", f"{icons.LIMITED_ICON}2"], seen["chips before"]
    after = seen["after"]
    assert (
        dict((kind, glyph) for kind, glyph, _one, _many in board.NEEDS_YOU)[needs_model.HANDOVER]
        == icons.NOT_MOVED_ICON
    ), "the row's mark is the lane's"
    assert (
        f"{icons.NOT_MOVED_ICON}" in after["coder-1"]
        and f"{icons.LIMITED_ICON}" not in after["coder-1"]
    ), after
    assert (
        f"{icons.LIMITED_ICON}" in after["coder-2"]
        and f"{icons.NOT_MOVED_ICON}" not in after["coder-2"]
    ), f"merely limited: {icons.LIMITED_ICON}"
    assert seen["chips"] == ["3", "·", needs_model.MARK, "·", f"{icons.LIMITED_ICON}1"], seen[
        "chips"
    ]
    drawn = after.values()
    assert _count(seen["chips"], f"{icons.LIMITED_ICON}") == sum(
        f"{icons.LIMITED_ICON}" in row for row in drawn
    )
    marked = any(icons.NOT_MOVED_ICON in row or needs_model.MARK in row for row in drawn)
    assert (needs_model.MARK in seen["chips"]) is marked, (seen["chips"], drawn)
    assert seen["rung"] == [], "a failed hand-over has never sounded the bell"
    assert seen["rung after a prompt"] == ["rung"], seen["rung after a prompt"]


# --- RA16: the lane's words and what the view offers, both sides --------------------------------


FRESH = 10
STALE = 45
"""Minutes since ``coder-1``'s last hook (:func:`failed_fleet`): within the board's stale mark
(``team._STALE_AFTER``), where a failed hand-over with no reset reads ``limited``, and past it,
where it reads what tmux says, still flagged and drawn 🚫 (review of #787, M1). Such a row
stands for hours, so this is how it reads after its first half hour."""


@pytest.fixture
def failed_fleet(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    usage: _Usage,
    request: pytest.FixtureRequest,
) -> Iterator[ProjectInfo]:
    """Alpha's ``coder-1`` on account 2 at its usage limit, in the store and on a fake tmux
    server: its hand-over failed and its limit named no reset (its last line), so the fleet's
    own listing flags it. ``coder-2``, on account 2 too, waits for a known reset. Their last
    hooks were :data:`FRESH` minutes ago, or ``request.param``'s."""
    quiet: int = getattr(request, "param", FRESH)
    assert timedelta(minutes=FRESH) < team_service._STALE_AFTER < timedelta(minutes=STALE)
    monkeypatch.setattr(tmux_core, "_tmux", FakeServer())
    server = tmux_core._tmux
    assert isinstance(server, FakeServer)
    (alpha,) = seed(tmp_path, ("prj_alpha", "alpha", "amber-otter"))
    alpha.root.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC).replace(microsecond=0)
    with store_session() as store:
        for n, resets in ((1, None), (2, now + timedelta(hours=2))):
            sid = f"ses_coder_{n}"
            store.upsert_session(
                TeamSession(
                    id=sid, project_id=alpha.id, role="coder", label=f"coder-{n}",
                    started_at=now - timedelta(minutes=quiet + 30),
                    last_seen_at=now - timedelta(minutes=quiet), state="limited",
                    limit_resets_at=resets,
                )
            )  # fmt: skip
            store.upsert_fleet_agent(
                FleetAgent(
                    id=f"agt_coder_{n}", project_id=alpha.id, label=f"coder-{n}", role="coder",
                    pane_id=f"%{n}", session_id=sid, cwd=alpha.root,
                    created_at=now - timedelta(minutes=quiet + 30), account_slot=2,
                )
            )  # fmt: skip
            server.add(fleet_service.session_name("amber-otter"), f"%{n}")
            _line(store, sid, "limited", f"coder-{n} hit its usage limit", quiet, now)
        _line(store, "ses_coder_1", "handover_failed", ERRORED, quiet - 1, now)
    fleet_service.take_census()  # each row's launch record, as a machine's first read makes it
    yield alpha


def _offered(view: AgentView) -> tuple[list[str], str | None]:
    """What the open agent view offers under its header: the buttons of its offer bar, as
    drawn, and its line where *Move* would be (none on rc, which has no such line)."""
    bar = view.query_one("#agent-offer")
    buttons = [str(button.label) for button in bar.query(Button) if button.display]
    lines = [line for line in view.query("#agent-room").results(Static) if line.display]
    return (buttons if bar.display else []), (shown(lines[0]) if lines else None)


@TMUX_ONLY
@pytest.mark.parametrize("failed_fleet", [FRESH, STALE], ids=["fresh", "stale"], indirect=True)
@pytest.mark.parametrize("case", CASES)
def test_the_lane_row_says_what_opening_the_agent_offers(
    failed_fleet: ProjectInfo, case: str, request: pytest.FixtureRequest
) -> None:
    """(a) another account can take ``coder-1``: its lane row says "open it to move it", and
    its view, opened by the row's key, offers *Move* to it. (b) the only other one is at a
    limit it named: the row says when to open it, the view offers no *Move* and says when it
    shows. (c) no other account: the row says to open it to see why, and the view says why,
    and what would offer *Move*. Read through the fleet's real listing and the view's real
    offer. In each, ``coder-1``'s sidebar row draws 🚫 and ``coder-2``'s ⏳. The same once its
    last hook is past the stale mark (:data:`STALE`), where its row reads ``waiting``."""
    until = _accounts(case)
    stale = request.node.callspec.params["failed_fleet"] == STALE

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        panel = await _alphas_board(pilot)
        seen: dict[str, Any] = {
            "lane": [shown(row) for row in panel.query(LaneRow) if row.display],
            "rows": {
                label: composited(row_for(app, f"agt_{label.replace('-', '_')}"))
                for label in ("coder-1", "coder-2")
            },
        }
        await pilot.press("1")
        await settle(app)
        view = app.current_view()
        assert isinstance(view, AgentView), view
        seen["opened"] = view.status.agent.id
        seen["state"] = view.status.state
        seen["move"], seen["line"] = _offered(view)
        seen["now"] = datetime.now(UTC)
        return seen

    seen = drive(go)
    assert seen["opened"] == CODER_1
    assert (seen["state"] == "limited") is not stale, seen["state"]
    (row,) = seen["lane"]
    words = row.removeprefix(f"1  {icons.NOT_MOVED_ICON} ")
    if case == ROOM:
        assert words == "coder-1 couldn't be moved: open it to move it", row
        assert seen["move"] == ["Move to personal@example.com (80% left)", "Wait"], seen
        assert seen["line"] is None, seen
    elif case == LIMIT:
        assert seen["move"] == [], "no account to offer: no Move, and no Wait"
        assert until is not None
        assert words.startswith("coder-1 can't be moved: open it in "), row
        assert until - seen["now"] > timedelta(hours=2, minutes=50)
        assert words.removeprefix("coder-1 can't be moved: open it in ")[0].isdigit(), row
        assert seen["line"] is not None
        assert seen["line"].startswith("No other account can take it yet: one is free in "), seen
        assert seen["line"].endswith(", and Move shows here then."), seen
    else:
        assert seen["move"] == [], "no account to offer: no Move, and no Wait"
        assert words == "coder-1 can't be moved: open it to see why", row
        from aisquare.cli.ui.views.agent import NO_ROOM  # here, so rc's words fail first

        assert seen["line"] == NO_ROOM, seen
    assert (
        f"{icons.NOT_MOVED_ICON}" in seen["rows"]["coder-1"]
        and f"{icons.LIMITED_ICON}" in seen["rows"]["coder-2"]
    ), seen["rows"]


def test_the_agent_menu_offers_move_where_the_view_does() -> None:
    """The row's menu lists the header's actions (``agent_menu_options``): *Move* and *Wait*
    for a failed hand-over however its state reads, as the view offers them (review of #787,
    M1), and none for an agent that only waits."""
    waits = status("prj_alpha", "coder-1", "coder", "waiting")
    failed = waits.model_copy(update={"handover_failed": True})

    def ids(row: FleetAgentStatus) -> list[str | None]:
        options = agent_menu_options(row, pausable=True, rename_refusal=None)
        return [option.id for option in options]

    assert ids(failed)[:2] == [MOVE, WAIT], ids(failed)
    assert MOVE not in ids(waits) and WAIT not in ids(waits), ids(waits)


SIGNED_OUT = {
    "default-never-signed-in": ("default", False),
    "default-logged-out": ("default", True),
    "binding-never-signed-in": ("binding", False),
}
"""Review of #787, m1: account 3, the project's default or the role's binding, is not signed
in: made and never signed in, or signed in and its login removed since."""


@TMUX_ONLY
@pytest.mark.parametrize("beside", [False, True], ids=["alone", "beside-a-free-one"])
@pytest.mark.parametrize("how", list(SIGNED_OUT))
def test_a_default_or_binding_the_lane_does_not_count_is_not_what_the_view_offers(
    failed_fleet: ProjectInfo, how: str, beside: bool
) -> None:
    """The lane counts only an account enabled and signed in (``move_room``); the view's pick
    fell back to the project default or the role binding when no usage could be read, and
    offered *Move* to a signed-out account the lane did not count. Now it leaves those out as
    the lane does: alone, both say no account can take ``coder-1``; beside a signed-in account
    (whose usage cannot be read either), both say *Move*, to that one. That second case is a
    control, green before the fix too: leaving the signed-out account out of the pick never
    hides a *Move* the lane promises."""
    _accounts(NONE)
    rung, logged_in = SIGNED_OUT[how]
    if logged_in:
        third = _slot("personal@example.com", "tok-personal")
        accounts_core.credentials_path(third).unlink()
    else:
        third = accounts_core.create_account()
    assert third.slot == 3
    if beside:
        assert _slot("free@example.com", "tok-unread").slot == 4  # its usage answers 401
    if rung == "default":
        accounts_service.set_default("3", project=failed_fleet)
    else:
        settings_service.bind_role("coder", account="3")

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        panel = await _alphas_board(pilot)
        seen: dict[str, Any] = {"lane": [shown(row) for row in panel.query(LaneRow) if row.display]}
        await pilot.press("1")
        await settle(app)
        view = app.current_view()
        assert isinstance(view, AgentView), view
        seen["move"], seen["line"] = _offered(view)
        return seen

    seen = drive(go)
    (row,) = seen["lane"]
    words = row.removeprefix(f"1  {icons.NOT_MOVED_ICON} ")
    if beside:
        assert words == "coder-1 couldn't be moved: open it to move it", row
        assert seen["move"] == ["Move to free@example.com", "Wait"], seen
        assert seen["line"] is None, seen
    else:
        from aisquare.cli.ui.views.agent import NO_ROOM

        assert words == "coder-1 can't be moved: open it to see why", row
        assert seen["move"] == [], seen
        assert seen["line"] == NO_ROOM, seen


def test_a_room_that_cannot_be_read_promises_no_move(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #787, n4: where the accounts cannot be read at all (``move_room`` raises),
    the row promises no *Move*, as for a registry that cannot be listed, since the view's pick
    reads the same and may offer none. Before, it promised the move."""

    def unreadable(*_args: Any, **_kwargs: Any) -> accounts_service.MoveRoom:
        raise OSError("the accounts folder could not be read")

    monkeypatch.setattr(accounts_service, "move_room", unreadable)
    row = status("prj_alpha", "coder-1", "coder", "limited")

    flagged = fleet_service._with_handover_failed(row)

    assert flagged.handover_failed and flagged.handover_no_room, flagged
    assert flagged.handover_room_at is None
    said = needs_model.handover_said(
        "coder-1", no_room=flagged.handover_no_room, room_at=flagged.handover_room_at, now=AT
    )
    assert said == "coder-1 can't be moved: open it to see why"


# --- the short form keeps the action whole ------------------------------------------------------

WORDS = {
    ROOM: " couldn't be moved: open it to move it",
    LIMIT: " can't be moved: open it in 12h 0",  # 05m, or 04m on a runner slower than 40 s
    NONE: " can't be moved: open it to see why",
}
"""What each case's row says after the agent's name, as the short form's test scripts it."""
WHOLE_AT_80 = {LIMIT, NONE}
"""The cases whose words the lane says whole at 80 columns (47 cells), the name cut in its
middle; (a)'s are a cell too long for even a name of ``LABEL_MIN`` cells, and say their short
form. At 70 columns (38 cells) each says its short form."""
LONG = "coder-amber-otter-wisp-2"
"""A label of 24 characters, which the lane cuts in its middle."""
TEN = "coder-1234"
"""A label of 10 characters, which the lane draws whole at 100 columns."""


def _cut_to(drawn: str, label: str, rests: tuple[str, ...]) -> str:
    """Which of ``rests`` the drawn row says after ``label``, whole or cut in its middle (an
    ellipsis inside it, never under ``LABEL_MIN`` cells): the rest is whole, and nothing follows
    it, the key's words being the lane's heading's to say (BF8). Fails otherwise."""
    head = f"1  {icons.NOT_MOVED_ICON} "
    assert drawn.startswith(head), drawn
    body = drawn.removeprefix(head).rstrip()
    for rest in sorted(rests, key=len, reverse=True):
        at = body.find(rest)
        if at < 0:
            continue
        name, tail = body[:at], body[at + len(rest) :]
        assert name == label or ("…" in name and cell_len(name) >= LABEL_MIN), (drawn, name)
        assert tail == "", drawn
        return rest
    raise AssertionError(f"no whole rest of {rests} in {drawn!r}")


@pytest.mark.parametrize(
    ("size", "label"),
    [((70, 24), LONG), ((80, 24), LONG), ((100, 30), TEN)],
    ids=["70x24", "80x24", "100x30"],
)
@pytest.mark.parametrize("case", CASES)
def test_the_short_form_keeps_the_action_whole(
    tmp_path: Path, script: Script, size: tuple[int, int], label: str, case: str
) -> None:
    """asq at 70 and 80 columns, its sidebar shown, gives the lane 38 and 47 cells: a row of a
    24-character name says its words or their short form, the action ``: open it`` whole,
    the name cut in its middle. At 100 columns, a 10-character name's row is whole, for each
    case (a distance of the longest, ``in 12h 05m``, for (b)). A row's key words are the
    heading's to say, once (BF8)."""
    seed(tmp_path, ("prj_alpha", "alpha", None))
    soonest = datetime.now(UTC) + timedelta(hours=12, minutes=5, seconds=40)
    rooms: dict[str, dict[str, Any]] = {
        ROOM: {"handover_no_room": False},
        LIMIT: {"handover_no_room": True, "handover_room_at": soonest},
        NONE: {"handover_no_room": True},
    }
    room = rooms[case]
    coder = status("prj_alpha", label, "coder", "limited", minute=1).model_copy(
        update={"handover_failed": True, **room}
    )
    script["prj_alpha"] = [status("prj_alpha", "manager", "manager", "working"), coder]

    async def go(pilot: Pilot[None]) -> tuple[str, int, list[str]]:
        app = fleet_app(pilot)
        panel = await _alphas_board(pilot)
        (row,) = [row for row in panel.query(LaneRow) if row.display]
        return composited_text(app, row), row.region.width, list(panel.needs.said.values())

    drawn, width, (said,) = drive(go, size=size)
    whole = said.removeprefix(label)
    assert whole.startswith(WORDS[case]) and (case == LIMIT or whole == WORDS[case]), said
    short = needs_model.short_said(said).removeprefix(label)
    assert short.endswith(needs_model.ACTION), short
    rest = _cut_to(drawn, label, (whole, short))
    assert cell_len(drawn.rstrip()) <= width, (drawn, width)
    if size == (100, 30):
        assert drawn.rstrip() == f"1  {icons.NOT_MOVED_ICON} {said}", drawn
    elif size == (80, 24) and case in WHOLE_AT_80:
        assert rest == whole, drawn
    else:
        assert rest == short, drawn


def test_the_line_s_timer_runs_while_it_says_when_and_a_removed_view_is_freed(
    tmp_path: Path, script: Script
) -> None:
    """The view's line in case (b) is redrawn by a timer, its distance with it: started with the
    line, stopped as the line goes (the limit lifted: a row another account can take), and as
    the view goes. A view of a working agent starts none. A removed view of case (b) is freed,
    as ``test_ui_unmount_agent_views`` asks of every view: its timer does not keep it."""
    soon = datetime.now(UTC) + timedelta(hours=3)
    failed = coder(0, "limited").model_copy(
        update={"handover_failed": True, "handover_no_room": True, "handover_room_at": soon}
    )
    two_projects(tmp_path, script, failed)

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        view = await open_agent(app, failed)
        seen: dict[str, Any] = {"ticking": view._room_timer is not None}
        lifted = failed.model_copy(update={"handover_no_room": False, "handover_room_at": None})
        view.refresh_status(lifted)
        seen["ticking once lifted"] = view._room_timer is not None
        view.refresh_status(failed)
        seen["ticking again"] = view._room_timer is not None
        view.refresh_status(coder(0, "working"))
        seen["ticking while working"] = view._room_timer is not None
        view.refresh_status(failed)
        ref: weakref.ref[object] = weakref.ref(view)
        del view
        await leave_for(app, "prj_b")
        script["prj_a"] = [coder(0, "exited")]
        await stop_seen(app)

        def freed() -> bool:
            gc.collect()
            return ref() is None

        await watch_until(freed, timeout=5.0)
        seen["held"], seen["mounted"] = holders(ref), mounted(app)
        return seen

    seen = drive(go)
    assert seen["ticking"] and not seen["ticking once lifted"] and seen["ticking again"], seen
    assert not seen["ticking while working"], seen
    assert seen["mounted"] == [], seen["mounted"]
    assert seen["held"] == [], "\n".join(seen["held"])
