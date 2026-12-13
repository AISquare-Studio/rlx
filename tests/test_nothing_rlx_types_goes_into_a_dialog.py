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
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import delivery
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from aisquare.services.captain import screen as pane_screen
from tests import captain_screens
from tests import test_fleet_service as fleet_suite
from tests.captain_screens import INPUT_BOX, MARK, REAL_TOP_RULE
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
    drawn prompt. And every other capture, not only those ready for a line, is refused by
    nothing but its ``modal``: Codex's draft (round 2 read its composer as a menu), Claude
    Code's highlighted list over a running turn."""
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
    others = _fixture("not_dialogs", agent)
    assert others
    for shown in others:  # every one, a draft and a list above a running turn among them
        expected = shown.get("modal")  # the rating survey over a ready box, named as before
        assert pane_screen.typing_refused(row, shown["rows"]) == expected, shown["what"]


def test_a_y_n_question_is_refused_by_its_own_words() -> None:
    rows = ["Installing 3 packages.", "Proceed? [y/N] "]
    assert CLAUDE.modal(rows) is None, "the premise: Claude Code's modal leaves it to its prompt"
    assert pane_screen.typing_refused(_row(), rows) == "Proceed? [y/N]"


# --- fleet tell: four panes, typed into only at rest -------------------------------------------

PANES = {
    "the account prompt": ACCOUNT_PROMPT,
    "a permission prompt": captain_screens.REAL_CHOOSER,
    "a numbered menu": UNNAMED_MENU,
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
    if what == "a permission prompt":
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
        dialog=lambda lines: pane_screen.typing_refused(agent, lines),
    )

    assert tmux.typed == [] and done.presses == 0
    assert done.dialog == ACCOUNT and done.refused is not None and not done.in_box
    assert done.told.typed == "no"


# --- a dialog that comes up as the text goes in (review of #940) ------------------------------

AT_THE_PASTE = {
    "the account prompt": ACCOUNT_PROMPT,
    "a permission prompt": captain_screens.REAL_CHOOSER,
    "a numbered menu": UNNAMED_MENU,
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
        dialog=lambda lines: pane_screen.typing_refused(agent, lines),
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
        sleep=lambda seconds: None,
        dialog=lambda lines: pane_screen.typing_refused(agent, lines),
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
        reads_box=True,
        dialog=fleet_service._dialog_reader(agent),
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
    under it, indented alike. On every real draft capture, read as its input."""
    for shown in CODEX_DRAFTS:
        rows = shown["rows"] if earlier.startswith("an earlier") else _scrolled_off(shown["rows"])
        screen = _in_codexs_composer(rows, MESSAGES[message])
        assert pane_screen.typing_refused(_row("codex"), screen) is None, shown["what"]
        assert CODEX.input_on_screen is not None
        held = CODEX.input_on_screen(screen)
        assert held is not None and "".join(held.split()) == "".join(MESSAGES[message].split())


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


def test_codexs_input_reader_reads_no_dialog_and_no_overlay_as_its_input() -> None:
    assert CODEX.input_on_screen is not None
    for shown in _fixture("dialogs", "codex"):
        assert CODEX.input_on_screen(shown["rows"]) is None, shown["what"]
    for shown in _fixture("not_dialogs", "codex"):
        if "transcript" in shown["what"] or "command center" in shown["what"]:
            assert CODEX.input_on_screen(shown["rows"]) is None, shown["what"]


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
        dialog=lambda lines: pane_screen.typing_refused(_row("codex"), lines),
    )

    assert (agent.pane_id, "key", "Enter") in tmux.typed, done.told
    assert done.refused is None and done.told.typed == "yes", done.told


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
        reads_box=True,
        dialog=fleet_service._dialog_reader(agent),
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
