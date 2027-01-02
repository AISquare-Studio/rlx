"""Kimi Code's own suggestion of the next prompt is no draft, and no window rlx starts asks for one.

Since 2.12.0 Kimi Code asks its model after each turn what the person might type next, and draws
the answer in its empty input box, where only its colour says that nobody typed it. Read as plain
text, the box held a half-typed line: ``fleet tell`` was refused, a note woke nobody, a stop
killed the window without ``/exit``. Each screen here was drawn by the real 2.12.0
(``tests/fixtures/agent_screens/kimi_suggestion.json``), the suggestion beside every draft it could
be taken for; ``tests/test_kimi_native.py`` runs the whole way with the real program.
"""

from __future__ import annotations

import dataclasses
import json
import tomllib
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from aisquare.core import agents, claude_accounts
from aisquare.core.agent_adapters import adapters, get_adapter, kimi, kimi_config, kimi_screen
from aisquare.core.agent_adapters.types import plain_rows, screen_of
from aisquare.core.sgr import runs
from aisquare.models import FleetAgent
from aisquare.services import delivery, hooks, pane_idle, remote_needs, remote_server, tmux_panes
from aisquare.services import fleet as fleet_service
from aisquare.services.captain import brain
from aisquare.services.captain import screen as pane_screen

FIXTURES = Path(__file__).parent / "fixtures" / "agent_screens"
SCREENS: dict[str, Any] = json.loads((FIXTURES / "kimi_suggestion.json").read_text("utf-8"))
SHOWN: dict[str, dict[str, Any]] = {shown["what"]: shown for shown in SCREENS["screens"]}
SUGGESTED = [what for what in SHOWN if what.endswith("its suggestion")]
SUGGESTING = [what for what in SHOWN if "its suggestion" in what or "longer than its box" in what]
TYPED = [what for what in SHOWN if what.endswith(": the same words typed")]
WORDS = "run the tests now"
NOW = datetime.now(UTC)


def _rows(what: str) -> list[str]:
    rows: list[str] = SHOWN[what]["rows"]
    return rows


def _agent() -> FleetAgent:
    return FleetAgent(
        id="agt-1", project_id="prj", label="coder-1", role="coder", pane_id="%1",
        cwd=Path("/work/repo"), agent="kimi", created_at=NOW,
    )  # fmt: skip


def _server(rows: list[str]) -> Any:
    """A tmux server whose pane shows ``rows``: with their escapes, or as plain text."""
    return SimpleNamespace(
        capture=lambda pane_id: SimpleNamespace(lines=rows),
        screen_text=lambda pane_id: plain_rows(rows),
    )


def _pane(rows: list[str]) -> Mock:
    pane = Mock(door=None)
    pane.captured.return_value = rows
    pane.screen.return_value = plain_rows(rows)
    return pane


# --- the reader ----------------------------------------------------------------------------------


@pytest.mark.parametrize("what", sorted(SHOWN))
def test_its_box_reads_empty_where_nobody_typed_and_held_where_somebody_did(what: str) -> None:
    """Every recorded box, in both themes, on 24-bit and 256 colours, with the focus and without:
    its suggestion, one longer than the box too, is an empty box, and no draft is one, whatever
    the cursor stands on, a blank first, a command, a skill, and the very words it suggested."""
    shown, screen = SHOWN[what], screen_of(get_adapter("kimi"))
    plain = screen.plain(shown["rows"])

    assert (kimi_screen.input_text(shown["rows"]) == "") is shown["empty"]
    assert (kimi_screen.composer_text(plain) == "") is shown["empty"]
    if "a command" not in what and "a skill" not in what:  # their menu may stand under the box
        assert screen.at_empty_prompt(plain) is shown["empty"]
    assert screen.ready(plain) <= shown["empty"]


def test_the_recordings_hold_both_what_it_suggests_and_what_reads_the_same_as_plain_text() -> None:
    """The premise: as plain text a suggestion and the same words typed are one and the same box,
    so a reader that is handed plain rows cannot know."""
    assert len(SUGGESTED) == len(TYPED) == 2 and len(SUGGESTING) == 6

    def boxed(what: str) -> str:
        return " ".join(next(r for r in plain_rows(_rows(what)) if "│ >" in r).split())

    for suggested, typed in zip(SUGGESTED, TYPED, strict=True):
        assert boxed(suggested) == boxed(typed) == f"│ > {WORDS} │"


def test_a_box_of_more_than_one_row_or_none_holds_no_suggestion() -> None:
    rows = _rows(SUGGESTED[0])
    at = next(n for n, row in enumerate(rows) if WORDS in row and "│" in row)
    taller = [*rows[: at + 1], rows[at].replace(" > ", "   "), *rows[at + 1 :]]
    assert kimi_screen.plain_rows(taller) == plain_rows(taller), "both rows are somebody's"
    for none in ([], ["", ""], rows[:at], ["\x1b[38;5;242mrun the tests now\x1b[39m"]):
        assert kimi_screen.plain_rows(none) == plain_rows(none)


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize(
    ("drawn", "suggested"),
    [
        (f"<C>{WORDS}<E>", True),
        (f"\x1b[1m<C>{WORDS}<E>\x1b[22m", False),  # bold, as a command is
        (f"\x1b[7m<C>{WORDS}<E>\x1b[27m", False),  # reversed
        (f"\x1b[48;5;236m<C>{WORDS}<E>\x1b[49m", False),  # on a ground
        (f"<C>{WORDS}<E> and more", False),  # more in no colour
        (f"<C>{WORDS}<E>\x1b[38;5;9m and more<E>", False),  # more in another
        (WORDS, False),
    ],
    ids=["as drawn", "bold", "reversed", "on a ground", "more plain", "more coloured", "plain"],
)
def test_what_is_drawn_in_any_other_way_is_somebodys(
    theme: str, drawn: str, suggested: bool
) -> None:
    """No screen recorded so far: a later Kimi Code's, or a theme's. In doubt it is a draft, which
    keeps a message out for now; a draft taken for a suggestion would be typed into."""
    rows = list(_rows(next(what for what in SUGGESTED if theme in what)))
    at = next(n for n, row in enumerate(rows) if WORDS in row and "│" in row)
    before, after = rows[at].split(WORDS)
    colour = before[before.rindex("\x1b[38") :]
    assert after.startswith("\x1b[39m"), "the recorded run ends where its colour does"
    said = drawn.replace("<C>", colour).replace("<E>", "\x1b[39m")
    rows[at] = before.removesuffix(colour) + said + after.removeprefix("\x1b[39m")
    assert (kimi_screen.input_text(rows) == "") is suggested
    assert (kimi_screen.plain_rows(rows) != plain_rows(rows)) is suggested, "a draft stays whole"


def test_every_other_agents_rows_are_the_same_rows_without_their_escapes() -> None:
    rows = _rows(SUGGESTED[0])
    others = [adapter for adapter in adapters() if adapter.id != "kimi"]
    assert {adapter.id for adapter in others} >= {"claude-code", "codex"}
    for adapter in others:
        assert screen_of(adapter).plain(rows) == pane_screen.strip_escapes(rows)
        unread = Mock(side_effect=AssertionError("its colours are not asked for"))
        assert screen_of(adapter).rows_now(lambda: ["a row"], unread) == ["a row"]


def test_the_runs_of_a_row_say_what_is_in_force_in_each() -> None:
    row = "a\x1b[1;38;5;9mb\x1b[39mc\x1b[0m\x1b[48;2;1;2;3md\x1b[49;7me\x1b[27mf"
    assert runs(row) == [
        ("a", {}),
        ("b", {"1": "1", "38": "38;5;9"}),
        ("c", {"1": "1"}),
        ("d", {"48": "48;2;1;2;3"}),
        ("e", {"7": "7"}),
        ("f", {}),
    ]
    assert runs("") == [] and runs("plain") == [("plain", {})]


# --- each of rlx's looks at the box --------------------------------------------------------------

_LOOKS: dict[str, Callable[[list[str]], bool]] = {
    "a tell and a wake": lambda rows: fleet_service._at_its_prompt(
        _pane(rows), _agent(), None, "waiting", NOW
    ),
    "a stop types its exit command": lambda rows: (
        fleet_service._exit_withheld(_pane(rows), _agent()) is None
    ),
    "a stop after a dialog's own key": lambda rows: (
        fleet_service._dismissed(_pane(rows), _agent(), "why")[1] is None
    ),
    "a start seen without a hook": lambda rows: fleet_service._started_on_its_screen(
        _pane(rows), get_adapter("kimi")
    ),
    "a typed message's box": lambda rows: delivery._box_reader("kimi").composer(rows) == "",
    "ready for a line": lambda rows: pane_screen.ready(_agent(), rows),
    "its prompt drawn": lambda rows: pane_screen.drawn(_agent(), rows),
    "the quiet tick": lambda rows: pane_idle.box_idle_in(_agent(), rows),
    "the captain's look": lambda rows: pane_screen.drawn(
        _agent(), brain._pane_text(_agent(), _server(rows))
    ),
    "a phone's card": lambda rows: remote_needs._needs_undrawn(Mock(agent=_agent()), rows),
}


@pytest.fixture(autouse=True)
def _no_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = iter(range(10_000))
    monkeypatch.setattr(fleet_service, "_sleep", lambda seconds: None)
    monkeypatch.setattr(fleet_service, "_monotonic", lambda: float(next(clock)))


@pytest.mark.parametrize("look", sorted(_LOOKS))
@pytest.mark.parametrize("theme", ["dark", "light"])
def test_each_look_takes_a_suggestion_for_an_empty_box_and_a_draft_for_a_draft(
    look: str, theme: str
) -> None:
    assert _LOOKS[look](_rows(f"{theme}: its empty prompt, fresh"))
    assert _LOOKS[look](_rows(f"{theme}: its suggestion"))
    assert not _LOOKS[look](_rows(f"{theme}: the same words typed"))
    assert not _LOOKS[look](_rows(f"{theme}: the suggestion taken with Tab"))


def test_a_key_that_exits_an_empty_prompt_is_asked_for_over_a_suggestion_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No key of Kimi Code's exits it on one press today; an agent's that has one, asked here."""
    able = get_adapter("kimi").capabilities
    able = dataclasses.replace(able, one_press_exits=frozenset({"C-d"}))
    monkeypatch.setattr(kimi.KimiAdapter, "capabilities", able)

    def asks(what: str) -> bool:
        server = _server(_rows(what))
        key = remote_server.remote_one_press_exit(server, _agent(), ["C-d"], label="coder-1")
        return key is not None

    assert [asks(what) for what in SUGGESTED + TYPED] == [True, True, False, False]


def test_remotes_snapshot_reads_a_suggestion_as_its_empty_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What Remote's actions go by: rows read off the screen, asked for with their colours."""
    monkeypatch.setattr(remote_needs, "_needs_pane_now", lambda server, agent, now: (True, True))
    status = Mock(agent=_agent(), state="waiting")

    def says(what: str) -> bool | None:
        monkeypatch.setattr(remote_needs, "_needs_pane_server", lambda _: _server(_rows(what)))
        snap = remote_needs._needs_snapshot(Mock(), status, None, (), NOW)
        return remote_needs._needs_screen_drawn(snap)

    assert [says(what) for what in SUGGESTED] == [False, False]
    assert [says(what) for what in TYPED] == [True, True]


def test_a_turns_end_and_adopt_read_a_suggestion_as_its_empty_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def shows(rows: list[str]) -> str:
        monkeypatch.setattr(fleet_service, "server_of", lambda agent: _server(rows))
        return hooks._pane_shows(_agent())

    plan: Any = SimpleNamespace(conversation=SimpleNamespace(agent="kimi"))
    pane: Any = SimpleNamespace(pane_id="%1", where="its pane")
    monkeypatch.setattr(delivery, "human_typing", lambda *a, **k: False)
    for suggested, typed in zip(SUGGESTED, TYPED, strict=True):
        assert shows(_rows(suggested)) == "idle" and shows(_rows(typed)) == "unknown"
        tmux_panes._refuse_unless_at_its_prompt(pane, plan, _server(_rows(suggested)))
        with pytest.raises(tmux_panes.PaneRefused):
            tmux_panes._refuse_unless_at_its_prompt(pane, plan, _server(_rows(typed)))


@pytest.mark.parametrize("what", SUGGESTING)
def test_who_reads_its_pane_as_text_is_told_that_nobody_typed_it(what: str) -> None:
    """``fleet peek`` and the captain's look: as plain text it read as words typed and not sent."""
    rows = _rows(what)
    shown = pane_screen.pane_as_text(_agent(), rows)
    assert shown.unread is None and len(shown.rows) == len(rows)
    [said] = [row for row in shown.rows if "Kimi Code suggests" in row]
    words = plain_rows([rows[shown.rows.index(said)]])[0].strip(" │").removeprefix(">").strip()
    assert said.strip().startswith(f'│ > (Kimi Code suggests: "{words}", not typed)')


@pytest.mark.parametrize("what", sorted(set(SHOWN) - set(SUGGESTING)))
def test_a_pane_with_no_suggestion_is_shown_as_it_is(what: str) -> None:
    rows = _rows(what)
    assert pane_screen.pane_as_text(_agent(), rows).rows == [
        pane_screen.PANE_ESCAPES.sub("", row).rstrip() for row in rows
    ]


# --- the setting ---------------------------------------------------------------------------------

THEIRS = '# mine\ndefault_model = "k"\n\n[providers.x]\ntype = "openai"\n'


def _launch(home: Path) -> Any:
    part = get_adapter("kimi").fleet_settings(home, [])
    return get_adapter("kimi").settings_layer(
        part.settings, home / "unused", home=home, env={}, cwd=home
    )


def _config(home: Path) -> dict[str, Any]:
    return tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))


@pytest.fixture
def home(fake_home: Path) -> Path:
    """The home of a Kimi Code account that rlx made."""
    return claude_accounts.create_account("kimi").config_dir


@pytest.mark.parametrize("theirs", [None, THEIRS, THEIRS.replace("\n", "\r\n"), "[x]\ny = 1\n"])
def test_a_launch_switches_the_suggestion_off_and_a_disconnect_gives_the_file_back(
    home: Path, theirs: str | None
) -> None:
    """One line before the person's own first table, marked as rlx's, the rest as it was; a second
    launch adds none, and names no line of rlx's own as the person's; a disconnect takes it out,
    byte for byte."""
    file = home / "config.toml"
    if theirs is not None:
        file.write_bytes(theirs.encode())
    assert agents.install_hooks("kimi", home)
    before = {**_config(home)}
    _launch(home)
    once = file.read_bytes()
    again = _launch(home)

    assert again.notes == (), "its own lines from the launch before are nobody's choice"
    assert file.read_bytes() == once
    off = {"disable_feedback_survey": True, "prompt_prediction": {"enabled": False}}
    assert _config(home) == {**before, **off}
    [line] = [row for row in once.decode().splitlines() if "prompt_prediction" in row]
    assert line == f"prompt_prediction = {{ enabled = false }}  # {kimi_config.LAUNCH_MARK}"
    assert agents.remove_hooks("kimi", home)
    assert (file.read_bytes() if file.exists() else None) == (
        theirs.encode() if theirs is not None else None
    )


@pytest.mark.parametrize(
    "theirs",
    [
        "[prompt_prediction]\nenabled = true\n",
        "prompt_prediction = { enabled = true }\n",
        "prompt_prediction.enabled = true\n",
        "[promptPrediction]\nenabled = true\n",
    ],
)
def test_a_persons_own_word_for_the_suggestion_stays(home: Path, theirs: str) -> None:
    """However they spell it, as Kimi Code reads each: nothing is put beside it, which would be
    the same setting twice, no valid file any more; and the launch says what it left."""
    file = home / "config.toml"
    file.write_text(theirs, encoding="utf-8")
    part = _launch(home)

    [(_, kept)] = kimi_config.spellings(_config(home), "promptPrediction")
    assert kept == {"enabled": True}
    assert any("prompt_prediction is left as" in note for note in part.notes)
    defaults = kimi.CONFIG_DEFAULTS
    assert kimi_config.without_defaults(file.read_text(encoding="utf-8"), defaults) == theirs


def test_the_persons_own_kimi_code_keeps_its_suggestions(tmp_path: Path) -> None:
    """With no Kimi Code account of rlx's, rlx runs on ``~/.kimi-code``, the home of every
    ``kimi`` they start themselves (the review of KM1): no launch writes into its
    ``config.toml``, where each line would change what they see there."""
    own = tmp_path / ".kimi-code"
    own.mkdir()
    (own / "config.toml").write_text(THEIRS, encoding="utf-8")
    assert _launch(own).notes == ()
    assert (own / "config.toml").read_text(encoding="utf-8") == THEIRS


def test_a_line_of_rlxs_that_a_person_changed_is_theirs(home: Path) -> None:
    _launch(home)
    file = home / "config.toml"
    changed = file.read_text(encoding="utf-8").replace("enabled = false", "enabled = true")
    file.write_text(changed, encoding="utf-8")
    [note] = _launch(home).notes
    assert "prompt_prediction is left as" in note, "theirs is named, rlx's own lines are not"
    assert file.read_text(encoding="utf-8") == changed
    kept = kimi_config.without_defaults(changed, kimi.CONFIG_DEFAULTS)
    assert tomllib.loads(kept) == {"prompt_prediction": {"enabled": True}}
