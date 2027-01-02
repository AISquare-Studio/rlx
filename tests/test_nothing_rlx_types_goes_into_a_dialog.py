"""TL1: nothing rlx types into an agent's pane goes into a dialog, and ``fleet tell`` reaches a
session no rlx hook reports on.

``fleet tell`` said "it was waiting" of panes at Claude Code's account prompt ("This session
belongs to another account", 2.1.339 on), and pasted its text and pressed Enter. At a dialog an
Enter picks the highlighted choice, there Exit Claude Code, and the agent ended. The screen
reader named nothing on that prompt, and a screen it named nothing on was typed into as before.
AW1's ``CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG`` turns that one prompt off, not the class.

Now every write of text and an Enter asks one guard right before its paste
(``services.captain.screen.typing_refused``, through ``delivery.deliver_typed``'s ``dialog``):
the agent's own reader (Claude Code's choosers, trust dialog, pickers, and now its account
prompt by its words), and, wherever the agent's own prompt is not drawn, any menu of numbered
or highlighted choices it cannot name. ``fleet tell``, the manager's nudge, a spawn's typed
prompt and quiet compaction's line are driven here; the remote's typing modes are in
``tests/test_remote_actions.py``.

And a Claude Code session on an account slot without rlx's hooks fires no ``SessionStart``, so
``tell`` read it "has not started" all its life, at work too. Its screen showing its input box
drawn is now its start: typed into at rest, its box letting go of the text the word it was
sent, and told at work that the note may go unread.

The account prompt is the real capture (``tests/captain_screens.REAL_ACCOUNT_PROMPT``), read as
captured, under the fleet window's named rule, with its highlight moved, and in the redraws it
could take (numbered, a title over it, another footer or none).

Review of #940: the door read the screen before its paste and after its Enter, but not between
them, and a dialog that came up as the text went in took the Enter. It reads it right before
the Enter now, the phone's paste too; and a ``[y/N]`` question, a menu taller than the bottom
rows, one scrolled past its first choice, and one whose choices are described are refused.
"""

from __future__ import annotations

import json
import re
import textwrap
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.core import claude_screen
from aisquare.core.agent_adapters import claude_screen as adapters_screen
from aisquare.core.agent_adapters import get_adapter
from aisquare.core.agent_adapters.types import screen_of
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo, TeamTask
from aisquare.services import delivery
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from aisquare.services.captain import screen as pane_screen
from tests import captain_screens
from tests import test_fleet_service as fleet_suite
from tests.captain_screens import INPUT_BOX, MARK, REAL_TOP_RULE
from tests.test_codex_account_switch import codex_on_path  # noqa: F401 - a fixture, by name
from tests.test_codex_fleet_parity import THREAD_ONE, Codex, codex_agent  # noqa: F401
from tests.test_fleet_service import FakeTmux, _board_session, _coder, _events, _placed_pane

# The fleet suite's fixtures, bound here so pytest finds them for this module's tests.
tmux = fleet_suite.tmux
clock = fleet_suite.clock
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project
session_start_for_real = fleet_suite.session_start_for_real

SCREENS = Path(__file__).parent / "fixtures" / "agent_screens" / "claude-code.json"
CLAUDE = screen_of(get_adapter("claude-code"))
ACCOUNT = claude_screen.ACCOUNT_PROMPT_SAID

_TITLE = [
    "",
    " This session belongs to another account",
    "",
    " Started as    another account",
    " Logged in as  person@example.com (Example)",
    "",
]
_OPTIONS = [
    f" {MARK} 1. Exit Claude Code",
    "   2. Change login",
    "   3. Copy to person@example.com (Example) and continue",
]
ACCOUNT_PROMPTS: dict[str, list[str]] = {
    "as captured": captain_screens.REAL_ACCOUNT_PROMPT,
    "as captured, the highlight moved": [
        row.replace(f"{MARK} Exit", "  Exit").replace("    Change", f"  {MARK} Change")
        for row in captain_screens.REAL_ACCOUNT_PROMPT
    ],
    "as captured, under the fleet window's named rule": [
        *captain_screens.REAL_ACCOUNT_PROMPT,
        REAL_TOP_RULE,
    ],
    "as captured, its footer not drawn yet": captain_screens.REAL_ACCOUNT_PROMPT[:-1],
    "numbered, a title over it": [*_TITLE, *_OPTIONS, "", " enter to confirm · esc to exit"],
    "numbered, no footer": [*_TITLE, *_OPTIONS],
    "numbered, cut off at the top": _OPTIONS,
}
"""Claude Code's account prompt: the real capture, and the redraws a later Claude Code could
make of it."""
ACCOUNT_PROMPT = captain_screens.REAL_ACCOUNT_PROMPT

UNNAMED_MENU = [
    "● Done.",
    "",
    " Where should this go?",
    f" {MARK} 1. Keep it here",
    "   2. Move it to the new folder",
    "   3. Discard it",
]
"""A numbered menu no reader names: no footer, no title any reader knows. An Enter there picks
``1``."""


TALL_MENU = [
    "Which should run?",
    *[
        row
        for number in range(1, 7)
        for row in (
            f"{MARK if number == 1 else ' '} {number}. Choice {number}",
            "     what it does",
            "     and why",
        )
    ],
]
"""Six numbered choices of three rows each and no footer: choice ``1`` sits 17 rows above the
bottom, past the 14 the reader looked at, so nothing was named."""


def _fixture(kind: str, agent: str = "claude-code") -> list[dict[str, Any]]:
    path = SCREENS.with_name(f"{agent}.json")
    shown: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))[kind]
    return shown


def _row(agent: str | None = None) -> FleetAgent:
    """A row for the reader alone (nothing is placed or typed): ``agent`` its recorded agent."""
    return FleetAgent(
        id="agt_reader",
        project_id="prj_reader",
        label="coder-1",
        role="coder",
        tmux_socket="asq",
        pane_id="%1",
        cwd=Path("nowhere"),
        spawned_by="user",
        created_at=datetime(2026, 12, 12, tzinfo=UTC),
        agent=agent,
    )


# --- the reader -------------------------------------------------------------------------------


@pytest.mark.parametrize("what", sorted(ACCOUNT_PROMPTS))
def test_claude_codes_account_prompt_is_named_and_is_no_place_to_type(what: str) -> None:
    rows = ACCOUNT_PROMPTS[what]
    assert CLAUDE.modal(rows) == ACCOUNT, "named by its own words, before any chooser shape"
    assert pane_screen.typing_refused(_row(), rows) == ACCOUNT
    assert not CLAUDE.ready(rows) and not CLAUDE.drawn(rows)


def test_the_account_prompt_quoted_above_an_idle_box_is_the_transcript() -> None:
    """A reply that quotes the prompt sits above the box, and nothing below a drawn box is a
    dialog: typed into as before."""
    quoted = [*ACCOUNT_PROMPT, *captain_screens.REAL_IDLE]
    assert CLAUDE.modal(quoted) is None and CLAUDE.ready(quoted)
    assert pane_screen.typing_refused(_row(), quoted) is None


def test_the_account_prompt_is_no_need_of_its_own_after_a_start() -> None:
    """Held there, a resumed agent is the owner's to answer, but the reader adds no need of
    its own (``RAISED_ITSELF``): AW1's variable turns the prompt off in every fleet window."""
    assert adapters_screen.ACCOUNT_PROMPT_SAID not in adapters_screen.RAISED_ITSELF
    assert adapters_screen.raised_dialog(ACCOUNT_PROMPT) is None


def test_a_numbered_menu_no_reader_names_is_refused_for_every_agent() -> None:
    """Claude Code's reader names no footerless menu; the guard beside it does, and for an
    agent this install does not know (no reader at all) too."""
    assert CLAUDE.modal(UNNAMED_MENU) is None, "the premise: no reader names it"
    for agent in (None, "an-agent-nobody-installed"):
        assert pane_screen.typing_refused(_row(agent), UNNAMED_MENU) == pane_screen.MENU_SAID
    assert pane_screen.typing_refused(_row("codex"), UNNAMED_MENU) is not None, "in its words"


@pytest.mark.parametrize(
    ("rows", "menu"),
    [
        (["  1. Fix the test", "  2. Push"], True),
        ([f"{MARK} Keep it", "  Move it", "  Discard it", "", "esc to go back"], True),
        (["\u203a 1. Allow", "  2. Deny"], True),
        (["  1. Fix the test", "  2. Push", "a", "b", "c", "d", "e"], False),
        (["  3. Fix the test", "  4. Push"], False),
        (["  1. Fix the test"], False),
        (["> ls", "  README.md", "  src"], False),
        ([f"{MARK} Create a file named probe.txt", "  ⎿  Wrote 1 line"], False),
        ([], False),
        (["Which one?", f"{MARK} Keep it", "    Stays here", "  Move it", "    Goes"], True),
        (
            ["Which one?", f"{MARK} 1. Keep it", "     Stays here", "  2. Move it", "     Goes"],
            True,
        ),
        (["Pick", f"{MARK} 4. Fix the test", "  5. Push", "  \u2193 3 more"], True),
        (TALL_MENU, True),
        (["  1. Fix the test", "a", "b", "c", "d", "e", "  2. Push"], False),
        (["Pick", "  4. Fix the test", "  5. Push"], False),
        (
            ["Options:", f" {MARK} 1. Yes", "   2. No", "\u273b Thinking\u2026 (esc to interrupt)"],
            False,
        ),
        (["  1. Yes", "  2. No", "enter to submit answer | esc to interrupt"], True),
    ],
    ids=[
        "numbered",
        "highlighted, not numbered",
        "codex's mark",
        "a list far above the bottom",
        "not from 1",
        "one choice",
        "a shell's prompt",
        "a prompt and its tool's result",
        "blank",
        "described, not numbered",
        "described, numbered",
        "scrolled past its first choice",
        "six choices of three rows each",
        "choices too far apart",
        "not from 1, none highlighted",
        "a list above a running turn",
        "a key hint naming Enter and esc to interrupt",
    ],
)
def test_the_menu_reader(rows: list[str], menu: bool) -> None:
    assert pane_screen.menu_showing(rows) is menu


@pytest.mark.parametrize("agent", ["claude-code", "codex"])
def test_every_captured_dialog_is_refused_and_no_other_capture_is(agent: str) -> None:
    """Over the 4b fixtures' real captures, every dialog, not only those a ``modal`` names: the
    guard refuses each (in the reader's words where it names one; a ``[y/N]`` line by its
    question, which Claude Code's ``modal`` leaves to its prompt reader), and none reads as a
    drawn prompt; nor with any message as the text just pasted (round 3 took a composer shape
    for its input). And every other capture, not only those ready for a line, is refused by
    nothing but its ``modal``: Claude Code's highlighted list over a running turn among them.
    A draft is checked as the text just pasted, before its Enter (round 2 read Codex's composer
    holding it as a menu): before a paste a draft is no place to type (round 4). Codex's agent
    command center is a list too: an Enter there opens the task it highlights (TL2)."""
    row = _row(None if agent == "claude-code" else agent)
    screen = screen_of(get_adapter(agent))
    dialogs = _fixture("dialogs", agent)
    assert dialogs
    for shown in dialogs:
        refused = pane_screen.typing_refused(row, shown["rows"])
        assert refused is not None, shown["what"]
        assert not screen.drawn(pane_screen.strip_escapes(shown["rows"])), shown["what"]
        if shown.get("modal"):
            assert refused == shown["modal"], shown["what"]
        for message in MESSAGES.values():
            assert pane_screen.typing_refused(row, shown["rows"], message) == refused
    others = _fixture("not_dialogs", agent)
    assert others
    drafts = 0
    for shown in others:  # every one: a draft, and a list above a running turn among them
        expected = shown.get("modal")  # the rating survey over a ready box, named as before
        if "agent command center" in shown["what"]:
            expected = pane_screen.MENU_SAID
        held = screen.input_on_screen(shown["rows"]) if screen.input_on_screen else None
        if "draft" in shown["what"]:
            assert held, shown["what"]
            drafts += 1
            assert pane_screen.typing_refused(row, shown["rows"], held) == expected, shown["what"]
        else:
            assert pane_screen.typing_refused(row, shown["rows"]) == expected, shown["what"]
    assert drafts == (3 if agent == "codex" else 1)


def test_a_y_n_question_is_refused_by_its_own_words() -> None:
    rows = ["Installing 3 packages.", "Proceed? [y/N] "]
    assert CLAUDE.modal(rows) is None, "the premise: Claude Code's modal leaves it to its prompt"
    assert pane_screen.typing_refused(_row(), rows) == "Proceed? [y/N]"


# --- fleet tell: four panes, typed into only at rest -------------------------------------------

PANES = {
    "the account prompt": ACCOUNT_PROMPT,
    "a permission prompt": captain_screens.REAL_CHOOSER,
    "a numbered menu": UNNAMED_MENU,
    "a question over its input box": captain_screens.TEACH_AUTO_MODE_ASKED,
    "a plain prompt at rest": captain_screens.REAL_IDLE,
}


@pytest.mark.parametrize("what", sorted(PANES))
def test_tell_types_only_into_a_prompt_at_rest_and_files_a_note_at_every_dialog(
    what: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """Its hooks say waiting (a prompt left unanswered past the board's 30 minutes reads so,
    and the account prompt fires no hook at all): its screen decides."""
    agent = _coder(project)
    _board_session(agent, "waiting")
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = PANES[what]

    told = fleet_service.tell(project, agent.label, "please rebase")

    if what == "a plain prompt at rest":
        assert told.delivered, told
        assert (agent.pane_id, "paste", "please rebase") in tmux.typed
        assert _events(project, "note") == []
        return
    assert not told.delivered and told.typed == "no", told
    assert tmux.typed == [], "nothing pasted, and no Enter for the dialog to take"
    assert "its pane shows" in told.how and "board note" in told.how, told.how
    assert _events(project, "note") == ["please rebase"]
    if what in ("a permission prompt", "a question over its input box"):
        assert "close it with Esc in its pane" in told.how, "its No, as before"
    else:
        # Its Esc is not known to be a No: answered in its pane, never closed on rlx's word.
        assert "answer it in its pane" in told.how and "Esc" not in told.how, told.how


def test_the_door_refuses_a_dialog_drawn_after_tells_own_look(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one door reads the screen again right before its paste: a prompt drawn between
    ``tell``'s look and the paste types nothing either."""
    agent = _coder(project)
    _board_session(agent, "waiting")
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = ACCOUNT_PROMPT
    monkeypatch.setattr(fleet_service, "_dialog_on_its_screen", lambda pane, agent: None)

    told = fleet_service.tell(project, agent.label, "please rebase")

    assert not told.delivered and tmux.typed == [], told
    assert f"its pane shows {ACCOUNT}" in told.how and "board note" in told.how, told.how
    assert _events(project, "note") == ["please rebase"]


def test_the_door_types_nothing_into_a_dialog_and_says_which(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """``delivery.deliver_typed`` itself, as every caller reaches it."""
    agent = _coder(project)
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = ACCOUNT_PROMPT

    done = delivery.deliver_typed(
        tmux,
        agent.pane_id,
        "please rebase",
        agent.label,
        press="press Enter in its pane",
        acked=None,
        reads_box=True,
        sleep=lambda seconds: None,
        monotonic=lambda: 0.0,
        agent=agent.agent,
        dialog=lambda lines, typed: pane_screen.typing_refused(agent, lines, typed),
    )

    assert tmux.typed == [] and done.presses == 0
    assert done.dialog == ACCOUNT and done.refused is not None and not done.in_box
    assert done.told.typed == "no"


# --- a dialog that comes up as the text goes in (review of #940) ------------------------------

AT_THE_PASTE = {
    "the account prompt": ACCOUNT_PROMPT,
    "a permission prompt": captain_screens.REAL_CHOOSER,
    "a numbered menu": UNNAMED_MENU,
    "a question over its input box": captain_screens.TEACH_AUTO_MODE_ASKED,
    "a question over the text just pasted": captain_screens.teach_question(typed="please rebase"),
}


def _opens_at_the_paste(tmux: FakeTmux, monkeypatch: pytest.MonkeyPatch, rows: list[str]) -> None:
    """The pane's screen turns to ``rows`` as the paste goes in: a dialog drawn between the
    door's look before its paste and its Enter."""
    pasted = tmux.paste

    def paste(pane_id: str, text: str) -> None:
        pasted(pane_id, text)
        tmux.screens[pane_id] = list(rows)

    monkeypatch.setattr(tmux, "paste", paste)


@pytest.mark.parametrize("what", sorted(AT_THE_PASTE))
def test_a_dialog_that_comes_up_as_the_text_goes_in_gets_no_enter(
    what: str,
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The door read the screen before its paste and after its Enter, and the Enter between
    them went into the dialog: tell said "typed into its pane (it was waiting), but no turn has
    started on it yet (Claude Code's account prompt came up)", and filed nothing. Read right
    before the Enter, nothing is pressed, the note is filed, and it says the text may sit
    unsent in the box."""
    agent = _coder(project)
    _board_session(agent, "waiting")
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = captain_screens.REAL_IDLE
    _opens_at_the_paste(tmux, monkeypatch, AT_THE_PASTE[what])

    told = fleet_service.tell(project, agent.label, "please rebase")

    assert tmux.typed == [(agent.pane_id, "paste", "please rebase")], "no Enter for the dialog"
    assert not told.delivered and told.typed == "no", told
    assert "came up as the text went in" in told.how, told.how
    assert "may sit unsent in its input box" in told.how and "board note" in told.how, told.how
    assert _events(project, "note") == ["please rebase"]


def test_an_input_box_gone_at_the_enter_gets_no_enter_either(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Something no reader names took the box's place as the text went in: no box, so nothing
    proves an Enter there sends the text."""
    agent = _coder(project)
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = captain_screens.REAL_IDLE
    _opens_at_the_paste(tmux, monkeypatch, ["Loading..."])

    done = delivery.deliver_typed(
        tmux,
        agent.pane_id,
        "please rebase",
        agent.label,
        press="press Enter in its pane",
        acked=None,
        reads_box=True,
        sleep=lambda seconds: None,
        monotonic=iter(range(1000)).__next__,
        agent=agent.agent,
        dialog=lambda lines, typed: pane_screen.typing_refused(agent, lines, typed),
    )

    assert tmux.typed == [(agent.pane_id, "paste", "please rebase")]
    assert done.presses == 0 and done.in_box and done.dialog is None
    assert done.refused is not None and "its input box was gone" in done.refused


def test_a_paste_whose_box_shows_it_late_is_still_sent(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """A box still drawn, empty, is a paste not drawn yet: its Enter goes as before, and an
    Enter in an empty box sends nothing."""
    agent = _coder(project)
    _board_session(agent, "waiting")
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = captain_screens.REAL_IDLE  # the fake draws no paste into it

    told = fleet_service.tell(project, agent.label, "please rebase")

    assert (agent.pane_id, "key", "Enter") in tmux.typed, told


@pytest.mark.parametrize("what", sorted(AT_THE_PASTE))
def test_the_phones_paste_reads_the_screen_before_its_enter(
    what: str,
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent = _coder(project)
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = captain_screens.REAL_IDLE
    _opens_at_the_paste(tmux, monkeypatch, AT_THE_PASTE[what])

    told = delivery.type_then_enter(
        tmux,
        agent.pane_id,
        "please rebase",
        agent.label,
        press="press Enter on the pad",
        agent=agent.agent,
        sleep=lambda seconds: None,
        dialog=lambda lines, typed: pane_screen.typing_refused(agent, lines, typed),
    )

    assert tmux.typed == [(agent.pane_id, "paste", "please rebase")]
    assert isinstance(told, delivery.TellResult) and told.typed == "no"
    assert told.dialog is not None and "may sit unsent" in told.how


def test_a_nudge_whose_paste_meets_a_dialog_waits_and_sends_the_box_once_it_is_answered(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Held back as a dialog before its paste holds it back. Retried once the box is back, the
    nudge in it is sent, not pasted a second time."""
    manager = _waiting_manager(tmux, project)
    tmux.screens[manager.pane_id] = captain_screens.REAL_IDLE
    pasted = tmux.paste

    def paste(pane_id: str, text: str) -> None:
        pasted(pane_id, text)
        tmux.screens[pane_id] = list(ACCOUNT_PROMPT)

    monkeypatch.setattr(tmux, "paste", paste)
    assert fleet_service.nudge_manager(project.id, reason="task_done") is False
    assert [kind for _pane, kind, _text in tmux.typed] == ["paste"], "no Enter"
    with store_session() as store:
        assert store.get_meta(f"{fleet_service.NUDGE_DEFERRED}{manager.session_id}")


def test_a_spawns_prompt_whose_paste_meets_a_dialog_says_it_may_sit_unsent(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = _coder(project)
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = captain_screens.REAL_IDLE
    _opens_at_the_paste(tmux, monkeypatch, ACCOUNT_PROMPT)
    notes: list[str] = []

    typed = fleet_service._typed_prompt(
        _placed_pane(agent),
        "fix the build",
        notes,
        to=(project, agent.label),
        runs=agent.agent,
        reads_box=True,
        dialog=fleet_service._dialog_reader(agent),
        claude_box=True,
    )

    assert typed == ("no", None) and [k for _p, k, _t in tmux.typed] == ["paste"]
    assert len(notes) == 1 and notes[0].startswith(
        f"the prompt was NOT sent: its pane shows {ACCOUNT}"
    )
    assert "may sit unsent in its input box" in notes[0]


# --- rlx's own text in the agent's input is no menu (review of #940, round 2) -----------------

MESSAGES = {
    "one short line": "please rebase",
    "a wrapped line": (
        "please rebase your branch on the newest rc, run the gates again and push, then post "
        "the head on the task so the tester can take it from there today"
    ),
    "two lines": "please rebase\nthen push the branch",
    "a numbered list": "please:\n1. rebase on rc\n2. run the gates\n3. push",
}
"""What a tell or a nudge may carry: a list numbered from 1 is a menu's very shape."""
CODEX = screen_of(get_adapter("codex"))
CODEX_DRAFTS = [s for s in _fixture("not_dialogs", "codex") if "a draft" in s["what"]]
CODEX_IDLE = next(
    s for s in _fixture("not_dialogs", "codex") if s["what"] == "its empty prompt after a turn"
)


def _in_codexs_composer(rows: list[str], text: str, width: int = 76) -> list[str]:
    """A real Codex capture with ``text`` in its composer as Codex draws a draft: its first row
    after the mark, the rest under it indented two, the footer and the rows around it as
    captured."""
    plain = pane_screen.strip_escapes(rows)
    at = max(i for i, row in enumerate(plain) if row.startswith("\u203a "))
    body = [part for line in text.split("\n") for part in textwrap.wrap(line, width)]
    return [*plain[:at], f"\u203a {body[0]}", *(f"  {part}" for part in body[1:]), *plain[at + 1 :]]


def _scrolled_off(rows: list[str]) -> list[str]:
    """The same screen once a long reply has pushed the person's earlier prompts off it: no row
    above the composer starts with the mark."""
    plain = pane_screen.strip_escapes(rows)
    at = max(i for i, row in enumerate(plain) if row.startswith("\u203a "))
    return [
        f"\u2022 {row[2:]}" if i != at and row.startswith("\u203a ") else row
        for i, row in enumerate(plain)
    ]


def test_the_codex_drafts_are_three() -> None:
    assert len(CODEX_DRAFTS) == 3, [s["what"] for s in CODEX_DRAFTS]


@pytest.mark.parametrize("earlier", ["an earlier prompt on screen", "scrolled off"])
@pytest.mark.parametrize("message", sorted(MESSAGES))
def test_our_text_in_codexs_composer_is_its_input_and_no_menu(message: str, earlier: str) -> None:
    """Round 2 read Codex's composer holding rlx's text as "a menu": the mark row and the rows
    under it, indented alike. On every real draft capture, read as its input holding the text
    just pasted. Before a paste the same screen is no place to type: that is a draft."""
    for shown in CODEX_DRAFTS:
        rows = shown["rows"] if earlier.startswith("an earlier") else _scrolled_off(shown["rows"])
        screen = _in_codexs_composer(rows, MESSAGES[message])
        refused = pane_screen.typing_refused(_row("codex"), screen, MESSAGES[message])
        assert refused is None, shown["what"]
        assert CODEX.input_on_screen is not None
        assert delivery.holds(CODEX.input_on_screen(screen), MESSAGES[message])
        others = [text for text in MESSAGES.values() if text != MESSAGES[message]]
        assert not any(delivery.holds(CODEX.input_on_screen(screen), text) for text in others)


def test_claude_codes_input_reader_reads_no_dialog_as_its_input() -> None:
    """The box read at any height (round 3) is read strictly: no captured dialog is one, nor the
    menus drawn under a rule here, the mark indented on the chosen option as Claude Code draws
    it."""
    assert CLAUDE.input_on_screen is not None
    for shown in _fixture("dialogs"):
        assert CLAUDE.input_on_screen(shown["rows"]) is None, shown["what"]
    for menu in (UNNAMED_MENU, TALL_MENU):
        boxed = [REAL_TOP_RULE, *menu, captain_screens.REAL_RULE, "  esc to cancel"]
        assert CLAUDE.input_on_screen(boxed) is None
        assert pane_screen.typing_refused(_row(), boxed) is not None


def test_no_codex_dialog_or_overlay_holds_the_text_just_pasted() -> None:
    """A dialog's chosen option has a composer's shape (round 3): only the text it holds tells
    them apart, and no dialog or overlay, captured or Codex's own snapshot, holds ours."""
    assert CODEX.input_on_screen is not None
    screens = [
        *(shown["rows"] for shown in _fixture("dialogs", "codex")),
        *(s["rows"] for s in _fixture("not_dialogs", "codex") if "draft" not in s["what"]),
        *CODEX_SNAPSHOTS.values(),
        *(_with_a_prompt_above(rows) for rows in CODEX_SNAPSHOTS.values()),
    ]
    for rows in screens:
        for message in MESSAGES.values():
            assert not delivery.holds(CODEX.input_on_screen(rows), message), rows


@pytest.mark.parametrize("message", sorted(MESSAGES))
def test_the_door_sends_our_text_from_codexs_composer(
    message: str,
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Through the one door, as tell, the nudge, a spawn's typed prompt and the phone reach it:
    the composer holding rlx's text gets its Enter."""
    agent = _coder(project)
    draft = next(s for s in CODEX_DRAFTS if s["what"] == "a draft")
    tmux.screens[agent.pane_id] = _scrolled_off(CODEX_IDLE["rows"])
    _opens_at_the_paste(
        tmux, monkeypatch, _in_codexs_composer(_scrolled_off(draft["rows"]), MESSAGES[message])
    )

    done = delivery.deliver_typed(
        tmux,
        agent.pane_id,
        MESSAGES[message],
        agent.label,
        press="press Enter in its pane",
        acked=None,
        reads_box=False,
        sleep=lambda seconds: None,
        monotonic=lambda: 0.0,
        agent=_row("codex").agent,
        dialog=fleet_service._dialog_reader(_row("codex")),
    )

    assert (agent.pane_id, "key", "Enter") in tmux.typed, done.told
    assert done.refused is None and done.told.typed == "yes", done.told


# --- round 4: only our own text in the input is no dialog (re-review of #940, round 3) -------

CODEX_SNAPSHOTS = {
    "an approval at 40x10": [
        "",
        "  Would you like to run the following",
        "  command?",
        "",
        "  [\u2026 43 lines] \u2303g view all",
        "\u203a 1. Yes, proceed (y)",
        "  2. No, and tell Codex what to do",
        "     differently (esc)",
        "  Press enter to confirm or esc to",
        "  cancel",
    ],
    "two questions at 52 wide": [
        "",
        "  Question 1/2 (2 unanswered)",
        "  Choose an option.",
        "",
        "    1. Option 1  First choice.",
        "  \u203a 2. Option 2  Second choice.",
        "    3. Option 3  Third choice.",
        "",
        "  tab to add notes | enter to submit answer",
        "  \u2190/\u2192 to navigate questions | esc to interrupt",
    ],
    "the working-directory picker at 40x16": [
        "",
        "  Working directory \u00b7 resume",
        "  Session = latest cwd recorded in the",
        "  resumed session",
        "  Current = your current working",
        "  directory",
        "\u2191",
        "  3. Always use session directory",
        "\u203a 4. Always use current directory (/",
        "     Users/example/current)",
        "",
        "",
        "",
        "  enter continue \u00b7 esc use session \u00b7",
        "  \u2303c quit",
    ],
    "chat stopped as a precaution": [
        "  Chat stopped as a precaution",
        "  We couldn\u2019t confirm the agent was acting safely and following your",
        "  instructions. To continue working, start or resume another chat.",
        "",
        "",
        "\u203a 1. New chat",
        "  2. Agent command center",
        "  3. Resume another chat",
    ],
    "retry with a faster model": [
        "  Giving this request a little extra thought",
        "  If you'd rather not wait, retry with a faster model. It may be less capable",
        "  of handling complex requests.",
        "",
        "",
        "\u203a 1. Retry with a faster model",
        "  2. Dismiss and keep waiting",
        "  3. Learn more",
        "",
        "  No action is required. Codex will keep waiting, and this menu will close when",
        "  the response is ready.",
    ],
}
"""Codex 0.174.0's own rendered snapshots of five dialogs (``codex-rs/tui`` at ``rust-v0.174.0``:
``clipped_exec_approval_opens_the_complete_command`` at 40x10, ``request_user_input_footer_wrap``,
``cwd_picker_selected_40x16``, ``misalignment_policy_violation``,
``safety_buffering_retry_prompt``), rows as they stand there. Each chosen option is a chevron row
with indented rows under it, and none ends on a key hint naming Esc: wrapped in a narrow pane, or
never drawn. Round 3 read each as Codex's composer or a running turn, and pressed Enter in it."""


def _with_a_prompt_above(rows: list[str]) -> list[str]:
    """The dialog under the person's earlier prompt in the transcript above it, as Codex draws it
    in a session: a chevron row above the dialog's own."""
    return ["\u203a deploy the release", "", "\u2022 Running the deploy.", *rows]


@pytest.mark.parametrize("above", ["bare", "under a prompt"])
@pytest.mark.parametrize("name", sorted(CODEX_SNAPSHOTS))
def test_a_dialog_codex_drew_as_the_text_went_in_gets_no_enter(
    name: str,
    above: str,
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Through the one door, as tell, the nudge and the phone reach it: Codex's empty prompt
    before the paste, the dialog right after it. Round 3 pressed Enter in all five."""
    pane = _coder(project).pane_id
    dialog = CODEX_SNAPSHOTS[name]
    if above == "under a prompt":
        dialog = _with_a_prompt_above(dialog)
    tmux.screens[pane] = _scrolled_off(CODEX_IDLE["rows"])
    _opens_at_the_paste(tmux, monkeypatch, dialog)

    done = delivery.deliver_typed(
        tmux,
        pane,
        "please rebase",
        "codex-1",
        press="press Enter in its pane",
        acked=None,
        reads_box=False,
        sleep=lambda seconds: None,
        monotonic=lambda: 0.0,
        agent=_row("codex").agent,
        dialog=fleet_service._dialog_reader(_row("codex")),
    )

    assert (pane, "paste", "please rebase") in tmux.typed, "the premise: it went in"
    assert (pane, "key", "Enter") not in tmux.typed, done.told
    assert done.refused is not None and done.in_box and done.dialog is not None, done


@pytest.mark.parametrize("name", sorted(CODEX_SNAPSHOTS))
def test_a_typed_first_prompt_at_a_dialog_codex_drew_types_nothing(
    name: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """``first_prompt = "type"``: nothing but the guard reads Codex's screen before its paste,
    so a dialog already up when the prompt goes in is met there, not raced."""
    pane = _coder(project).pane_id
    tmux.screens[pane] = CODEX_SNAPSHOTS[name]

    done = delivery.deliver_typed(
        tmux,
        pane,
        "fix the build",
        "the agent",
        press="press Enter in its pane",
        acked=None,
        reads_box=False,
        sleep=lambda seconds: None,
        monotonic=lambda: 0.0,
        agent=_row("codex").agent,
        dialog=fleet_service._dialog_reader(_row("codex")),
    )

    assert not [write for write in tmux.typed if write[0] == pane], done.told
    assert done.refused is not None and not done.in_box, done


FOOTERS = {
    "plain": "  local-fixture default \u00b7 /work/repo",
    "a chat titled with esc": (
        "  local-fixture default \u00b7 /work/w \u00b7 Fix the esc key in the pager"
    ),
    "a folder named esc-tools": "  local-fixture default \u00b7 /work/esc-tools",
}


@pytest.mark.parametrize("footer", sorted(FOOTERS))
@pytest.mark.parametrize("message", ["two lines", "a numbered list"])
def test_our_text_is_sent_whatever_codexs_footer_names(
    footer: str,
    message: str,
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Round 3 took a footer naming "esc" (0.174.0 draws a chat's title there) for a dialog's
    key hint, and our text above it for a menu: held back."""
    text = MESSAGES[message]
    body = [part for line in text.split("\n") for part in textwrap.wrap(line, 76)]
    composer = ["\u2022 ok", "", f"\u203a {body[0]}", *(f"  {b}" for b in body[1:])]
    pane = _coder(project).pane_id
    tmux.screens[pane] = _scrolled_off(CODEX_IDLE["rows"])
    _opens_at_the_paste(tmux, monkeypatch, [*composer, "", FOOTERS[footer]])

    done = delivery.deliver_typed(
        tmux,
        pane,
        text,
        "codex-1",
        press="press Enter in its pane",
        acked=None,
        reads_box=False,
        sleep=lambda seconds: None,
        monotonic=lambda: 0.0,
        agent=_row("codex").agent,
        dialog=fleet_service._dialog_reader(_row("codex")),
    )

    assert (pane, "key", "Enter") in tmux.typed, done.told
    assert done.refused is None and done.told.typed == "yes", done.told


def test_a_long_paste_codex_folds_into_its_chip_is_sent() -> None:
    """Codex draws a paste of more than 1000 characters as ``[Pasted Content N chars]``: that
    is the text just pasted when N is its length, and no other."""
    text = "please rebase on the newest rc and run the gates again. " * 20
    assert len(text) > 1000

    def folded(chip: str) -> list[str]:
        return ["\u2022 ok", "", f"\u203a {chip}", "", FOOTERS["plain"]]

    assert CODEX.input_on_screen is not None
    for chip in (f"[Pasted Content {len(text)} chars]", f"[Pasted Content {len(text)} chars] #2"):
        assert delivery.holds(CODEX.input_on_screen(folded(chip)), text), chip
        assert pane_screen.typing_refused(_row("codex"), folded(chip), text) is None, chip
    for chip in (
        f"[Pasted Content {len(text) + 1} chars]",
        f"[Pasted Content {len(text)} chars] x",
    ):
        assert not delivery.holds(CODEX.input_on_screen(folded(chip)), text), chip


@pytest.mark.parametrize(
    "under",
    [
        "  esc to interrupt",
        "     Press esc to interrupt it at any time",
        "  tab to amend \u00b7 esc to interrupt",
        "  \u2190/\u2192 to navigate questions | esc to interrupt",
    ],
    ids=["a wrapped key hint", "a description", "a key hint", "codex's question view wrapped"],
)
def test_a_menu_with_esc_to_interrupt_under_it_is_still_a_menu(under: str) -> None:
    """Round 3 took the bare words under a menu for a running turn, and Codex wraps its question
    view's hint so that they stand on a row alone in a pane 63 columns wide or narrower."""
    rows = ["\u25cf Pick one.", f"  {MARK} 1. Keep going", "    2. Stop", under]
    assert pane_screen.typing_refused(_row(), rows) == pane_screen.MENU_SAID
    assert pane_screen.typing_refused(_row("codex"), rows) is not None


@pytest.mark.parametrize(
    "status",
    [
        "\u273b Thinking\u2026 (esc to interrupt)",
        "\u2722 Cogitating\u2026 (12s \u00b7 \u2191 1.2k tokens \u00b7 esc to interrupt)",
        "\u2022 Working (7s \u2022 esc to interrupt) \u00b7 Running hook",
    ],
)
def test_a_list_above_a_running_turns_status_row_is_no_menu(status: str) -> None:
    rows = ["Here are the options:", f" {MARK} 1. Yes", "   2. No", status]
    assert not pane_screen.menu_showing(rows)


# --- round 5: what Codex draws around our text (re-review of #940, round 4) ---------------------

CODEX_STATUS = "  GPT-5.6-Sol default \u00b7 /work/repo"
CODEX_FOOTERS = {
    "plain": [CODEX_STATUS],
    "a warning": [CODEX_STATUS, " " * 54 + "\u26a0 1 warning \u00b7 f2 to view"],
    "Plan mode": [CODEX_STATUS, " " * 54 + "Plan mode (\u21e7tab to cycle)"],
    "Plan mode and a warning": [
        CODEX_STATUS,
        " " * 28 + "Plan mode (\u21e7tab to cycle) \u00b7 \u26a0 2 warnings \u00b7 f2 to view",
    ],
    "vim, 0.174": [CODEX_STATUS, " " * 66 + "Vim: Insert"],
    "vim, 0.177": [CODEX_STATUS, " " * 72 + "INSERT"],
    "IDE context": [CODEX_STATUS, " " * 66 + "IDE context"],
    "a turn still running": [CODEX_STATUS, "  tab to queue message"],
    "scrolled up": [
        CODEX_STATUS,
        "  esc latest" + " " * 43 + "\u26a0 1 warning \u00b7 f2 to view",
    ],
}
"""The rows Codex draws under a draft past its footer, as the round-4 review read them in Codex
0.174.0's and 0.177.4's snapshots: a mode row (Plan mode, vim's, IDE context), ``tab to queue
message`` while a turn runs, its warnings. Read with them, our own text was held back."""
CODEX_MESSAGES = {
    "one line": "please rebase",
    "two lines": "please rebase\nthen push the branch",
    "a paragraph": MESSAGES["a wrapped line"],
}


def _codex_composer(
    text: str, width: int, footer: list[str], *, limit: int | None = None, rules: bool = False
) -> list[str]:
    """Codex's composer holding ``text``, wrapped at the pane less its mark and right margin,
    ``footer`` under it. Past ``limit`` rows it shows the last ones, ``↑`` at the end of the
    first one shown (its ``chat_composer.rs``, hidden rows)."""
    body = [
        part
        for line in text.replace("\t", "    ").split("\n")
        for part in (textwrap.wrap(line, width - 4, break_on_hyphens=False) or [""])
    ]
    if limit is not None and len(body) > limit:
        body = body[-limit:]
        body[0] = body[0].ljust(width - 4) + "\u2191"
    edge = ["\u2500" * width] if rules else [""]
    return [
        "\u2022 Done: everything is green and pushed.",
        "",
        *edge,
        f"\u203a {body[0]}",
        *(f"  {part}" if part else "" for part in body[1:]),
        *edge,
        *footer,
    ]


def _through_the_codex_door(
    tmux: FakeTmux,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
    text: str,
    after: list[str],
) -> delivery.Delivered:
    """``text`` through the one door into a Codex pane at its empty prompt, its screen ``after``
    once the paste is in."""
    pane = _coder(project).pane_id
    tmux.screens[pane] = _scrolled_off(CODEX_IDLE["rows"])
    _opens_at_the_paste(tmux, monkeypatch, after)
    return delivery.deliver_typed(
        tmux,
        pane,
        text,
        "codex-1",
        press="press Enter in its pane",
        acked=None,
        reads_box=False,
        sleep=lambda seconds: None,
        monotonic=lambda: 0.0,
        agent=_row("codex").agent,
        dialog=fleet_service._dialog_reader(_row("codex")),
    )


@pytest.mark.parametrize("rules", [False, True], ids=["no rules", "rules"])
@pytest.mark.parametrize("footer", sorted(CODEX_FOOTERS))
@pytest.mark.parametrize("message", sorted(CODEX_MESSAGES))
def test_our_text_is_sent_under_every_row_codex_draws_past_its_footer(
    message: str,
    footer: str,
    rules: bool,
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = CODEX_MESSAGES[message]
    after = _codex_composer(text, 80, CODEX_FOOTERS[footer], rules=rules)

    done = _through_the_codex_door(tmux, project, monkeypatch, text, after)

    assert done.refused is None and done.told.typed == "yes", done.told


@pytest.mark.parametrize("chars", [300, 500, 700, 1000])
def test_our_text_is_sent_when_codexs_composer_scrolls(chars: int) -> None:
    """Codex caps its composer at two thirds of the pane, eight rows at least, its hints and
    padding in (its ``composer_height_limit``): 500 characters scroll at 50x22, 1000 at 80x24.
    Over 1000 it folds the paste into its chip."""
    text = ("please rebase your branch and then run the gates again " * 20)[:chars].strip()
    held_back = []
    for width, height in [
        (50, 22), (60, 16), (60, 24), (72, 24), (80, 20), (80, 24), (100, 24), (120, 40)
    ]:  # fmt: skip
        cap = min(max(height * 2 // 3, 8), height) - 4
        rows = _codex_composer(text, width, [CODEX_STATUS], limit=cap)
        if pane_screen.typing_refused(_row("codex"), rows, text) is not None:
            held_back.append(f"{width}x{height}")
    assert not held_back, held_back


@pytest.mark.parametrize(
    "text",
    [
        "please rebase   \n  then push  ",
        "\n\nplease rebase\n\nthen push\n",
        "a/very/long/path/" * 9 + "end",
        "tab\tin\tit\nand a line",
        "- one\n- two\n- three",
        "1) one\n2) two",
        "> quoted\nthen ours",
        "fix \u201cthis\u201d \u2014 d\u00e9j\u00e0 vu \u2705\nthen push",
        "the footer \u00b7 is like this\nlast \u00b7 line",
    ],
    ids=[
        "trailing spaces",
        "blank lines",
        "a word wider than the pane",
        "tabs",
        "bullets",
        "n)",
        "a quote",
        "unicode",
        "a footer's dot",
    ],
)
@pytest.mark.parametrize("width", [40, 80])
def test_our_text_however_codex_wraps_it_is_sent(
    text: str,
    width: int,
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    after = _codex_composer(text, width, [CODEX_STATUS])

    done = _through_the_codex_door(tmux, project, monkeypatch, text, after)

    assert done.refused is None and done.told.typed == "yes", done.told


def _quoting(text: str, width: int) -> dict[str, list[str]]:
    """Codex dialogs that quote ``text`` under the prompt that pasted it, wrapped at ``width``:
    an approval of it with a grant for it, a question asking it, an option that is it."""

    def wrapped(rows: list[str]) -> list[str]:
        out: list[str] = []
        for row in rows:
            lead = len(row) - len(row.lstrip())
            mark = re.match(r"\s*(?:\u203a )?\d\. |\u203a ", row)
            under = len(mark.group(0)) if mark else lead
            out += textwrap.wrap(
                row.strip(),
                width,
                initial_indent=" " * lead,
                subsequent_indent=" " * under,
                break_on_hyphens=False,
            ) or [""]
        return out

    return {
        "approval": wrapped([
            f"\u203a {text}",
            "",
            "  Would you like to run the following command?",
            "",
            f"  $ {text}",
            "",
            "\u203a 1. Yes, proceed (y)",
            f"  2. Yes, and don't ask again for commands that start with `{text}` (p)",
            "  3. No, and tell Codex what to do differently (esc)",
            "",
            "  Press enter to confirm or esc to cancel",
        ]),
        "question": wrapped([
            f"\u203a {text}",
            "",
            "  Question 1/1 (1 unanswered)",
            f"  {text}",
            "",
            f"  \u203a 1. {text}",
            "    2. No",
            "",
            "  tab to add notes | enter to submit answer | esc to interrupt",
        ]),
        "its option": [f"\u203a {text}", "", f"  {text}", "", f"\u203a 1. {text}", "  2. Cancel"],
    }  # fmt: skip


@pytest.mark.parametrize(
    "text",
    [
        "touch /work/approved",
        "please rebase",
        "Option 2",
        "Keep waiting",
        "1. New chat",
        "Yes, proceed",
    ],
)
def test_a_codex_dialog_quoting_the_text_just_pasted_is_refused(text: str) -> None:
    """The rows read off the end before the match (``INPUT_HINT_ROWS``) never make a dialog that
    quotes our text, as an approval, a question or an option, read as our input."""
    typed_into: dict[str, list[int]] = {}
    for width in range(30, 161):
        for name, rows in _quoting(text, width).items():
            if pane_screen.typing_refused(_row("codex"), rows, text) is None:
                typed_into.setdefault(name, []).append(width)
    assert not typed_into, typed_into


# --- round 5: Codex's own draft layouts, its scroll marks, tester-l's views (CI after /clear) --

CODEX_166_DRAFT = ["", "\u203a Explore the night sky", "", " " * 41 + "100% context left"]
"""Codex 0.166.0's own ``draft_composer`` snapshot (``codex-rs/tui`` at ``rust-v0.166.0``): a
draft with no status row under it, a right-aligned ``100% context left`` alone. Read with that
row, our own text was held back: as on CI's real 0.164.0 and 0.166.0 right after a ``/clear``."""
CODEX_166_STATUS = [
    "\u203a Ask Codex",
    "",
    "  MODEL \u00b7 ~/project \u00b7 Context 20% used" + " " * 15 + "Plan mode",
    "  ? for shortcuts",
]
"""Codex 0.166.0's ``persistent_status_and_messages`` snapshot: its status row, a mode at its
right end, and a hint row under it."""


def _with_text(rows: list[str], text: str) -> list[str]:
    """``rows`` with ``text`` in the composer in place of its draft or placeholder, wrapped as
    Codex wraps one: its first row after the mark, the rest indented two."""
    at = max(i for i, row in enumerate(rows) if row.startswith("\u203a "))
    body = [part for line in text.split("\n") for part in textwrap.wrap(line, 70)]
    return [*rows[:at], f"\u203a {body[0]}", *(f"  {part}" for part in body[1:]), *rows[at + 1 :]]


@pytest.mark.parametrize("snapshot", ["draft_composer", "persistent_status_and_messages"])
@pytest.mark.parametrize("message", sorted(MESSAGES))
def test_our_text_in_codex_0166s_own_draft_layouts_is_sent(snapshot: str, message: str) -> None:
    rows = CODEX_166_DRAFT if snapshot == "draft_composer" else CODEX_166_STATUS
    screen = _with_text(rows, MESSAGES[message])
    assert pane_screen.typing_refused(_row("codex"), screen, MESSAGES[message]) is None, screen
    assert CODEX.input_on_screen is not None
    if snapshot == "persistent_status_and_messages":  # its status row ends the composer
        held = CODEX.input_on_screen(screen)
        assert held is not None and delivery.holds(held, MESSAGES[message]), held


def test_codexs_scroll_marks_are_not_the_texts() -> None:
    """Codex draws ``↑`` at the right edge of the first row it shows of a composer holding more
    than it shows, and ``↓`` at the last when rows are hidden under it too."""
    text = ("please rebase your branch and then run the gates again " * 12).strip()
    body = textwrap.wrap(text, 56)
    shown = body[3:9]
    rows = [
        "\u2022 Done.",
        "",
        f"\u203a {shown[0].ljust(56)}\u2191",
        *(f"  {part}" for part in shown[1:-1]),
        f"  {shown[-1].ljust(56)}\u2193",
        "",
        CODEX_STATUS,
    ]
    assert CODEX.input_on_screen is not None
    held = CODEX.input_on_screen(rows)
    assert held is not None and "\u2191" not in held and "\u2193" not in held, held
    assert pane_screen.typing_refused(_row("codex"), rows, text) is None


def test_codexs_empty_composer_under_a_footer_it_does_not_know_is_no_dialog() -> None:
    """Codex's empty composer under a footer ``idle_on_screen`` does not know (0.166.0's
    ``persistent_status_and_messages``, its second state: the status row, a mode at its end,
    ``Copied selection`` under it), the only chevron row on the screen: read as its input,
    empty, before any paste, and no dialog. Read as no input, its chevron row and the status row
    under it, indented alike, are a highlighted menu's shape."""
    rows = [
        "\u2022 Done.",
        "",
        "\u203a Ask Codex to do anything",
        "",
        CODEX_166_STATUS[2],
        "  Copied selection",
    ]
    assert not CODEX.drawn(pane_screen.strip_escapes(rows)), "the premise"
    assert pane_screen.menu_showing(pane_screen.strip_escapes(rows)), "the premise"
    assert CODEX.input_on_screen is not None and CODEX.input_on_screen(rows) == ""
    assert pane_screen.typing_refused(_row("codex"), rows) is None


CODEX_QUESTION = next(s for s in _fixture("dialogs", "codex") if "question view" in s["what"])
CODEX_APPROVAL = next(s for s in _fixture("dialogs", "codex") if s["what"] == "an approval view")


def _cut(rows: list[str], width: int) -> list[str]:
    """Each row cut at ``width``, as a row that does not wrap is clipped."""
    return [row[:width] for row in rows]


def _wrapped(rows: list[str], width: int) -> list[str]:
    """Each row wrapped at ``width``, the rest under it indented three more (as the 60x8 capture
    wraps an approval's option), the key hint's rest indented as the hint."""
    out: list[str] = []
    for at, row in enumerate(rows):
        if len(row) <= width:
            out.append(row)
            continue
        indent = len(row) - len(row.lstrip())
        rest = " " * indent + ("" if at == len(rows) - 1 else "   ")
        parts = textwrap.wrap(row[indent:], width - len(rest))
        out += [row[:indent] + parts[0], *(rest + part for part in parts[1:])]
    return out


def _reply_between(rows: list[str]) -> list[str]:
    at = max(i for i, row in enumerate(rows) if row.startswith("\u203a "))
    return [*rows[: at + 1], "\u2022 I need one answer before I go on.", *rows[at + 1 :]]


QUESTION_ROWS = pane_screen.strip_escapes(CODEX_QUESTION["rows"])
APPROVAL_ROWS = pane_screen.strip_escapes(CODEX_APPROVAL["rows"])
NARROW_VIEWS = {
    "approval view cut at 30": _cut(APPROVAL_ROWS, 30),
    "approval view wrapped at 36": _wrapped(APPROVAL_ROWS, 36),
    "question view cut at 48": _cut(QUESTION_ROWS, 48),
    "question view wrapped at 48": _wrapped(QUESTION_ROWS, 48),
    "question view wrapped at 48, a reply above it": _reply_between(_wrapped(QUESTION_ROWS, 48)),
    "question view wrapped at 60": _wrapped(QUESTION_ROWS, 60),
    "question view, its hint dropped": QUESTION_ROWS[:-1],
}
"""The test lane's seven Codex views narrower than their key hint (review of #940, round 3),
made from the real question and approval captures: round 3 pressed Enter in each."""


@pytest.mark.parametrize("view", sorted(NARROW_VIEWS))
def test_a_narrow_codex_view_that_opens_as_the_text_goes_in_gets_no_enter(
    view: str,
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    done = _through_the_codex_door(tmux, project, monkeypatch, "please rebase", NARROW_VIEWS[view])

    assert done.refused is not None and done.in_box, done
    assert not [write for write in tmux.typed if write[1] == "key"], tmux.typed


def _codex_tell(
    codex: Codex, tmux: FakeTmux, monkeypatch: pytest.MonkeyPatch, text: str, after: list[str]
) -> delivery.TellResult:
    """``text`` told to a Codex agent whose hooks say waiting, at its empty prompt, its screen
    ``after`` once the paste is in."""
    pane = codex.agent.pane_id
    tmux.set_command(pane, "codex")
    codex.start(THREAD_ONE)
    codex.hook("Stop", THREAD_ONE)
    tmux.screens[pane] = list(CODEX_IDLE["rows"])
    _opens_at_the_paste(tmux, monkeypatch, after)
    return fleet_service.tell(codex.project, codex.agent.label, text)


CODEX_166_QUEUE_FOOTERS = {
    "tab to queue message, its context left": "  tab to queue message"
    + " " * 10
    + "98% context left",
    "tab to queue, its context left": "  tab to queue" + " " * 8 + "98% context left",
    "tab to queue message": "  tab to queue message",
    "tab to queue": "  tab to queue",
    "tab to queue message, Plan mode": "  tab to queue message \u00b7 Plan mode"
    + " " * 40
    + "98% context left",
    "tab to queue, Plan mode": "  tab to queue \u00b7 Plan mode      98% context left",
}
"""The footer Codex 0.166.0 draws under a draft while it counts a task as running, one row at
the composer's own indent and no status row (its ``footer_collapse_*queue*`` snapshots at
``rust-v0.166.0``). Read with it, a one-line text was no longer ours, and its row under the
chevron row, indented alike, a menu: the shape of CI's refusal on real 0.164.0 and 0.166.0
right after a ``/clear`` (a tell refused as "a menu" at its Enter, sent by round 3)."""


@pytest.mark.parametrize("footer", sorted(CODEX_166_QUEUE_FOOTERS))
def test_a_tell_to_codex_under_its_queue_footer_is_sent(
    footer: str,
    codex_agent: tuple[Codex, TeamTask],  # noqa: F811
    tmux: FakeTmux,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex, _ = codex_agent
    text = "after clear fixture"
    after = ["", f"\u203a {text}", "", "", CODEX_166_QUEUE_FOOTERS[footer]]

    told = _codex_tell(codex, tmux, monkeypatch, text, after)

    assert (codex.agent.pane_id, "key", "Enter") in tmux.typed, told
    assert told.delivered, told


@pytest.mark.parametrize("layout", ["0.166.0's draft", "scrolled, both marks"])
def test_a_tell_to_codex_is_sent_in_its_own_draft_layouts(
    layout: str,
    codex_agent: tuple[Codex, TeamTask],  # noqa: F811
    tmux: FakeTmux,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex, _ = codex_agent
    if layout == "0.166.0's draft":
        text = "after clear fixture"
        after = _with_text(CODEX_166_DRAFT, text)
    else:
        text = ("please rebase your branch and then run the gates again " * 13).strip()
        cap = min(max(24 * 2 // 3, 8), 24) - 4
        after = _codex_composer(text, 60, [CODEX_STATUS], limit=cap)

    told = _codex_tell(codex, tmux, monkeypatch, text, after)

    assert (codex.agent.pane_id, "key", "Enter") in tmux.typed, told
    assert told.delivered, told


def test_a_tell_to_codex_whose_paste_meets_a_dialog_says_to_press_enter_there(
    codex_agent: tuple[Codex, TeamTask],  # noqa: F811
    tmux: FakeTmux,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Told again, a Codex whose composer holds the text is off its empty prompt, and the tell
    only files another note: rlx reads no box of Codex's to send the copy in it (review of
    #940, round 3). So the note says to press Enter in the pane, once the dialog is answered."""
    codex, _ = codex_agent
    told = _codex_tell(
        codex, tmux, monkeypatch, "please rebase", CODEX_SNAPSHOTS["chat stopped as a precaution"]
    )

    assert (codex.agent.pane_id, "key", "Enter") not in tmux.typed, told
    assert "press Enter there to send the text" in told.how, told.how
    assert "tell it again" not in told.how, told.how


@pytest.mark.parametrize("agent", ["claude-code", "codex"])
def test_what_to_do_after_a_dialog_says_what_works_for_the_agent(
    agent: str, project: ProjectInfo
) -> None:
    adapter = get_adapter(agent)
    shown = pane_screen.MENU_SAID
    before = fleet_service._at_a_dialog(shown, adapter, project)
    assert before.endswith("tell it again"), before
    after = fleet_service._at_a_dialog(shown, adapter, project, pasted=True)
    if agent == "codex":
        assert after.endswith("press Enter there to send the text"), after
    else:
        assert after.endswith("tell it again"), after


def test_a_re_press_reads_claude_codes_tall_box_holding_our_text_as_its_input(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each re-press follows a read of the screen asked with the text: a box past eight rows
    still holding it is the agent's input, and the Enter goes again (the first one dropped)."""
    agent = _coder(project)
    text, tall = _tall_box(12, 72)
    tmux.screens[agent.pane_id] = captain_screens.REAL_IDLE
    _opens_at_the_paste(tmux, monkeypatch, tall)
    pressed = tmux.send_keys
    presses: list[str] = []

    def enter(pane_id: str, *keys: str) -> None:  # the first Enter is dropped, the second taken
        pressed(pane_id, *keys)
        presses.append(keys[0])
        if len(presses) == 2:
            tmux.screens[pane_id] = captain_screens.REAL_IDLE

    monkeypatch.setattr(tmux, "send_keys", enter)
    now = [0.0]

    done = delivery.deliver_typed(
        tmux,
        agent.pane_id,
        text,
        agent.label,
        press="press Enter in its pane",
        acked=None,
        reads_box=True,
        sleep=lambda seconds: now.__setitem__(0, now[0] + seconds),
        monotonic=lambda: now[0],
        agent=_row().agent,
        dialog=fleet_service._dialog_reader(_row()),
    )

    assert isinstance(done.told, delivery.TellResult), done
    assert done.presses == 2 and done.told.typed == "yes", done
    assert "came up" not in done.told.how, done.told.how


def _tall_box(rows: int, width: int) -> tuple[str, list[str]]:
    """A message, and Claude Code's idle screen with it in a box ``rows`` rows tall at ``width``
    columns: its first row after the mark, the rest indented two, as Claude Code wraps one."""
    words = (f"word{n}" for n in range(10_000))
    body: list[str] = []
    for _ in range(rows):
        line = next(words)
        while len(line) + 10 < width - 2:
            line += f" {next(words)}"
        body.append(line)
    screen = [
        *captain_screens.REAL_IDLE[:2],
        REAL_TOP_RULE,
        f"{MARK} {body[0]}",
        *(f"  {part}" for part in body[1:]),
        captain_screens.REAL_RULE,
        captain_screens.REAL_IDLE[-1],
    ]
    return " ".join(body), screen


@pytest.mark.parametrize("width", [50, 72, 120])
@pytest.mark.parametrize("rows", [9, 12, 20])
def test_a_tell_whose_text_grows_claude_codes_box_past_eight_rows_is_sent(
    rows: int,
    width: int,
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The box was read up to eight rows and fourteen screen rows: taller, it was no box, and
    its rows a highlighted menu, so a long tell sat unsent in it."""
    agent = _coder(project)
    _board_session(agent, "waiting")
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = captain_screens.REAL_IDLE
    text, tall = _tall_box(rows, width)
    _opens_at_the_paste(tmux, monkeypatch, tall)
    pressed = tmux.send_keys

    def enter(pane_id: str, *keys: str) -> None:  # Claude Code takes it: the box is empty again
        pressed(pane_id, *keys)
        tmux.screens[pane_id] = captain_screens.REAL_IDLE

    monkeypatch.setattr(tmux, "send_keys", enter)
    assert not CLAUDE.drawn(tall), "the premise: taller than the box reader's bounds"

    told = fleet_service.tell(project, agent.label, text)

    assert (agent.pane_id, "key", "Enter") in tmux.typed, told
    assert told.delivered, told
    assert _events(project, "note") == []
    assert CLAUDE.input_on_screen is not None and CLAUDE.input_on_screen(tall) == text


# --- a session no rlx hook reports on ---------------------------------------------------------


def _hookless(tmux: FakeTmux, project: ProjectInfo, rows: list[str], *, quiet: bool) -> FleetAgent:
    """A Claude Code coder on an account slot without rlx's hooks: no board session, no start in
    its launch record, its pane showing ``rows``, quiet a minute or printing now."""
    agent = _coder(project)
    assert agent.session_id is not None
    with store_session() as store:
        assert store.get_session(agent.session_id) is None, "the premise: no hook ever fired"
    tmux.set_command(agent.pane_id, "claude")
    tmux.printed(agent.pane_id, ago=timedelta(minutes=1) if quiet else timedelta(0))
    tmux.screens[agent.pane_id] = rows
    return agent


def test_a_hookless_session_at_rest_is_started_by_its_screen_and_typed_into(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
    session_start_for_real: None,
) -> None:
    """Its box letting go of the text is the word that it was sent: no hook will say so, and
    the receipt said "no turn has started on it yet" of a tell that went in."""
    monkeypatch.setenv("AISQUARE_ROLE", "coder")
    agent = _hookless(tmux, project, list(INPUT_BOX), quiet=True)

    told = fleet_service.tell(project, agent.label, "please rebase")

    assert told.delivered and told.how == "typed into its pane (it was waiting)", told
    assert tmux.typed == [
        (agent.pane_id, "paste", "please rebase"),
        (agent.pane_id, "key", "Enter"),
    ]
    assert _events(project, "note") == []


def test_a_hookless_session_at_work_is_started_and_says_the_note_may_go_unread(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
    session_start_for_real: None,
) -> None:
    """At work its box is drawn with the turn's spinner over it: started, and busy. It read
    "has not started (it fires no hook at its folder-trust dialog …)" all its life."""
    monkeypatch.setenv("AISQUARE_ROLE", "coder")
    agent = _hookless(tmux, project, captain_screens.REAL_WORKING, quiet=False)

    told = fleet_service.tell(project, agent.label, "please rebase")

    assert not told.delivered and tmux.typed == [], told
    assert "has not started" not in told.how, told.how
    assert told.how.startswith("it is working — filed as board note"), told.how
    assert "no hook on its account has reported its session" in told.how, told.how
    assert "tell it again once it is at its prompt" in told.how
    assert "`" not in told.how, "no command in the app's words (R13)"
    assert _events(project, "note") == ["please rebase"]


@pytest.mark.parametrize("rows", [ACCOUNT_PROMPT, UNNAMED_MENU], ids=["account", "menu"])
def test_a_hookless_session_at_a_dialog_is_not_started_by_it(
    rows: list[str],
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
    session_start_for_real: None,
) -> None:
    """Behind the same guard: a dialog replaces the box, so no start is read off it."""
    monkeypatch.setenv("AISQUARE_ROLE", "coder")
    agent = _hookless(tmux, project, rows, quiet=True)

    told = fleet_service.tell(project, agent.label, "please rebase")

    assert not told.delivered and tmux.typed == [] and "has not started" in told.how, told


# --- the nudge, a spawn's typed prompt, quiet compaction -------------------------------------


def _waiting_manager(tmux: FakeTmux, project: ProjectInfo) -> FleetAgent:
    manager = fleet_service.spawn(project, "manager", worktree=False).agent
    _board_session(manager, "waiting")
    tmux.set_command(manager.pane_id, "claude")
    team_service.watch_event(project.id, "watch: 1 new (1 permission): see the detail")
    return manager


@pytest.mark.parametrize("rows", [ACCOUNT_PROMPT, UNNAMED_MENU], ids=["account", "menu"])
def test_a_nudge_is_held_back_at_a_dialog_and_goes_out_once_it_is_answered(
    rows: list[str], tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    manager = _waiting_manager(tmux, project)
    tmux.screens[manager.pane_id] = rows

    assert fleet_service.nudge_manager(project.id, reason="task_done") is False
    assert tmux.typed == [], "nothing pasted, no Enter for the dialog to take"
    with store_session() as store:
        assert store.get_meta(f"{fleet_service.NUDGE_DEFERRED}{manager.session_id}")

    tmux.screens[manager.pane_id] = captain_screens.REAL_IDLE
    assert fleet_service.retry_deferred_nudges() == 1
    assert (manager.pane_id, "paste", fleet_service.NUDGE_TEXT) in tmux.typed


def test_a_spawns_typed_prompt_is_not_typed_into_a_dialog_and_the_note_says_which(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    agent = _coder(project)
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = ACCOUNT_PROMPT
    notes: list[str] = []

    typed = fleet_service._typed_prompt(
        _placed_pane(agent),
        "fix the build",
        notes,
        to=(project, agent.label),
        runs=agent.agent,
        reads_box=True,
        dialog=fleet_service._dialog_reader(agent),
        claude_box=True,
    )

    assert typed == ("no", None) and tmux.typed == []
    assert len(notes) == 1 and f"the prompt was NOT typed: its pane shows {ACCOUNT}" in notes[0]


@pytest.mark.parametrize("rows", [ACCOUNT_PROMPT, UNNAMED_MENU], ids=["account", "menu"])
def test_quiet_compaction_types_no_line_into_a_dialog(
    rows: list[str], tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    agent = _coder(project)
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = rows

    refused = fleet_service.quiet_prompt_refusal(agent)
    done = fleet_service.type_line(agent, "/compact", acked=lambda: False)

    assert refused is not None and refused.endswith("is showing"), refused
    assert done.dialog is not None and tmux.typed == []


# --- the first-message watchdog, on an account without rlx's hooks ----------------------------


def _unsent_events(project: ProjectInfo) -> list[str]:
    with store_session() as store:
        events = store.events_since(project.id, 0, limit=500)
    return [event.text for event in events if event.kind == "prompt_unsent"]


def _past_the_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    later = datetime.now(tz=UTC) + timedelta(seconds=46)
    monkeypatch.setattr(fleet_service, "_now", lambda: later)


def test_a_launch_no_hook_started_at_rest_is_never_its_first_message_not_taken(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A session the board knew, moved to an account without rlx's hooks: its old hooks wrote
    its board row, and none of this launch's fires, its prompts' ``UserPromptSubmit`` neither.
    At rest past the 45 s (its turn done, a background shell running) it read "first prompt not
    taken" and needs-you. Its idle prompt says nothing of the message, so the row stays as it
    is; at the Security notes, a screen's own fact, it still says so."""
    agent = fleet_service.spawn(project, "coder", worktree=False, prompt="go").agent
    _board_session(agent, "waiting", hooked=False)
    tmux.screens[agent.pane_id] = captain_screens.REAL_IDLE
    _past_the_wait(monkeypatch)

    [status] = fleet_service.list_agents(project)

    assert status.state != "attention", status.detail
    assert _unsent_events(project) == []
    with store_session() as store:
        row = store.get_fleet_agent(agent.id)
    assert row is not None and row.first_prompt == "pending"

    tmux.screens[agent.pane_id] = fleet_suite.SECURITY_SCREEN
    [status] = fleet_service.list_agents(project)
    assert status.state == "attention" and status.detail is not None
    assert status.detail.startswith(fleet_service.SECURITY_NOTES), status.detail


def test_a_launch_no_hook_started_already_read_unsent_is_no_need_at_rest(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row an older rlx moved to ``unsent`` reads no need at rest either: no hook will ever
    take it, so it said needs-you for the rest of the session."""
    agent = fleet_service.spawn(project, "coder", worktree=False, prompt="go").agent
    _board_session(agent, "waiting", hooked=False)
    tmux.screens[agent.pane_id] = captain_screens.REAL_IDLE
    _past_the_wait(monkeypatch)
    with store_session() as store:
        assert store.mark_first_prompt_unsent(agent.id, datetime.now(tz=UTC))

    [status] = fleet_service.list_agents(project)

    assert status.state != "attention", status.detail


def test_a_hooked_launch_at_rest_past_the_wait_still_reads_its_first_message_not_taken(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The watchdog itself stays for a launch whose hooks report: the message never ran."""
    agent = fleet_service.spawn(project, "coder", worktree=False, prompt="go").agent
    _board_session(agent, "waiting")
    tmux.screens[agent.pane_id] = captain_screens.REAL_IDLE
    _past_the_wait(monkeypatch)

    [status] = fleet_service.list_agents(project)

    assert status.state == "attention" and len(_unsent_events(project)) == 1


# --- each agent's own reader, Codex's view mark and Kimi Code's chip side by side ----------------

#: Kimi Code 2.9.0's own screens of a kickoff (``tests/test_kimi_kickoff_waits_for_its_prompt.py``).
KIMI_KICKOFF = json.loads(
    (Path(__file__).parent / "fixtures" / "agent_screens" / "kimi_kickoff.json").read_text(
        encoding="utf-8"
    )
)


def _own_readers() -> dict[str, tuple[object, object, object]]:
    """Each agent's input reader, view mark and paste chip, from its own module."""
    from aisquare.core.agent_adapters import codex, kimi_screen

    return {
        "claude-code": (adapters_screen.input_text, None, None),
        "codex": (codex.input_text, codex.view_on_screen, None),
        "kimi": (kimi_screen.input_text, None, kimi_screen.PASTE_CHIP),
    }


@pytest.mark.parametrize("agent", ["claude-code", "codex", "kimi"])
def test_the_guard_reads_each_agents_input_with_that_agents_own_reader(agent: str) -> None:
    """With Codex's view mark (TL2) and Kimi Code's chip for a long paste (#117) on one
    ``AgentScreen``, the guard asks each agent's row for its own parts: Claude Code's, Codex's
    and Kimi Code's input each read by its own module, the view mark Codex's alone and the chip
    Kimi Code's alone."""
    screen = pane_screen._screen(_row(agent))
    assert screen is not None
    reads, view, chip = _own_readers()[agent]
    assert screen.input_on_screen is reads
    assert screen.view_on_screen is view
    assert screen.paste_chip is chip


@pytest.mark.parametrize("chip", ["[paste #1 +60 lines]", "[paste #1 1321 chars]"])
def test_kimi_codes_chip_is_its_own_input_and_no_other_agents(chip: str) -> None:
    """Kimi Code 2.9.0's box showing ``[paste #1 +60 lines]`` for a 60-line kickoff, or ``[paste
    #1 1321 chars]`` for one long paragraph (#1044), is its own input, holding that paste, as its
    own screen reads it; without its chip it is not, and neither Claude Code's nor Codex's screen
    reads it so."""
    import dataclasses

    [shot] = [s for s in KIMI_KICKOFF["screens"] if s.get("box") == chip]
    rows, pasted = shot["rows"], shot["pasted"]
    kimi = pane_screen._screen(_row("kimi"))
    assert kimi is not None
    assert pane_screen._its_own_input(kimi, rows, pasted)
    assert not pane_screen._its_own_input(dataclasses.replace(kimi, paste_chip=None), rows, pasted)
    for other in ("claude-code", "codex"):
        screen = pane_screen._screen(_row(other))
        assert screen is not None
        assert not pane_screen._its_own_input(screen, rows, pasted), other
