"""#117 (1): a Kimi Code spawn's kickoff waits for its prompt, and is read back off its box.

Under load the kickoff was typed before Kimi Code's TUI drew its prompt, and was lost: a fresh
Kimi Code spawn's first prompt was typed once its process ran, after a fixed 2 s, with one
Enter and nothing read back (KB1). Measured on 2.9.0 (``tests/fixtures/agent_screens/
kimi_kickoff.json``): a kickoff pasted and entered as it starts is gone, its box empty and no
session made; one pasted at its prompt sits in its box (a row a line, or its chip for a long
one) until its Enter takes it.

Now the spawn waits (bounded, ``START_TIMEOUT``) for its empty prompt (KB3's reader,
``kimi_screen``: ``AgentScreen.ready``, no dialog over it), pastes, reads the box for the text,
presses Enter, and reads the box again: an Enter that left it there is pressed ONCE more, and
a kickoff still there after that is said plainly, unsent (``AgentScreen.composer_on_screen``).

Every test drives the real ``fleet._type_prompt``, ``PlacedPane.deliver_typed`` and
``delivery.deliver_typed`` into :class:`KimiPane`, a pane that behaves as 2.9.0 was measured
to, on a clock of the test's (``fleet._sleep``, ``fleet._monotonic``).
"""

from __future__ import annotations

import dataclasses
import json
import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from aisquare.cli import launch
from aisquare.core import claude_sharing
from aisquare.core.agent_adapters import get_adapter
from aisquare.core.agent_adapters.kimi_screen import SCREEN, composer_text
from aisquare.core.agent_adapters.types import screen_of
from aisquare.core.tmux import Capture, PaneFacts
from aisquare.models import FleetAgent
from aisquare.services import delivery
from aisquare.services import fleet as fleet_service
from tests.test_kimi_screen import UPGRADE

FIXTURES = Path(__file__).parent / "fixtures" / "agent_screens"
KICKOFF_SCREENS = json.loads((FIXTURES / "kimi_kickoff.json").read_text(encoding="utf-8"))
KB3_SCREENS = json.loads((FIXTURES / "kimi.json").read_text(encoding="utf-8"))
KIMI = get_adapter("kimi")


def _screen(what: str) -> dict[str, Any]:
    found: list[dict[str, Any]] = [
        s for s in KICKOFF_SCREENS["screens"] if s["what"].startswith(what)
    ]
    (shot,) = found
    return shot


IDLE = _screen("its empty prompt, fresh")
SHORT = _screen("a short kickoff pasted")
LONG = _screen("a long kickoff pasted")
PARAGRAPH = _screen("a one-paragraph kickoff pasted")


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def monotonic(self) -> float:
        return self.now


class KimiPane:
    """Kimi Code 2.9.0's pane as measured: until its prompt is drawn (``ready_at`` on the
    test's clock) its screen is blank and every key is lost; then a paste sits in its box
    (:data:`SHORT`'s rows, or the chip of :data:`LONG` or :data:`PARAGRAPH`) and an Enter takes
    it, but the first ``swallow`` Enters, which are lost (a key dropped under load)."""

    def __init__(
        self,
        clock: Clock,
        *,
        ready_at: float,
        swallow: int = 0,
        ack_after: float = 0.0,
        runs_at: float = 0.0,
        undrawn: tuple[str, ...] = ("", "", ""),
    ) -> None:
        self.clock, self.ready_at, self.swallow = clock, ready_at, swallow
        self.ack_after = ack_after
        self.runs_at, self.undrawn = runs_at, undrawn
        self.box = ""
        self.sent: list[str] = []
        self.sent_at: float | None = None
        self.pasted_at: list[float] = []
        self.enters = 0

    @property
    def ready(self) -> bool:
        return self.clock.now >= self.ready_at

    def rows(self) -> list[str]:
        if not self.ready:
            return list(self.undrawn)
        if not self.box:
            return list(IDLE["rows"])
        for shown in (SHORT, LONG, PARAGRAPH):
            if self.box == shown["pasted"]:
                return list(shown["rows"])
        raise AssertionError(f"no measured screen holds {self.box!r}")

    def facts(self) -> PaneFacts:
        return PaneFacts(
            pane_id="%1", width=120, height=40, cursor_x=0, cursor_y=0, cursor_visible=True,
            alternate_on=False, history_size=0, dead=False, dead_status=None, in_mode=False,
            current_command="kimi" if self.clock.now >= self.runs_at else "python3.13", title="",
        )  # fmt: skip

    # --- the TmuxServer calls the fleet makes ---------------------------------------------

    def pane_facts(self, pane_id: str) -> PaneFacts:
        return self.facts()

    pane_facts_or_raise = pane_facts

    def capture(self, pane_id: str, *args: Any, **kwargs: Any) -> Capture:
        return Capture(lines=self.rows(), facts=self.facts(), scrollback=0)

    def screen_text(self, pane_id: str) -> list[str]:
        return self.rows()

    def paste(self, pane_id: str, text: str) -> None:
        self.pasted_at.append(self.clock.now)
        if self.ready:
            self.box = text

    def send_keys(self, pane_id: str, *keys: str) -> None:
        assert keys == ("Enter",), keys
        self.enters += 1
        if not self.ready or not self.box:
            return
        if self.swallow:
            self.swallow -= 1
            return
        self.sent.append(self.box)
        self.sent_at = self.clock.now
        self.box = ""

    def acked(self) -> bool:
        """Its ``UserPromptSubmit``: the row's first prompt ``acked`` (``store.mark_prompted``),
        ``ack_after`` seconds after the Enter that took it (its session made first)."""
        return self.sent_at is not None and self.clock.now >= self.sent_at + self.ack_after


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    found = Clock()
    monkeypatch.setattr(fleet_service, "_sleep", found.sleep)
    monkeypatch.setattr(fleet_service, "_monotonic", found.monotonic)
    return found


def _type(
    monkeypatch: pytest.MonkeyPatch, pane: KimiPane, prompt: str, agent: str = "kimi"
) -> tuple[tuple[str, bool | None], list[str], list[str]]:
    """A spawn's first prompt typed into ``pane``, as ``fleet.spawn`` types it."""
    monkeypatch.setattr(fleet_service, "_server_at", lambda address, config=None: pane)
    monkeypatch.setattr(delivery, "acked_reader", lambda store, agent_id: pane.acked)
    monkeypatch.setattr(fleet_service, "_send_it_later", lambda project, label: "`a tell`")
    row = FleetAgent(
        id="agt-1", project_id="prj", label="coder-1", role="coder", pane_id="%1",
        cwd=Path("/repo"), agent=agent, session_id=None, created_at=datetime.now(UTC),
    )  # fmt: skip
    placed = fleet_service.PlacedPane(
        address=Mock(), pane_id="%1", created_at=datetime.now(UTC), config=Mock()
    )
    placement = fleet_service.Placed(row=row, agent=row, record=Mock(), pane=placed, session=None)
    notes: list[str] = []
    done: list[str] = []
    typed = fleet_service._type_prompt(
        placement, prompt, notes, project=Mock(), session_id=None, launched=datetime.now(UTC),
        agent_id="agt-1", done=done,
    )  # fmt: skip
    return typed, notes, done


# --- the kickoff waits for its prompt, then lands --------------------------------------------


@pytest.mark.parametrize(
    "kickoff", [SHORT, LONG, PARAGRAPH], ids=["a few lines", "its chip", "one long paragraph"]
)
def test_a_kickoff_waits_for_kimis_prompt_then_lands(
    monkeypatch: pytest.MonkeyPatch, clock: Clock, kickoff: dict[str, Any]
) -> None:
    """Its prompt drawn 7 s after its process runs (a start under load, past the 2 s the spawn
    gave it): nothing is typed before; then the kickoff is pasted, read in its box (a row a
    line, or its chip, which counts lines or, for one long paragraph, characters: #1044), and
    its one Enter starts the turn."""
    pane = KimiPane(clock, ready_at=7.0)
    typed, notes, done = _type(monkeypatch, pane, kickoff["pasted"])
    assert typed == ("yes", True), notes
    assert pane.sent == [kickoff["pasted"]]
    assert pane.pasted_at and min(pane.pasted_at) >= 7.0, "nothing typed before its prompt"
    assert (pane.enters, notes, done) == (1, [], [])


def test_the_wait_for_its_prompt_is_bounded_and_says_so(
    monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    """A Kimi Code that never draws anything holds the spawn for ``START_TIMEOUT`` at most, as
    Claude Code's start does, and the receipt says the kickoff was typed past it."""
    pane = KimiPane(clock, ready_at=math.inf)
    typed, notes, _ = _type(monkeypatch, pane, SHORT["pasted"])
    assert clock.now <= fleet_service.START_TIMEOUT + 15, clock.now
    assert (
        f"Kimi Code did not draw its input box within {fleet_service.START_TIMEOUT:.0f} s "
        "— prompt typed anyway"
    ) in notes
    assert typed[0] == "yes" and pane.sent == []


LAUNCHER = (
    "agent temp: …/tmp/cmkxmb would be 51 bytes",
    "Launching kimi as coder on the",
    "w board…",
)
"""What ``rlx launch`` leaves on the screen until the agent draws over it, wrapped as a narrow pane
does."""


@pytest.mark.parametrize("runs_at", [0.0, 45.0], ids=["running, nothing drawn", "not running yet"])
@pytest.mark.parametrize("undrawn", [("", "", ""), LAUNCHER], ids=["blank", "the launcher's words"])
def test_a_kickoff_waits_for_a_start_of_a_minute(
    monkeypatch: pytest.MonkeyPatch, clock: Clock, runs_at: float, undrawn: tuple[str, ...]
) -> None:
    """KM1: past 20 s the kickoff was given up, or typed into a pane with no TUI yet, and lost: a
    busy machine's agent stood at its empty prompt and its task never began."""
    pane = KimiPane(clock, ready_at=60.0, runs_at=runs_at, undrawn=undrawn)
    typed, notes, done = _type(monkeypatch, pane, PARAGRAPH["pasted"])
    assert typed == ("yes", True), notes
    assert pane.sent == [PARAGRAPH["pasted"]] and min(pane.pasted_at) >= 60.0
    assert (pane.enters, notes, done) == (1, [], [])


def test_a_slow_start_at_its_upgrade_question_gets_the_wait_of_a_quick_one(
    monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    """The wait for the person's answer begins as Kimi Code is up: counted from the spawn, one that
    came up after 20 s had a single look, and its note said it had stood there for 20 s."""

    class Asks(KimiPane):
        answered_at = 60.0

        def rows(self) -> list[str]:
            asking = self.clock.now >= self.runs_at and self.clock.now < self.answered_at
            return list(UPGRADE["rows"]) if asking else super().rows()

    pane = Asks(clock, ready_at=60.0, runs_at=45.0)
    typed, notes, _ = _type(monkeypatch, pane, PARAGRAPH["pasted"])
    assert typed == ("yes", True), notes
    assert pane.sent == [PARAGRAPH["pasted"]] and min(pane.pasted_at) >= 60.0

    monkeypatch.setattr("aisquare.services.project.fleet_command", lambda *_: "attach")
    clock.now = 0.0
    left = Asks(clock, ready_at=math.inf, runs_at=45.0)
    left.answered_at = math.inf
    typed, notes, _ = _type(monkeypatch, left, PARAGRAPH["pasted"])
    assert typed == ("no", None) and left.pasted_at == [] and left.enters == 0
    waited = clock.now - 45.0
    assert fleet_service.PROMPT_TIMEOUT <= waited <= fleet_service.PROMPT_TIMEOUT + 5, waited
    assert "was still at a dialog of its own after 20 s" in " ".join(notes)


def test_a_kimi_code_whose_box_rlx_cannot_read_costs_the_short_wait_alone(
    monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    """A later release may draw its box another way: it has drawn something, so the spawn is not
    held for two minutes each time, only for the ``PROMPT_TIMEOUT`` it always was."""
    other = ("Welcome to Kimi Code 9", "[ type here ]", "")
    pane = KimiPane(clock, ready_at=math.inf, undrawn=other)
    typed, notes, _ = _type(monkeypatch, pane, SHORT["pasted"])
    assert clock.now <= fleet_service.PROMPT_TIMEOUT + 15, clock.now
    assert any("did not draw its input box within 20 s" in note for note in notes), notes
    assert typed[0] == "yes"


def test_the_launchers_last_words_are_the_ones_the_wait_knows() -> None:
    """``_undrawn`` reads what ``rlx launch`` prints last: both of its endings."""
    source = Path(launch.__file__).read_text(encoding="utf-8")
    assert 'f"Launching {resolution.binary}{whose} as "' in source
    for end in ("on the w board…", "with no board row (context.db unreadable)…"):
        assert end.rsplit(" ", 1)[1] in source
        assert fleet_service._undrawn(["note", f"Launching kimi as coder {end}", "", ""])
    assert fleet_service._undrawn(["", ""])
    assert not fleet_service._undrawn([f"Launching kimi as coder {end}", "Welcome to Kimi Code"])
    assert not fleet_service._undrawn(list(IDLE["rows"]))


def test_a_kickoff_its_box_let_go_of_waits_for_its_slow_acknowledgement(
    monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    """Measured live on a loaded machine: the box let go of the kickoff at once, but its first
    message makes its session (``SessionStart``, then ``UserPromptSubmit``, each a process of
    its own), and the acknowledgement came past the first wait. It is waited for, one Enter."""
    pane = KimiPane(clock, ready_at=1.0, ack_after=7.0)
    typed, notes, done = _type(monkeypatch, pane, SHORT["pasted"])
    assert typed == ("yes", True), notes
    assert (pane.enters, notes, done) == (1, [], [])


def test_knocked_out_its_grace_a_slow_acknowledgement_reads_as_no_turn(
    monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    """Without it, the receipt said no turn had started on a kickoff that had."""
    original = fleet_service.PlacedPane.deliver_typed

    def no_grace(self: Any, *args: Any, **kwargs: Any) -> delivery.Delivered:
        return original(self, *args, **{**kwargs, "ack_grace": 0.0})

    monkeypatch.setattr(fleet_service.PlacedPane, "deliver_typed", no_grace)
    pane = KimiPane(clock, ready_at=1.0, ack_after=7.0)
    typed, notes, _ = _type(monkeypatch, pane, SHORT["pasted"])
    assert typed == ("yes", False) and pane.sent == [SHORT["pasted"]]
    assert notes == [
        "the prompt: typed into its pane at its prompt, but no turn has started on it yet (its "
        "input box no longer holds it)"
    ]


# --- it is read back off its box: one more Enter, then said plainly -----------------------------


def test_a_kickoff_left_in_its_box_is_pressed_once_more_and_lands(
    monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    """Its first Enter lost: the box still holds the kickoff, so Enter is pressed once more,
    which takes it, and the receipt says the second Enter is what sent it."""
    pane = KimiPane(clock, ready_at=1.0, swallow=1)
    typed, notes, done = _type(monkeypatch, pane, SHORT["pasted"])
    assert typed == ("yes", True), notes
    assert (pane.enters, pane.sent, notes) == (2, [SHORT["pasted"]], [])
    assert done == ["the prompt sat in Kimi Code's input box after its Enter — pressed Enter again"]


def test_a_kickoff_still_in_its_box_after_the_retry_is_said_plainly(
    monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    """Every Enter lost: pressed twice in all (the one retry), never more, and the spawn says
    the kickoff sits in the box unsent, and how to send it; never "typed"."""
    pane = KimiPane(clock, ready_at=1.0, swallow=99)
    typed, notes, done = _type(monkeypatch, pane, SHORT["pasted"])
    assert typed == ("unsent", False)
    assert (pane.enters, pane.sent, done) == (2, [], [])
    assert notes == [
        "the prompt: pasted it at its prompt and pressed Enter 2 times, and it is still in its "
        "input box — press Enter in its pane to send it"
    ]


# --- knock-outs: the measured bug --------------------------------------------------------------


@pytest.fixture
def unread(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kimi Code's box unread, as before #117 (no ``composer_on_screen``)."""
    monkeypatch.setattr(type(KIMI), "screen", dataclasses.replace(SCREEN, composer_on_screen=None))


def test_knocked_out_a_kickoff_typed_before_its_prompt_is_lost_and_called_typed(
    monkeypatch: pytest.MonkeyPatch, clock: Clock, unread: None
) -> None:
    """Typed once its process ran (2 s), its prompt drawn at 7 s: lost, and the spawn said
    ``yes``."""
    pane = KimiPane(clock, ready_at=7.0)
    typed, notes, _ = _type(monkeypatch, pane, SHORT["pasted"])
    assert typed[0] == "yes" and notes == []
    assert pane.sent == [] and max(pane.pasted_at) < 7.0


def test_knocked_out_a_kickoff_left_in_its_box_is_called_typed(
    monkeypatch: pytest.MonkeyPatch, clock: Clock, unread: None
) -> None:
    """Its Enter lost: one Enter, nothing read back, and the kickoff sits in the box while the
    spawn says ``yes``."""
    pane = KimiPane(clock, ready_at=1.0, swallow=99)
    typed, notes, _ = _type(monkeypatch, pane, SHORT["pasted"])
    assert typed[0] == "yes" and notes == []
    assert (pane.enters, pane.sent, pane.box) == (1, [], SHORT["pasted"])


def test_knocked_out_its_chip_a_long_kickoff_reads_as_a_draft_and_is_never_sent(
    monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    """Without its chip read as the paste, a 60-line kickoff in its box reads as a draft beside
    ours: nothing is pressed, and it is never sent."""
    monkeypatch.setattr(type(KIMI), "screen", dataclasses.replace(SCREEN, paste_chip=None))
    pane = KimiPane(clock, ready_at=1.0)
    typed, notes, _ = _type(monkeypatch, pane, LONG["pasted"])
    assert typed == ("no", None) and (pane.enters, pane.sent) == (0, [])
    assert notes[0].startswith("the prompt was NOT sent: a draft appeared in its input box")


# --- the reader, on 2.9.0's own screens ----------------------------------------------------------


@pytest.mark.parametrize("shot", KICKOFF_SCREENS["screens"], ids=lambda s: s["what"])
def test_its_box_reads_what_was_measured_in_it(shot: dict[str, Any]) -> None:
    assert composer_text(shot["rows"]) == shot["box"]
    if "pasted" in shot:
        assert delivery.holds(composer_text(shot["rows"]), shot["pasted"], chip=SCREEN.paste_chip)


#: What each text is drawn as, measured on 2.9.0 and 2.12.0 (1 January 2027), and two more forms.
_CHIPS = {
    "over 1,000 characters": ("x" * 1001, "[paste #1 1001 chars]"),
    "ten lines": ("\n".join(["y" * 120] * 10), "[paste #2 1209 chars]"),
    "eleven lines": ("\n".join(f"line {at}" for at in range(11)), "[paste #1 +11 lines]"),
    "a last line break": ("line\n" * 10, "[paste #1 +11 lines]"),
    "a tab is four, a moon two": ("\t" * 100 + "é🌕x" * 300, "[paste #1 1600 chars]"),
    "each half of a CRLF": ("\r\n".join(["y" * 210] * 5), "[paste #1 1058 chars]"),
}


@pytest.mark.parametrize(("text", "chip"), _CHIPS.values(), ids=_CHIPS)
def test_its_chip_is_the_paste_only_where_it_counts_what_rlx_pasted(text: str, chip: str) -> None:
    """A chip in the box after rlx's paste is rlx's text where its count is the text's. A person's
    own long paste counts something else, and with words beside it a chip is a draft: neither is
    ever sent for rlx's."""
    assert delivery.holds(chip, text, chip=SCREEN.paste_chip)
    for other in (text + "\nz", text[:-9], "a tell"):
        assert not delivery.holds(chip, other, chip=SCREEN.paste_chip), other[-20:]
    assert not delivery.holds(f"{chip} and more", text, chip=SCREEN.paste_chip)
    assert not delivery.holds("[paste #1]", text, chip=SCREEN.paste_chip), "it draws no such chip"


def test_its_box_reads_kb3s_screens_and_no_dialog() -> None:
    """#855's screens: a draft and a command menu's draft in the box, an empty box after every
    turn, and no box on any dialog of its own (its Enter would answer the dialog)."""
    drafts = {s["what"]: composer_text(s["rows"]) for s in KB3_SCREENS["not_dialogs"]}
    assert drafts["a draft in its prompt"] == "a draft not sent"
    assert drafts["its command menu under a draft of /mo"] == "/mo"
    for shot in KB3_SCREENS["not_dialogs"]:
        if shot.get("ready"):
            assert composer_text(shot["rows"]) == "", shot["what"]
    for shot in KB3_SCREENS["dialogs"]:
        assert composer_text(shot["rows"]) is None, shot["what"]


def test_claude_codes_own_screen_checks_never_read_a_kimi_screen() -> None:
    """The kickoff's wait asks Claude Code's folder-trust and Security-notes readers too
    (``fleet._at_input_box``): neither reads any of Kimi Code's screens as its own."""
    shots = [*KICKOFF_SCREENS["screens"], *KB3_SCREENS["dialogs"], *KB3_SCREENS["not_dialogs"]]
    for shot in shots:
        assert not claude_sharing.shows_trust_prompt(shot["rows"]), shot["what"]
        assert not claude_sharing.shows_security_notes(shot["rows"]), shot["what"]


# --- Claude Code and Codex as before -------------------------------------------------------------


def test_only_kimis_kickoff_reads_its_box_and_claude_code_and_codex_are_as_before() -> None:
    """Kimi Code's box is read for its kickoff alone (its tells and nudges as before); Claude
    Code's box is read as before, by its own module and schedule; Codex's by none."""
    claude, codex = get_adapter("claude-code"), get_adapter("codex")
    assert fleet_service._input_box_of(KIMI) is None
    assert fleet_service._input_box_of(KIMI, kickoff=True) is screen_of(KIMI)
    for other in (claude, codex):
        assert fleet_service._input_box_of(other, kickoff=True) is fleet_service._input_box_of(
            other
        )
        assert screen_of(other).composer_on_screen is None
    assert fleet_service._input_box_of(codex) is None
    for agent in ("claude-code", "codex", None):
        assert delivery._box_reader(agent) is delivery._CLAUDE_BOX
    assert delivery._box_reader("kimi") is not delivery._CLAUDE_BOX


@pytest.mark.parametrize(
    ("agent", "schedule", "grace"),
    [
        ("kimi", fleet_service.KICKOFF_RE_PRESS, delivery.LAST_WAIT),
        ("claude-code", delivery.RE_PRESS, 0.0),
    ],
)
def test_one_retry_is_kimis_alone(
    monkeypatch: pytest.MonkeyPatch, agent: str, schedule: tuple[float, ...], grace: float
) -> None:
    """The kickoff's Enter is pressed again once for Kimi Code, and its acknowledgement given
    its grace; Claude Code's keeps its eight, and asks once, as before."""
    asked: dict[str, Any] = {}

    def deliver_typed(*args: Any, **kwargs: Any) -> delivery.Delivered:
        asked.update(kwargs)
        return delivery.Delivered(delivery.TellResult("yes", "typed"), True, 1)

    pane = Mock()
    pane.deliver_typed = deliver_typed
    fleet_service._typed_prompt(
        pane,
        "go on",
        [],
        to=(Mock(), "coder-1"),
        runs=agent,
        reads_box=True,
        agent_id="agt-1",
        dialog=lambda lines, typed: None,  # no dialog on its screen (TL1's guard)
        claude_box=fleet_service.claude_box_of(get_adapter(agent)),
    )
    assert (asked["re_press"], asked["ack_grace"]) == (schedule, grace)
    # GS1's draft guard reads Claude Code's box in Claude Code's pane alone: Kimi Code's
    # kickoff is asked the typing lease, its box read by its own reader.
    assert asked["claude_box"] is (agent == "claude-code")


def test_ci_never_runs_the_opt_in_load_check() -> None:
    """The live 10-launch check (``tests/test_kimi_native_kickoff_load.py``) is a native module
    by its name, which ``real_kimi`` needs, and skips unless ``AISQUARE_TEST_KIMI_LOAD`` is set:
    CI's Kimi job (``run_kimi_native --no-skips``) would fail on that skip, so it never runs it.
    Every other native module it runs."""
    from tests import run_kimi_native

    here = Path(__file__).parent
    names = {module.name for module in run_kimi_native.NATIVE_MODULES}
    every = {module.name for module in here.glob("test_kimi_native*.py")}
    assert "test_kimi_native_kickoff_load.py" in every
    assert names == every - {"test_kimi_native_kickoff_load.py"}
    assert every >= run_kimi_native.OPT_IN, "an opt-in that names no module"
