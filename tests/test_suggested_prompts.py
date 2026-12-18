"""GS1: Claude Code's suggested next prompt is never read as the owner's unsent words.

Claude Code draws a suggestion for the next prompt in its empty input box, faint (SGR 2), after
its prompt mark. With its escapes stripped (``tmux capture-pane -p``) it is text after the
prompt, and agents reading another agent's pane so took it for the owner's words, typed and
not sent: they held off typing, logged it as the owner's decision, called it tampering, and
told the owner to press Enter on it.

Measured on Claude Code 2.1.352 in a scratch tmux pane, its model a loopback stub. The rows
below have the shapes it drew; their words are this file's own:

- the suggestion alone: the mark, a no-break space, the cursor cell on its first letter, then
  the dim rest up to a reset; where no cursor is drawn (the manager's capture), the dim run
  alone;
- typed text carries no SGR 2, and typing dismisses the suggestion: no dim tail follows a
  typed prefix (the tail case here is the reader's rule, not a capture);
- on a pane too narrow for it, one row cut with ``…``, its reset at the start of the next row;
- Enter alone, pressed once or twice, sends nothing and leaves it showing; Tab or Right places
  it in the box as typed text; Esc leaves it; a bracketed paste replaces it;
- in a truecolour pane (``COLORTERM=truecolor``), a typed slash command is drawn in an RGB
  colour, whose ``38;2;…`` the dim reader took for SGR 2: the draft read as an empty box.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import experimental, harness
from aisquare.core.agent_adapters import DEFAULT_AGENT, claude_screen, get_adapter
from aisquare.core.agent_adapters.types import screen_of
from aisquare.core.tmux import Capture, TmuxUnavailable
from aisquare.models import ProjectInfo
from aisquare.services import autostop, delivery, tmux_panes
from aisquare.services import fleet as fleet_service
from aisquare.services.captain import screen as captain_screen
from aisquare.services.fleet import NUDGE_TEXT
from tests import test_fleet_service as fleet_suite
from tests.test_delivery_guards import _deferred, _waiting
from tests.test_fleet_service import FakeTmux, _board_session, _coder

# The fleet suite's fixtures, bound here so pytest finds them for this module's tests.
tmux = fleet_suite.tmux
clock = fleet_suite.clock
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project

MARK = "\u276f"
SAID = "run the tests again"
TOP_RULE = "\x1b[38;5;244m" + "─" * 49 + " coder-1 ─"
RULE = "\x1b[38;5;244m" + "─" * 60
FOOTER = "\x1b[39m  \x1b[38;5;220m⏵⏵ auto mode on\x1b[38;5;248m (shift+tab to cycle)\x1b[39m"

#: The suggestion alone, the cursor cell on its first letter (2.1.352, the pane focused).
SUGGESTED = f"\x1b[39m{MARK}\xa0\x1b[7m{SAID[0]}\x1b[0;2m{SAID[1:]}\x1b[0m"
#: The suggestion alone with no cursor drawn: the shape the manager's capture had.
SUGGESTED_NO_CURSOR = f"\x1b[39m{MARK}\xa0\x1b[2m{SAID}\x1b[0m"
#: A pane too narrow for it: cut with an ellipsis, its reset on the rule's row.
SUGGESTED_NARROW = f"\x1b[39m{MARK}\xa0\x1b[7m{SAID[0]}\x1b[0;2m{SAID[1:10]}…"
NARROW_RULE = "\x1b[0m\x1b[38;5;244m" + "─" * 30
#: Typed text, the cursor after it: no SGR 2.
TYPED = f"\x1b[39m{MARK}\xa0ru\x1b[7m \x1b[0m"
#: Typed text with the suggestion's rest after it, dim, the cursor on its first letter.
TYPED_WITH_TAIL = f"\x1b[39m{MARK}\xa0ru\x1b[7mn\x1b[0;2m the tests again\x1b[0m"
#: The suggestion as `capture-pane -p` gives it: no escapes, nothing to tell it by.
STRIPPED = f"{MARK}\xa0{SAID}"
#: A typed slash command in a truecolour pane (2.1.352, COLORTERM=truecolor).
RGB_DRAFT = f"\x1b[39m{MARK}\xa0\x1b[38;2;177;185;249m/compact\x1b[39m now\x1b[7m \x1b[0m"


def _screen(line: str, rule: str = RULE) -> list[str]:
    """An idle Claude Code screen, ``line`` its input line."""
    return ["\x1b[38;5;231m⏺\x1b[39m done", "", TOP_RULE, line, rule, FOOTER]


def _said(text: str) -> str:
    return f'(Claude Code suggests: "{text}", not typed)'


#: Each screen: what the box holds as typed, and its input row as shown in plain text.
SCREENS: dict[str, tuple[list[str], str, str]] = {
    "suggestion": (_screen(SUGGESTED), "", f"{MARK} {_said(SAID)}"),
    "no cursor": (_screen(SUGGESTED_NO_CURSOR), "", f"{MARK} {_said(SAID)}"),
    "narrow": (_screen(SUGGESTED_NARROW, NARROW_RULE), "", f"{MARK} {_said(SAID[:10] + '…')}"),
    "typed": (_screen(TYPED), "ru", f"{MARK}\xa0ru"),
    "typed + tail": (_screen(TYPED_WITH_TAIL), "ru", f"{MARK}\xa0ru {_said('n the tests again')}"),
    "stripped": (_screen(STRIPPED), SAID, STRIPPED),
    "rgb draft": (_screen(RGB_DRAFT), "/compact now", f"{MARK}\xa0/compact now"),
}
EMPTY = [name for name, (_, typed, _) in SCREENS.items() if not typed]
DRAFTS = [name for name, (_, typed, _) in SCREENS.items() if typed]


# --- the reader ---------------------------------------------------------------------------------


@pytest.mark.parametrize("name", list(SCREENS))
def test_the_box_reads_a_suggestion_as_empty_and_typed_text_as_typed(name: str) -> None:
    """A suggestion is no draft; typed text is, in any colour; a suggestion whose style was
    stripped cannot be told from one, and reads as one: nothing types over it. The RGB draft
    read empty before (its ``38;2`` read as dim), and a tell or a nudge would have joined it."""
    lines, typed, _ = SCREENS[name]
    assert claude_screen.composer_text(lines) == typed
    assert claude_screen.input_text(lines) == typed


@pytest.mark.parametrize("name", list(SCREENS))
def test_the_rows_in_plain_text_say_a_suggestion_is_one(name: str) -> None:
    """``shown_rows``: every row as ``capture-pane -p`` gives it, and the input row's dim part
    written out as Claude Code's suggestion, never as words after the prompt. One row per row;
    a stripped suggestion is shown as it came, as nothing tells it apart."""
    lines, _, row = SCREENS[name]
    shown = claude_screen.shown_rows(lines)
    assert len(shown) == len(lines)
    assert shown[3] == row
    plain = [claude_screen.PANE_ESCAPES.sub("", line).rstrip() for line in lines]
    assert shown[:3] + shown[4:] == plain[:3] + plain[4:], "only the input row is rewritten"


def test_dim_text_outside_the_box_is_left_as_it_is() -> None:
    """Claude Code draws more than its suggestion dim (its spinner's words, a footer's hint):
    only the box's input row is a suggestion's place."""
    lines = ["\x1b[2m✻ Worked for 3s\x1b[0m", TOP_RULE, TYPED, RULE, f"\x1b[2m{SAID}\x1b[0m"]
    assert claude_screen.shown_rows(lines) == [
        "✻ Worked for 3s",
        *[claude_screen.PANE_ESCAPES.sub("", line).rstrip() for line in lines[1:]],
    ]
    assert claude_screen.shown_rows(["no box", f"\x1b[2m{SAID}\x1b[0m"]) == ["no box", SAID]


@pytest.mark.parametrize(
    ("params", "dim"),
    [
        ("2", True),
        ("0;2", True),
        ("22", False),
        ("", False),
        ("38;5;244", False),
        ("38;2;177;185;249", False),
        ("38;2;2;2;2", False),
        ("38;2;1;2;3;2", True),
        ("48;5;236;2", True),
        ("38:2::255:2:0", False),
        ("1;2", True),
    ],
)
def test_a_colour_is_never_read_as_dim(params: str, dim: bool) -> None:
    """A colour's own parameters (``38;5;n``, ``38;2;r;g;b``, the colon form) are skipped: read
    one by one, the ``2`` of an RGB colour set dim, and typed text drawn in one read as Claude
    Code's own words."""
    line = f"\x1b[{params}mword"
    kept, dimmed = claude_screen._dim_split(line)
    assert (dimmed, kept) == (("word", "") if dim else ("", "word"))


def test_claude_codes_screen_shows_its_suggestion_and_the_captain_asks_it() -> None:
    """The adapter declares the reader (``AgentScreen.shown_on_screen``), and the captain's
    pane reads go through it by the pane's own agent."""
    read = screen_of(get_adapter(DEFAULT_AGENT))
    assert read.shown_on_screen is claude_screen.shown_rows
    agent = SimpleNamespace(agent=None)  # a record from before adapters: Claude Code
    assert captain_screen.pane_as_text(agent, _screen(SUGGESTED))[3] == f"{MARK} {_said(SAID)}"  # type: ignore[arg-type]
    unknown = SimpleNamespace(agent="no-such-agent")
    assert captain_screen.pane_as_text(unknown, _screen(SUGGESTED))[3] == f"{MARK}\xa0{SAID}"  # type: ignore[arg-type]


# --- every reader of the input line --------------------------------------------------------------


def _pane(tmux: FakeTmux, tmp_path: Path, lines: list[str]) -> str:
    window = tmux.spawn_window("asq-t", name="coder-1", cwd=tmp_path, command=["c"])
    tmux.set_command(window.pane_id, "claude")
    tmux.screens[window.pane_id] = lines
    return window.pane_id


@pytest.mark.parametrize("name", list(SCREENS))
def test_the_draft_guard_types_over_a_suggestion_and_never_over_a_draft(
    name: str, tmux: FakeTmux, tmp_path: Path
) -> None:
    """``delivery.draft_guard``, which every tell, nudge, first message and the phone's typing
    ask first."""
    lines, typed, _ = SCREENS[name]
    pane = _pane(tmux, tmp_path, lines)
    why = delivery.draft_guard(tmux, pane, quiet=5)
    assert why == ("a draft is in its input box" if typed else None)


@pytest.mark.parametrize("name", ["suggestion", "no cursor", "stripped", "rgb draft"])
def test_the_managers_nudge_goes_in_over_a_suggestion_and_waits_at_a_draft(
    name: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """The nudge, typed by rlx itself (``deliver_typed``): over a suggestion it is pasted, which
    replaces the suggestion; at a draft, nothing is typed and it waits."""
    lines, typed, _ = SCREENS[name]
    manager = _waiting(tmux, project)
    tmux.screens[manager.pane_id] = lines

    went = fleet_service.nudge_manager(project.id, reason="task_done")

    if typed:
        assert went is False and tmux.typed == [], "the draft is intact"
        assert _deferred(manager) is not None
    else:
        assert went is True
        assert (manager.pane_id, "paste", NUDGE_TEXT) in tmux.typed


@pytest.mark.parametrize("name", list(SCREENS))
def test_an_auto_stop_and_a_quiet_compaction_read_the_box_the_same_way(
    name: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """``autostop.pane_refusal``, the last look before a worker is stopped, and
    ``fleet.quiet_prompt_refusal``, before ``/compact`` is typed: a suggestion is an empty box,
    a draft is never stopped with its agent nor joined by a command."""
    lines, typed, _ = SCREENS[name]
    agent = _coder(project)
    _board_session(agent, "waiting")
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = lines
    expected = "a draft is in its input box" if typed else None

    assert autostop.pane_refusal(agent) == expected
    assert fleet_service.quiet_prompt_refusal(agent) == expected


class _AdoptServer:
    """What ``tmux_panes._refuse_unless_at_its_prompt`` asks of a server: its screen, and its
    socket for the typing lease."""

    socket = "gs1"

    def __init__(self, lines: list[str]) -> None:
        self.lines = lines

    def capture(self, pane_id: str) -> SimpleNamespace:
        return SimpleNamespace(lines=list(self.lines))

    def socket_path(self) -> Path:
        raise TmuxUnavailable("no socket here")


@pytest.mark.parametrize("name", list(SCREENS))
def test_adopt_quits_an_agent_at_a_suggestion_and_refuses_at_a_draft(name: str) -> None:
    """``Adopt`` types the agent's exit command and its Enter: never into a draft, which the
    command would join."""
    lines, typed, _ = SCREENS[name]
    pane = SimpleNamespace(pane_id="%9", where="window 1 of main")
    plan = SimpleNamespace(conversation=SimpleNamespace(agent=DEFAULT_AGENT))
    refuse = tmux_panes._refuse_unless_at_its_prompt
    if typed:
        with pytest.raises(tmux_panes.PaneRefused, match="shows a draft"):
            refuse(pane, plan, _AdoptServer(lines))  # type: ignore[arg-type]
    else:
        refuse(pane, plan, _AdoptServer(lines))  # type: ignore[arg-type]


# --- no key rlx presses can send a suggestion ---------------------------------------------------


class _SuggestingClaude:
    """A Claude Code pane as 2.1.352 behaves at its suggestion (the module's docstring): Enter
    alone sends nothing, Tab or Right takes the suggestion into the box, a paste replaces it."""

    socket = "gs1"

    def __init__(self) -> None:
        self.box = ""
        self.suggesting = True
        self.keys: list[str] = []
        self.sent: list[str] = []

    def capture(self, pane_id: str, **_: object) -> SimpleNamespace:
        line = TYPED.replace("ru", self.box) if self.box else SUGGESTED
        if not self.box and not self.suggesting:
            line = f"\x1b[39m{MARK}\xa0\x1b[7m \x1b[0m"
        return SimpleNamespace(lines=_screen(line))

    def socket_path(self) -> Path:
        raise TmuxUnavailable("no socket here")

    def paste(self, pane_id: str, text: str) -> None:
        self.keys.append("paste")
        self.box, self.suggesting = text, False

    def send_keys(self, pane_id: str, *keys: str) -> None:
        for key in keys:
            self.keys.append(key)
            if key in ("Tab", "Right") and not self.box and self.suggesting:
                self.box = SAID
            elif key == "Enter" and self.box:
                self.sent.append(self.box)
                self.box = ""


def test_rlx_types_its_message_over_a_suggestion_and_sends_only_its_own() -> None:
    """``deliver_typed`` over a box showing a suggestion: the paste replaces it, one Enter
    sends the message, and the suggestion is never sent, nor taken into the box."""
    pane = _SuggestingClaude()
    clock = fleet_suite.FakeClock()

    done = delivery.deliver_typed(
        pane,  # type: ignore[arg-type]
        "%1",
        "start on tsk_1",
        "the agent",
        press="press Enter in its pane",
        acked=lambda: bool(pane.sent),
        reads_box=True,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        guard=5,
    )

    assert done.told.typed == "yes", done
    assert pane.sent == ["start on tsk_1"]
    assert pane.keys == ["paste", "Enter"]


_OWNERS_KEYS = {
    "src/aisquare/core/keys.py": "asq's keys, which the person at the pane presses",
    "src/aisquare/services/captain/actions.py": "the captain's press, on the owner's words",
    "src/aisquare/services/remote_needs.py": "a needs card's keys, pressed on the phone",
    "src/aisquare/services/remote_server.py": "the phone's pad, named in a refusal",
}
"""The only modules that name the keys that accept Claude Code's suggestion (Tab and Right, and
``C-i``, Tab's own byte): each relays a key a person pressed, never one rlx picks."""


def test_no_key_rlx_presses_on_its_own_can_take_a_suggestion() -> None:
    """Tab or Right on a box showing a suggestion takes it in as typed text, which the next
    Enter sends (2.1.352). Enter alone sends nothing there. So rlx never sends Tab or Right of
    its own accord: no ``send_keys`` names them, and only the modules that relay a person's
    keys spell them at all."""
    accepts = {"Tab", "Right", "C-i"}
    root = Path(__file__).resolve().parents[1]
    spelled: set[str] = set()
    pressed: list[str] = []
    for path in sorted((root / "src" / "aisquare").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        where = path.relative_to(root).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and node.value in accepts:
                spelled.add(where)
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "send_keys"
                and any(isinstance(arg, ast.Constant) and arg.value in accepts for arg in node.args)
            ):
                pressed.append(f"{where}:{node.lineno}")
    assert pressed == []
    assert spelled == set(_OWNERS_KEYS)


# --- fleet peek ---------------------------------------------------------------------------------


def _history(tmux: FakeTmux, pane: str, older: list[str]) -> None:
    """``capture_history`` on the fake: ``older`` rows above the screen, then the screen."""

    def capture_history(pane_id: str, *, history: int) -> Capture:
        assert pane_id == pane
        above = older[-history:] if history else []
        facts = tmux.facts[pane_id]
        return Capture([*above, *tmux.screens[pane_id]], facts, len(above))

    tmux.capture_history = capture_history  # type: ignore[method-assign]


def test_peek_prints_a_suggestion_as_one_and_types_nothing(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """``fleet peek``: an agent's last rows, read where its record places it, its suggestion
    written out as one. Nothing typed, nothing pressed."""
    agent = _coder(project)
    tmux.screens[agent.pane_id] = [*_screen(SUGGESTED), "", ""]
    _history(tmux, agent.pane_id, [f"old {n}" for n in range(8)])

    seen = fleet_service.peek(project, agent.label, lines=9)

    assert seen.agent.label == agent.label
    assert seen.lines == [
        "old 5",
        "old 6",
        "old 7",
        "⏺ done",
        "",
        claude_screen.PANE_ESCAPES.sub("", TOP_RULE),
        f"{MARK} {_said(SAID)}",
        claude_screen.PANE_ESCAPES.sub("", RULE),
        "  ⏵⏵ auto mode on (shift+tab to cycle)",
    ]
    assert tmux.typed == []


def test_peek_refuses_an_agent_that_is_not_live(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    with pytest.raises(fleet_service.NoSuchAgent, match="no live agent 'coder-9'"):
        fleet_service.peek(project, "coder-9")


def test_the_peek_command_prints_the_rows_and_their_json(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, runner: CliRunner
) -> None:
    agent = _coder(project)
    tmux.screens[agent.pane_id] = _screen(SUGGESTED)
    _history(tmux, agent.pane_id, [":smile: [bold]old[/bold]"])

    shown = runner.invoke(app, ["fleet", "peek", "-P", project.id, agent.label, "-n", "7"])
    assert shown.exit_code == 0, shown.output
    printed = shown.stdout.splitlines()
    assert printed[0] == ":smile: [bold]old[/bold]", "pane text printed as it is"
    assert printed[-3] == f"{MARK} {_said(SAID)}"

    raw = runner.invoke(app, ["--json", "fleet", "peek", "-P", project.id, agent.label])
    assert raw.exit_code == 0, raw.output
    payload: dict[str, Any] = json.loads(raw.stdout)
    assert payload["label"] == agent.label
    assert f"{MARK} {_said(SAID)}" in payload["lines"]
    assert tmux.typed == []


# --- what every agent is told ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "role",
    ["coder", "manager", "planner", "reviewer", "runner", "tester", "ui-tester", "validator"],
)
def test_every_role_is_told_what_the_faint_text_is_and_how_to_read_a_pane(role: str) -> None:
    """One plain sentence in every cycle, the manager's included: the faint text is Claude
    Code's suggestion, not the owner's words, and ``fleet peek`` reads a pane, never raw
    ``tmux capture-pane``. Its command names the session's project, as every cycle's does."""
    cycle = " ".join(
        harness.role_cycle(role, "abcd1234", fleet=lambda verb: f"aisquare fleet {verb} -P amber")
    )
    assert "is its suggested next prompt, not the owner's words" in cycle
    assert "`aisquare fleet peek -P amber <label>`, not raw `tmux capture-pane`" in cycle


def test_the_captain_is_told_in_its_own_words(monkeypatch: pytest.MonkeyPatch) -> None:
    """The captain has no shell: its ``read_pane`` writes the suggestion out, and its cycle says
    what that line is."""
    monkeypatch.setenv(experimental.CAPTAIN_ENV, "1")
    cycle = " ".join(harness.role_cycle("captain", "abcd1234", fleet=lambda verb: verb))
    assert "(Claude Code suggests: …, not typed) is Claude Code's faint" in cycle
    assert "fleet peek" not in cycle and "capture-pane" not in cycle
