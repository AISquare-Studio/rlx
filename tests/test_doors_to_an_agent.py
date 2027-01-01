"""Every way a prompt or a note reaches an agent, and whose word it is (MM1): only a person's own
words let a manager do what a person decides (``services.managers.asked_by_a_person``), and answer
what it asked its person (``services.wrap_up``).

Two tables. :data:`RLX_TYPES`: each place in rlx that puts words before an agent. :data:`ITS_OWN`:
for each agent program, each way a prompt comes that rlx had no part in, with what its transcript
says of it. What stands in neither is no person's, and the tests here fail for a new place, a new
agent program or a new way that has no line."""

from __future__ import annotations

import ast
import functools
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from aisquare.core import agent_adapters, prompt_origin
from aisquare.core.agent_adapters import kimi_transcript
from aisquare.core.agent_adapters.transcripts import Prompted
from aisquare.core.tmux import TmuxServer
from aisquare.services import delivery
from tests.claude_talk import fires, stamp, started, taken_in, writes

SRC = Path(__file__).resolve().parents[1] / "src" / "aisquare"

PERSONS = "a person's"
"""They write there, and it says so: ``prompt_origin.persons_words``."""
AT_A_SHELL = "whoever runs it"
"""A person's at a shell of theirs; not an agent's, nor a session's (``--as``):
``team.words_at_a_shell``."""
KEYS = "their own keys"
"""What a person types or pastes at the agent's own prompt, through rlx's window or the phone's:
nothing marks it, and the agent's transcript says it was typed."""
PASSES = "as its caller says"
"""A step on the way: whose the text is was said before it, or it is nobody's."""
RLXS = "nobody's"
"""rlx's own words, whoever pressed or ran what, or an agent's."""
ON_A_TASK = "nobody's: it stands on the board"
"""The words that go with a task as it is moved. Who reads it is woken by a line of rlx's own, and
finds them on the board: they are no answer, and let no one do what a person decides."""


class Door(NamedTuple):
    whose: str
    what: str


RLX_TYPES: dict[str, Door] = {
    # what a person writes
    "cli/fleet.py::spawn": Door(AT_A_SHELL, "`fleet spawn --prompt`, or a prompt after `--`"),
    "cli/fleet.py::tell": Door(AT_A_SHELL, "`fleet tell`"),
    "cli/fleet.py::_say_no": Door(AT_A_SHELL, "`fleet dismiss --question`: the words with the no"),
    "cli/captain.py::say": Door(AT_A_SHELL, '`rlx captain "…"`'),
    "cli/captain.py::chat": Door(AT_A_SHELL, "a line of `captain chat`"),
    "cli/team.py::note": Door(AT_A_SHELL, "`note`"),
    "services/remote_server.py::live_writes.write_note": Door(
        PERSONS, "the phone's note; under a session's name, that session's"
    ),
    "cli/ui/spawn.py::_spawned": Door(PERSONS, "the Spawn form's prompt and arguments"),
    "cli/ui/spawn.py::hand_off": Door(PERSONS, "the form's prompt for a fork or a take-over"),
    "cli/ui/views/captain.py::_send_line": Door(PERSONS, "the captain's line in the app"),
    "services/captain/voice.py::deliver_to_captain": Door(PERSONS, "what the owner says aloud"),
    "services/remote_actions.py::_human_tell": Door(PERSONS, "the phone's tell"),
    "services/remote_actions.py::action_paste": Door(PERSONS, "the phone's tell, typed now"),
    "services/remote_actions.py::action_tell_auto": Door(
        PERSONS, "the phone's tell, filed: a dialog may be open"
    ),
    "services/captain/actions.py::_passed_on": Door(
        PERSONS, "what the captain hands on in a turn that the owner wrote; in any other, its own"
    ),
    # their keys
    "cli/ui/terminal.py::TerminalPane._over_pipe": Door(KEYS, "the app's terminal"),
    "cli/ui/terminal.py::TerminalPane._polled": Door(KEYS, "the app's terminal"),
    "services/remote_needs.py::_needs_send": Door(KEYS, "the phone's answer to a dialog"),
    "services/remote_server.py::live_writes.write_send_keys": Door(KEYS, "the phone's keys"),
    "services/remote_actions.py::action_press_escape": Door(KEYS, "the phone's Escape"),
    # rlx's own words
    "services/fleet.py::_wake_at_its_prompt": Door(RLXS, "the wake"),
    "services/fleet.py::send_left_wake": Door(RLXS, "the wake, its Enter alone"),
    "services/fleet.py::_delivered_line": Door(RLXS, "`/compact`, and the line after it"),
    "services/quiet_compact.py::check": Door(RLXS, "`/compact`, and the line after it"),
    "services/net_back.py::continue_agent": Door(RLXS, "the line after a lost network"),
    "services/fleet.py::_stop_row": Door(RLXS, "the agent's exit command"),
    "services/tmux_panes.py::adopt": Door(RLXS, "the agent's exit command"),
    "services/fleet.py::attach_persona": Door(RLXS, "a persona's briefing"),
    "services/fleet.py::_Goes.goes_on": Door(RLXS, "to go on, for one that was not moved"),
    "services/fleet.py::_Goes.keep_unsaid": Door(
        RLXS,
        "what a stopped agent was not given, for the next one's board, and a word to its sender",
    ),
    "services/fleet.py::compact": Door(RLXS, "`/compact`, typed where the agent has no door"),
    "services/fleet.py::_tell_for_a_person": Door(
        RLXS, "what a manager is told to do: to wrap up, to carry on, to give a part away"
    ),
    "services/wrap_up.py::say_it_was_not_stopped": Door(RLXS, "that it was not stopped"),
    "services/fleet.py::_codename_changed": Door(RLXS, "a new name"),
    "services/power_saver.py::_note_to_manager": Door(RLXS, "what the power saver did"),
    "services/explainability_ops.py::put_back_project_key": Door(RLXS, "a key put back"),
    "services/captain/actions.py::_audit": Door(RLXS, "what the captain did"),
    "services/captain/actions.py::_note": Door(RLXS, "the captain's own, to nobody by name"),
    "services/mcp_server.py::note_add.run": Door(RLXS, "an agent's note"),
    "cli/ui/app.py::FleetApp.on_doctor_view_ask_manager.ask": Door(
        RLXS, "a finding of the doctor's, which they pressed Ask manager for"
    ),
    "services/questions.py::_tell": Door(RLXS, "that an agent asks in its window"),
    "services/held_wakes.py::_tell": Door(RLXS, "that an agent cannot be woken, and why"),
    "services/captain/actions.py::_wololo": Door(RLXS, "the task the captain moved to it"),
    "services/captain/actions.py::_press": Door(RLXS, "the captain's one key at a dialog"),
    "services/fleet.py::PlacedPane.press": Door(RLXS, "a dialog's own key: no text"),
    "services/fleet.py::PlacedPane.erase": Door(RLXS, "Backspace, over what was not sent"),
    # with a task that is moved
    "cli/task.py::done": Door(ON_A_TASK, "`task done --note`"),
    "cli/task.py::review": Door(ON_A_TASK, "`task review --note`"),
    "cli/task.py::reopen": Door(ON_A_TASK, "`task reopen --reason`"),
    "cli/task.py::block": Door(ON_A_TASK, "`task block --reason`"),
    "services/captain/actions.py::_task": Door(ON_A_TASK, "the captain's, with a task it moves"),
    "services/captain/actions.py::_undo": Door(ON_A_TASK, "the captain's, with one it reopens"),
    "services/mcp_server.py::task_update.run": Door(ON_A_TASK, "an agent's, by its tool"),
    "services/remote_server.py::live_writes.task_done": Door(ON_A_TASK, "the phone's"),
    "services/team.py::reopen_task": Door(ON_A_TASK, "a reopen: the step itself"),
    # the steps between
    "core/tmux.py::TmuxServer.send_literal": Door(PASSES, "what is typed, as bytes"),
    "core/tmux_control.py::ControlClient.send_literal": Door(PASSES, "what is typed, as bytes"),
    "services/fleet.py::spawn": Door(PASSES, "an agent's first message"),
    "services/fleet.py::hand_off": Door(PASSES, "the one line a resumed fork starts with"),
    "services/fleet.py::tell": Door(PASSES, "a tell"),
    "services/questions.py::_go_on": Door(PASSES, "the words with a no, told once it was said"),
    "services/fleet.py::_file_note": Door(PASSES, "a tell that is filed: its agent is busy"),
    "services/fleet.py::tell.noted": Door(PASSES, "the same"),
    "services/fleet.py::_tell_a_parked_agent.filed": Door(PASSES, "the same: it was not woken"),
    "services/fleet.py::_type_at_its_start": Door(PASSES, "a first prompt that was not typed"),
    "services/managers.py::note_came": Door(PASSES, "what a note may answer"),
    "services/managers.py::tell_waits": Door(PASSES, "what is typed for an agent, until it came"),
    "services/fleet.py::_queue_message": Door(PASSES, "a tell to an agent with a queue"),
    "services/fleet.py::_typed_prompt": Door(PASSES, "a first message that is typed"),
    "services/fleet.py::type_then_enter": Door(PASSES, "delivery's own, with the fleet's pause"),
    "services/fleet.py::PlacedPane.deliver_typed": Door(PASSES, "delivery's own, of a pane"),
    "services/fleet.py::PlacedPane.type_line": Door(PASSES, "delivery's own, of a pane"),
    "services/fleet.py::_SessionDoor.hand": Door(PASSES, "handed to the session, not typed"),
    "services/captain/actions.py::_paste": Door(PASSES, "what the captain pastes"),
    "services/captain/actions.py::_tell": Door(PASSES, "what the captain tells"),
    "services/captain/actions.py::_ask_manager": Door(PASSES, "what the captain asks"),
    "services/captain/brain.py::_type": Door(PASSES, "a line for the captain"),
    "services/delivery.py::paste": Door(PASSES, "the one step: it marks what nobody has"),
    "services/delivery.py::deliver_typed": Door(PASSES, "typed, and the turn waited for"),
    "services/delivery.py::type_then_enter": Door(PASSES, "typed, and one Enter"),
    "services/delivery.py::write_prompt_file": Door(PASSES, "a first message for the launch"),
    "services/team.py::words_at_a_shell": Door(AT_A_SHELL, "the rule itself"),
    "cli/fleet.py::_words_of": Door(AT_A_SHELL, "the rule, for the fleet's commands"),
    "core/prompt_origin.py::now_part_of": Door(PASSES, "their words in a line of rlx's"),
    "core/prompt_origin.py::mark_origin": Door(PASSES, "the marker keeps whose they are"),
}
"""Where words get to an agent's prompt, by the module and the function."""

TYPES = frozenset(
    {
        "paste", "send_literal", "type_line", "deliver_typed", "type_then_enter", "hand",
        "_queue_message", "queue_args", "write_prompt_file", "mark_origin", "_passed_on",
        "add_note", "_file_note", "send_keys", "send_bytes",
        "finish_task", "review_task", "reopen_task", "block_task",
    }
)  # fmt: skip
"""What puts words before an agent, at its prompt or on its board, or says of them that rlx did;
the keys that answer a dialog; and what is written with a task that is moved, which its agent or its
manager reads. A line of rlx's that is written without ``team.add_note`` answers nothing:
``note_came`` is not asked."""
TELLS = frozenset({"fleet.tell", "fleet_service.tell"})
SAYS_THEIRS = frozenset({"persons_words", "words_at_a_shell", "_words_of"})
ASKS = frozenset({"are_persons", "now_part_of"})


@functools.cache
def _calls() -> dict[str, frozenset[str]]:
    """Every function under ``src/aisquare``, by its module, with what it calls: ``name``, and
    ``module.name`` too, where it is called so or is its module's own."""
    found: dict[str, set[str]] = {}

    def visit(node: ast.AST, rel: str, where: str) -> None:
        for child in ast.iter_child_nodes(node):
            inner = where
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                inner = f"{where}.{child.name}" if where else child.name
            if isinstance(child, ast.Call):
                called, into = child.func, found.setdefault(f"{rel}::{where}", set())
                if isinstance(called, ast.Name):
                    into |= {called.id, f"{Path(rel).stem}.{called.id}"}
                elif isinstance(called, ast.Attribute):
                    into.add(called.attr)
                    if isinstance(called.value, ast.Name):
                        into.add(f"{called.value.id}.{called.attr}")
            visit(child, rel, inner)

    for path in sorted(SRC.rglob("*.py")):
        visit(ast.parse(path.read_text(encoding="utf-8")), path.relative_to(SRC).as_posix(), "")
    return {place: frozenset(names) for place, names in found.items()}


def _callers(names: frozenset[str]) -> set[str]:
    return {place for place, called in _calls().items() if called & names}


def test_every_place_that_types_to_an_agent_says_whose_words_they_are() -> None:
    found = _callers(TYPES | TELLS | SAYS_THEIRS | ASKS)
    assert sorted(found - set(RLX_TYPES)) == [], (
        "words reach an agent here: add a line to RLX_TYPES that says whose they are, and wrap "
        "what a person writes in prompt_origin.persons_words"
    )
    assert sorted(set(RLX_TYPES) - found) == [], "no longer a way in"


def test_each_way_for_an_agents_text_asks_whether_it_reads_as_a_persons() -> None:
    """Where another agent's text is typed at a manager's prompt or Bossman's (``tell_waits``) it is
    asked first whether it reads as what Bossman passes on. ``fleet.tell`` asks for whoever calls
    it, but for the two commands, which have asked (``bossman.passed_on``): ``fleet tell``, and
    ``fleet dismiss --question``, the only one to call what tells its words."""
    asks = _callers(frozenset({"refuse_as_signed", "refuse_what_reads_as_signed"}))
    assert {"cli/fleet.py::spawn", "services/fleet.py::attach_persona"} <= asks, "before they start"
    step = "services/fleet.py::_queue_message"
    assert _callers(frozenset({"tell_waits"})) - asks == {step}
    assert _callers(frozenset({"_queue_message"})) <= asks, "a step of one that asks"
    has_asked = [
        path.relative_to(SRC).as_posix()
        for path in sorted(SRC.rglob("*.py"))
        for call in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(call, ast.Call)
        and ast.unparse(call.func) in {*TELLS, "tell"}
        and any(word.arg in ("passed_on", None) for word in call.keywords)
    ]
    assert has_asked == ["cli/fleet.py", "services/questions.py"]
    assert "bossman.passed_on" in _calls()["cli/fleet.py::tell"]
    assert _callers(frozenset({"_go_on"})) == {"services/questions.py::answer_no"}
    assert _callers(frozenset({"answer_no"})) == {"cli/fleet.py::_say_no"}
    assert "bossman.passed_on" in _calls()["cli/fleet.py::_say_no"]


def test_only_what_a_person_writes_says_so() -> None:
    """The other way round: a door listed as theirs says it, and one that is not does not."""
    theirs = {place for place, door in RLX_TYPES.items() if door.whose in (PERSONS, AT_A_SHELL)}
    assert _callers(SAYS_THEIRS) == theirs
    asks_who_runs_it = _callers(frozenset({"words_at_a_shell", "_words_of", "read_by_an_agent"}))
    at_a_shell = {place for place, door in RLX_TYPES.items() if door.whose == AT_A_SHELL}
    assert at_a_shell <= asks_who_runs_it
    assert not (theirs - at_a_shell) & asks_who_runs_it


@pytest.mark.parametrize("by", [prompt_origin.HUMAN, prompt_origin.AGENT])
def test_a_text_that_nobody_spoke_for_is_no_persons(
    by: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What a new place would type, before it has a line here."""
    monkeypatch.setattr(TmuxServer, "paste", lambda *_: None)
    with prompt_origin.sent_by(by):
        delivery.paste(TmuxServer("none"), "%1", "Yes, do.", agent="claude-code")
    assert prompt_origin.began_by("Yes, do.") == (f"{by}:tell", False)
    assert prompt_origin.began_by("Yes, do.") == ("human:typed", True), "typed, it reads so"


# --- each agent program's own ways --------------------------------------------------------------

TYPED = "typed or pasted at its prompt"
COMMAND = "a slash command"
SCHEDULE = "its own schedule: a loop, a cron"
MISSED = "a run of its schedule that it missed"
NOTICE = "its notice of a background task that ended"
SESSION = "another session's message"
UNKNOWN = "a way that nobody has looked at"
WAYS = (TYPED, COMMAND, SCHEDULE, MISSED, NOTICE, SESSION, UNKNOWN)

TEXT = "Yes, do."
AT = datetime(2026, 12, 25, 4, 43, tzinfo=UTC)
Record = dict[str, Any]


class Own(NamedTuple):
    """How a prompt comes in one of an agent program's own ways."""

    theirs: bool
    records: tuple[Record, ...] = ()
    """What its transcript then holds."""
    prompt: str = TEXT
    """What its hook is given."""


def _claude(theirs: bool, how: Any, text: str = TEXT, prompt: str = TEXT) -> Own:
    return Own(theirs, (started(text, how, AT),), prompt)


def _kimi(theirs: bool, kind: str) -> Own:
    record = {
        "type": "turn.prompt",
        "agentId": "main",
        "time": int(AT.timestamp() * 1000),
        "input": [{"type": "text", "text": TEXT}],
        "origin": {"kind": kind},
    }
    return Own(theirs, (record,))


def _opencode(theirs: bool, given: Record | None = None, text: str = TEXT) -> Own:
    """A message as rlx's plugin writes it to the session's journal, once its hook has passed."""
    ident, item = "msg_1", {"text": text, **({"metadata": given} if given else {})}
    records: tuple[Record, ...] = (
        {"type": "queued", "id": ident, "item": {"kind": "prompt", **item}},
        {"type": "turn", "state": "began"},
        {"type": "prompt", "id": ident, **item},
    )
    after = AT + timedelta(seconds=0.4)
    return Own(theirs, tuple({**one, "timestamp": after.isoformat()} for one in records), text)


_ANOTHERS = f'<cross-session-message from="api">\n{TEXT}\n</cross-session-message>'
_ENDED = "<task-notification>\nthe build is done\n</task-notification>"
_NEW = {**started(TEXT, "typed", AT), "turnOrigin": "something_new"}

ITS_OWN: dict[str, dict[str, Own | str]] = {
    "claude-code": {
        TYPED: _claude(True, "typed"),
        COMMAND: _claude(True, "typed", "<command-name>/check</command-name>", "/check"),
        SCHEDULE: Own(False, (fires(TEXT, AT), started(TEXT, "schedule", AT))),
        MISSED: "it is not known to say so; if it does, by a word of its own, which is no person's",
        NOTICE: _claude(False, "notice", _ENDED, _ENDED),
        SESSION: _claude(False, "peer", _ANOTHERS, _ANOTHERS),
        UNKNOWN: Own(False, (_NEW,)),
    },
    "codex": {
        TYPED: Own(True),
        COMMAND: "no prompt: its hook does not run",
        SCHEDULE: "it has none",
        MISSED: "it has none",
        NOTICE: "it starts no turn with one",
        SESSION: "it has none",
        UNKNOWN: Own(True),  # its rollout says nothing of it: its managers would wait for good
    },
    "kimi": {
        TYPED: _kimi(True, "user"),
        COMMAND: _kimi(True, "plugin_command"),
        SCHEDULE: _kimi(False, "cron_job"),
        MISSED: _kimi(False, "cron_missed"),
        NOTICE: "its hook does not run: that turn has no row, and is nobody's",
        SESSION: "it has none",
        UNKNOWN: _kimi(True, "something_new"),
    },
    "opencode": {
        TYPED: _opencode(True),
        COMMAND: _opencode(True, text="Review the uncommitted changes."),
        SCHEDULE: "a note, for which its hook does not run (rlx has it switched off)",
        MISSED: "the same",
        NOTICE: "a note too: that turn is nobody's",
        SESSION: _opencode(False, {"origin": {"sessionID": "ses_other"}}),
        UNKNOWN: _opencode(False, {"source": "something_new"}),
    },
}
"""Each agent program's own ways, or why it has none. A prompt that rlx typed is found by its
marker first and never comes here (:data:`RLX_TYPES`)."""


COMES = [
    (agent, way)
    for agent, ways in ITS_OWN.items()
    for way, own in ways.items()
    if isinstance(own, Own)
]


def test_every_agent_program_has_a_line_for_every_way() -> None:
    assert set(ITS_OWN) == set(agent_adapters._ADAPTERS), "say how prompts come to a new agent"
    for agent, ways in ITS_OWN.items():
        assert tuple(ways) == WAYS, agent
    news = {NOTICE: "task", SCHEDULE: "cron_job", MISSED: "cron_missed"}
    assert set(news.values()) == kimi_transcript._NOTICES, "Kimi Code's news has a line each"


@pytest.mark.parametrize(("agent", "way"), COMES)
def test_a_prompt_that_came_in_its_own_way(agent: str, way: str, tmp_path: Path) -> None:
    own = ITS_OWN[agent][way]
    assert isinstance(own, Own)
    talk = tmp_path / "talk.jsonl"
    writes(talk, *own.records)
    assert _theirs(agent, own.prompt, talk) is own.theirs


def _theirs(agent: str, prompt: str, talk: Path | None) -> bool:
    notice = prompt_origin.only_task_notifications(prompt)
    if not prompt_origin.began_by(prompt, notice=notice).theirs:
        return False
    adapter = agent_adapters.recorded_adapter(agent)
    assert adapter is not None and adapter.transcript_reader is not None
    ran = AT + timedelta(seconds=0.2)
    said = adapter.transcript_reader.who_typed(talk, ran, 0)
    return said.by_a_person is True


def _rollout(text: str, at: datetime) -> Record:
    """A ``user`` message as Codex writes it to its rollout."""
    content = [{"type": "input_text", "text": text}]
    payload = {"type": "message", "role": "user", "content": content}
    return {"timestamp": stamp(at), "type": "response_item", "payload": payload}


@pytest.mark.parametrize(
    ("agent", "record"),
    [
        ("claude-code", lambda text, at: started(text, "typed", at)),
        ("codex", _rollout),
        (
            "kimi",
            lambda text, at: {
                **_kimi(True, "user").records[0],
                "time": int(at.timestamp() * 1000),
                "input": [{"type": "text", "text": text}],
            },
        ),
        (
            "opencode",
            lambda text, at: {
                **_opencode(True, text=text).records[0],
                "id": text,
                "timestamp": (at + timedelta(seconds=0.4)).isoformat(),
            },
        ),
    ],
)
def test_what_a_person_typed_is_read_back_in_their_words(
    agent: str, record: Any, tmp_path: Path
) -> None:
    """As Bossman passes them on: those of that prompt, and of no other near it."""
    talk = tmp_path / "talk.jsonl"
    others = [(AT - timedelta(minutes=1), "Not yet."), (AT + timedelta(minutes=1), "Never.")]
    writes(talk, *(record(text, at) for at, text in sorted([*others, (AT, TEXT)])))
    reader = agent_adapters.get_adapter(agent).transcript_reader
    assert reader is not None
    said = reader.who_typed(talk, AT + timedelta(seconds=0.2), 0)
    assert (said.by_a_person, said.words) == (True, TEXT)


@pytest.mark.parametrize("way", ["notice", "peer"])
def test_what_a_running_turn_takes_in_starts_none(way: Any, tmp_path: Path) -> None:
    """Of Claude Code's own ways, those that come in the middle of a turn: the turn stays whose
    it was. The others say nothing of it, and what comes ends a person's turn."""
    talk = tmp_path / "talk.jsonl"
    writes(talk, taken_in(TEXT, way, AT))
    reader = agent_adapters.get_adapter("claude-code").transcript_reader
    assert reader is not None
    assert reader.who_typed(talk, AT, 0) == Prompted(False, False, AT)


@pytest.mark.parametrize(
    ("agent", "theirs"),
    [("claude-code", False), ("codex", True), ("kimi", True), ("opencode", False)],
)
def test_a_transcript_that_cannot_be_read(agent: str, theirs: bool, tmp_path: Path) -> None:
    for talk in (None, tmp_path / "gone.jsonl"):
        assert _theirs(agent, TEXT, talk) is theirs
