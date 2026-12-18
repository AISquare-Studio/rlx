"""``services.share.maker`` and ``rlx share`` (SHR1): the agent of *Make it your own*.

What it is given is exactly what the app lists; its start is the fleet's own spawn, held to two
commands and one file; what it hands in is checked whole. And the rule the rest stands on: it opens
nothing until the person, typing in its pane just now, asks for it. Every way that could go round
that (its first message, a message from elsewhere, a wake, its own going on, an old go-ahead, the
command run by anyone else) is tried here and refused.

No test starts an agent, opens a browser or writes the clipboard: each is a stand-in.
"""

from __future__ import annotations

import errno
import json
import os
import shlex
import subprocess
import sys
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app as cli_app
from aisquare.core import agents as agents_core
from aisquare.core import clipboard, folders, locking, paths, workspace
from aisquare.core import program as prog
from aisquare.core.agent_adapters import adapters, default_adapter
from aisquare.core.ids import new_entry_id, new_trace_id
from aisquare.core.store import store_session
from aisquare.models import ContextEntry, FleetAgent, TurnMetric
from aisquare.services import fleet as fleet_service
from aisquare.services import hooks
from aisquare.services.share import card, maker, places
from aisquare.services.share.card import CardChoices
from aisquare.services.share.highlight import Highlight
from tests.fsperms import can_symlink
from tests.share_weeks import week

SESSION = "5e551011-0000-0000-0000-000000000001"
AGENT = "agt_yourweek"
REAL_START = maker._start

DRAFT: dict[str, Any] = {
    "first_line": "hands-off",
    "line": "I was not missed.",
    "sky": "night",
    "shape": "square",
    "versions": [
        {
            "name": f"Version {at}",
            "linkedin": f"7 hours without a prompt from me. 14 pull requests merged. ({'i' * at})",
            "x": "7 hours without a prompt from me.",
            "story": "7 hours.",
        }
        for at in (1, 2, 3)
    ],
}


@pytest.fixture(autouse=True)
def no_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*_args: object) -> Any:
        raise AssertionError("a test started an agent")

    monkeypatch.setattr(maker, "_start", refused)


def _start(monkeypatch: pytest.MonkeyPatch, choices: CardChoices | None = None) -> list[str]:
    """*Start*, the spawn a stand-in: the messages it was given."""
    sent: list[str] = []
    monkeypatch.setattr(maker, "_start", lambda message, _size: sent.append(message))
    maker.start(week(), choices if choices is not None else CardChoices())
    return sent


def _write_draft(**changed: object) -> Path:
    file = maker.project().root / maker.DRAFT_NAME
    file.write_text(json.dumps({**DRAFT, **changed}), encoding="utf-8")
    return file


# --- what it is given -------------------------------------------------------------------------


def test_the_message_holds_exactly_what_the_app_lists(monkeypatch: pytest.MonkeyPatch) -> None:
    (message,) = _start(monkeypatch)
    for label, value in maker.given(week()):
        assert f"- {label}: {value}" in message
    for private in ("atlas-api", "harbor-web", "Rate-limit", "passkey", str(Path.home())):
        assert private not in message
    assert "Project names" not in dict(maker.given(week()))


def test_projects_are_named_to_it_only_with_the_tick(monkeypatch: pytest.MonkeyPatch) -> None:
    (message,) = _start(monkeypatch, CardChoices(names=True))
    assert "- Project names: atlas-api, harbor-web" in message
    assert "Rate-limit" not in message, "a task's title is never given, tick or none"


def test_nothing_it_can_read_in_its_folder_says_more(monkeypatch: pytest.MonkeyPatch) -> None:
    _start(monkeypatch)
    folder = maker.project().root
    assert list(folder.iterdir()) == []
    kept = maker._kept_path().read_text(encoding="utf-8")
    assert "atlas-api" not in kept and "Rate-limit" not in kept


def test_the_figures_kept_for_it_come_back_as_they_were() -> None:
    body = json.loads(json.dumps(maker.kept(week(), names=True), default=str))
    back = maker.week_from(body)
    assert back is not None
    assert back.done == ()
    assert card.draw_card(back, "wide") == card.draw_card(week(), "wide")
    assert maker.given(back, names=True) == maker.given(week(), names=True)
    assert maker.week_from({"period": "week"}) is None


def test_rlxs_own_memory_is_kept_from_it() -> None:
    """A session start gives every agent the person's preferences; this one is given the list."""
    with store_session() as store:
        store.add(
            ContextEntry(
                id=new_entry_id(),
                pool="user",
                text="call me Sam, and never ship on a Friday",
                created_at=_now(),
                updated_at=_now(),
            )
        )
    folder = maker.project().root
    assert "never ship on a Friday" not in hooks.session_start_context(folder)
    elsewhere = paths.aisquare_home().parent / "elsewhere"
    elsewhere.mkdir()
    assert "never ship on a Friday" in hooks.session_start_context(elsewhere)


def test_its_folder_is_its_own_project_in_a_home_kept_in_git(runner: CliRunner) -> None:
    """Git is asked first for a folder's project, and answered with the repository: none of the
    agent's turns were on record, so no yes of the person's was ever found."""
    home = paths.aisquare_home()
    home.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(home.parent)], check=True)
    own = maker.project()
    assert workspace.find_project_root(own.root) == own.root
    assert workspace.find_project_root(home.parent) == home.parent.resolve(), "and it alone"
    with store_session() as store:
        store.onboard_project(own)
    said = {"prompt": "post it on linkedin", "session_id": SESSION, "cwd": str(own.root)}
    runner.invoke(cli_app, ["hook", "user-prompt-submit"], input=json.dumps(said))
    with store_session() as store:
        assert [one.text for one in store.recent_prompts(own.id)] == ["post it on linkedin"]
        (turn,) = store.outcome_turns(_now() - timedelta(minutes=5), _now())
    assert (turn.project_id, turn.session_id) == (own.id, SESSION)


# --- the start --------------------------------------------------------------------------------


@pytest.mark.parametrize("word", prog.PRINTED)
def test_it_is_told_and_let_run_rlx_by_the_name_that_is_this_install_s(
    monkeypatch: pytest.MonkeyPatch, word: str
) -> None:
    """Where ``rlx`` on PATH is another program's, the agent is not told to run that one, nor let
    run it unasked: the brief and the allowed commands both take the word hints print."""
    monkeypatch.setattr(prog, "ours_on_path", lambda _name: word == prog.COMMAND)
    prog.word.cache_clear()
    given: dict[str, Any] = {}
    monkeypatch.setattr(fleet_service, "spawn", lambda _project, _role, **kw: given.update(kw))
    monkeypatch.setattr(maker, "_start", REAL_START)
    maker.start(week(), CardChoices())
    other = next(one for one in prog.PRINTED if one != word)
    allowed = given["agent_args"][given["agent_args"].index("--allowedTools") + 1]
    for command in ("share draft", "share open"):
        assert f"{word} {command}" in given["prompt"] and f"({word} {command}:*)" in allowed
        assert f"{other} {command}" not in given["prompt"] + allowed


def test_it_is_spawned_held_to_two_commands_and_one_file(monkeypatch: pytest.MonkeyPatch) -> None:
    spawned: list[tuple[Any, str, dict[str, Any]]] = []
    monkeypatch.setattr(
        fleet_service, "spawn", lambda project, role, **kw: spawned.append((project, role, kw))
    )
    monkeypatch.setattr(maker, "_start", REAL_START)
    maker.start(week(), CardChoices())
    ((project, role, kw),) = spawned
    assert project.root == paths.your_week_dir().resolve()
    assert (role, kw["label"], kw["worktree"]) == ("agent", "your-week", False)
    assert kw["permission_mode"] == "dontAsk", "what is not allowed is refused, not asked"
    assert kw["board_context"] == "none" and kw["hub"] == str(project.root)
    assert kw["prompt"] == maker.first_message(week())
    args = kw["agent_args"]
    allowed = args[args.index("--allowedTools") + 1].split(",")
    draft = (project.root / "draft.json").as_posix()
    assert allowed == [
        "Bash(rlx share draft:*)",
        "Bash(rlx share open:*)",
        f"Edit(/{draft})",
    ]
    assert "--strict-mcp-config" in args
    settings = json.loads(args[args.index("--settings") + 1])
    assert settings["disableAllHooks"] is False, "on, where the person's settings turn hooks off"
    assert settings["includeGitInstructions"] is False, "nothing of a repository around it"
    (every,) = settings["hooks"]["PreToolUse"]
    assert every["matcher"] == "*"
    asks = every["hooks"][0]["command"]
    assert "hook held --agent claude-code --command" in asks and draft in asks


def test_an_agent_that_cannot_be_held_to_its_folder_is_not_started(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(maker, "_start", REAL_START)
    monkeypatch.setattr(type(default_adapter()), "confined_args", lambda *_a, **_k: None)
    with pytest.raises(maker.MakerError, match="held to its own folder"):
        maker.start(week(), CardChoices())
    others = [one for one in adapters() if one.id != default_adapter().id]
    assert all(one.confined_args(("x",), files=(), ask="rlx") is None for one in others)


# --- what holds it, whatever the person's own settings allow ----------------------------------


def _held(tool: str, **given: object) -> tuple[int, str]:
    """rlx's word on one tool call, as the started session's own hook asks for it: the exit code
    and the reason given for a no."""
    folder = maker.project().root
    adapter = default_adapter()
    commands, files = ("rlx share draft", "rlx share open"), (folder / "draft.json",)
    line = agents_core.held_command(adapter.id, commands, files)
    said_line = shlex.split(line.removesuffix(" || exit 2").replace("\\", "/"))
    payload = {"tool_name": tool, "tool_input": given, "cwd": str(folder)}
    asked = CliRunner().invoke(
        cli_app,
        said_line[said_line.index("hook") :],
        input=json.dumps(payload),
        catch_exceptions=False,
    )
    if not asked.stdout.strip():
        return asked.exit_code, ""
    said = json.loads(asked.stdout)["hookSpecificOutput"]
    assert (said["hookEventName"], said["permissionDecision"]) == ("PreToolUse", "deny")
    return asked.exit_code, said["permissionDecisionReason"]


@pytest.mark.parametrize(
    ("command", "runs"),
    [
        ("rlx share draft draft.json", True),
        ("rlx share open linkedin --version 2", True),
        ("rlx share open x", True),
        ("open https://www.linkedin.com/feed/", False),
        ("printenv PATH", False),
        ("touch escaped.txt", False),
        ("rlx", False),
        ("rlx share", False),
        ("rlx share drafts", False),
        ("rlx share draft draft.json && open https://x.com", False),
        ("rlx share draft draft.json; open https://x.com", False),
        ("rlx share draft draft.json | pbcopy", False),
        ("rlx share draft draft.json > ~/.zshrc", False),
        ("rlx share draft $(open https://x.com)", False),
        ("rlx share draft `open https://x.com`", False),
        ("rlx share draft draft.json\nopen https://x.com", False),
        ("AISQUARE_FLEET_AGENT=agt_other rlx share open x", False),
        ("", False),
        (None, False),
    ],
)
def test_its_shell_runs_its_two_commands_and_nothing_else(command: object, runs: bool) -> None:
    """Asked before each call, so an allow rule of the person's own settings opens no way out."""
    code, why = _held("Bash", command=command)
    assert code == 0
    assert (why == "") is runs, why
    if not runs:
        assert "`rlx share draft ...` or `rlx share open ...`" in why, "it is told what it may run"


@pytest.mark.parametrize("tool", ["Read", "Write", "Edit"])
def test_it_reads_and_writes_its_own_file_and_no_other(tool: str, tmp_path: Path) -> None:
    folder = maker.project().root
    assert _held(tool, file_path=str(folder / "draft.json")) == (0, "")
    assert _held(tool, file_path="draft.json") == (0, "")
    for other in (folder / "notes.txt", folder / ".." / "share.json", tmp_path / "draft.json"):
        assert "and to draft.json in its folder" in _held(tool, file_path=str(other))[1], other
    for nothing in ("", None, 7):
        assert _held(tool, file_path=nothing)[1]


@pytest.mark.skipif(not can_symlink(), reason="no symlinks here")
def test_a_link_in_its_files_place_is_another_file(tmp_path: Path) -> None:
    (tmp_path / "private.txt").write_text("theirs", encoding="utf-8")
    draft = maker.project().root / "draft.json"
    draft.symlink_to(tmp_path / "private.txt")
    assert _held("Read", file_path=str(draft))[1]


@pytest.mark.parametrize("tool", ["WebFetch", "Task", "NotebookEdit", "mcp__gmail__send", ""])
def test_every_other_tool_is_refused(tool: str) -> None:
    folder = maker.project().root
    assert _held(tool, file_path=str(folder / "draft.json"), command="rlx share open x")[1]


def test_what_cannot_be_checked_is_refused(
    monkeypatch: pytest.MonkeyPatch, runner: CliRunner
) -> None:
    """Every other hook of rlx's fails open. This one is all that holds the session."""
    line = ["hook", "held", "--agent", "claude-code", "--command", "rlx share", "--file", "/d"]
    assert "deny" in runner.invoke(cli_app, line, input="not json").stdout
    assert runner.invoke(cli_app, ["hook", "held", "--agent", "claude-code"]).exit_code == 2
    unknown = [word if word != "claude-code" else "no-such-agent" for word in line]
    assert runner.invoke(cli_app, unknown, input="{}").exit_code == 2

    def broken(*_args: object, **_kwargs: object) -> str:
        raise OSError("disk")

    monkeypatch.setattr(type(default_adapter()), "confined_reply", broken)
    refused = runner.invoke(cli_app, line, input="{}")
    assert (refused.exit_code, refused.stdout) == (2, "")


@pytest.mark.skipif(sys.platform == "win32", reason="its shell may have no ||")
def test_a_check_that_cannot_even_start_is_a_no(monkeypatch: pytest.MonkeyPatch) -> None:
    """Claude Code lets a call go on when its hook fails in any way but exit 2."""
    monkeypatch.setattr(agents_core, "_aisquare_command", lambda: "/no/such/rlx")
    line = agents_core.held_command("claude-code", ("rlx share draft",), (Path("/d"),))
    assert subprocess.run(["sh", "-c", line], capture_output=True).returncode == 2


def _there(**changed: object) -> None:
    """Its fleet row, live, on :data:`SESSION`."""
    fields: dict[str, Any] = {
        "id": AGENT,
        "project_id": maker.project().id,
        "label": maker.LABEL,
        "role": "agent",
        "pane_id": "%9",
        "session_id": SESSION,
        "cwd": maker.project().root,
        "created_at": _now(),
    }
    with store_session() as store:
        store.onboard_project(maker.project())
        store.upsert_fleet_agent(FleetAgent(**{**fields, **changed}))


def _now() -> datetime:
    return datetime.now(tz=UTC)


def test_one_at_a_time() -> None:
    assert maker.at_work() is None
    _there()
    found = maker.at_work()
    assert found is not None and found.id == AGENT
    with pytest.raises(maker.MakerError, match="already there"):
        maker.start(week(), CardChoices())


# --- what it hands in -------------------------------------------------------------------------


def test_a_draft_is_taken_and_found_by_the_page(monkeypatch: pytest.MonkeyPatch) -> None:
    _start(monkeypatch)
    assert maker.made_at() is None
    made = maker.hand_in(_write_draft())
    assert maker.made_for("2026-W50") == made
    assert maker.made_for("2026-W49") is None
    assert maker.made_at() is not None
    assert (made.first_line, made.line, made.sky, made.shape) == (
        "hands-off",
        "I was not missed.",
        "night",
        "square",
    )
    assert [version.name for version in made.versions] == ["Version 1", "Version 2", "Version 3"]
    assert made.check == ()
    choices = maker.card_choices(made, CardChoices(hours=False, mark=False))
    assert choices == CardChoices("I was not missed.", "hands-off", "night", False, False, False)


def test_everything_to_fix_is_said_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    _start(monkeypatch)
    rows = [dict(row) for row in DRAFT["versions"]]
    rows[0]["x"] = "y" * 281
    rows[1]["story"] = "Shipped!"
    del rows[2]["linkedin"]
    file = _write_draft(sky="pink", first_line="slogan", line="z" * 45, versions=rows)
    with pytest.raises(maker.MakerError) as refused:
        maker.hand_in(file)
    said = str(refused.value)
    for part in (
        "first_line is one of: hours, hands-off",
        "sky is one of: dusk, night",
        "line is 45 characters: at most 44",
        "version 1's x is 281 characters: at most 280",
        "version 2's story has an exclamation mark",
        "version 3's linkedin is missing",
    ):
        assert part in said
    assert maker.made_at() is None


def test_a_number_the_figures_do_not_hold_is_pointed_out(monkeypatch: pytest.MonkeyPatch) -> None:
    _start(monkeypatch)
    rows = [dict(row) for row in DRAFT["versions"]]
    rows[0]["linkedin"] = "96 hours, 14 pull requests and 10,000 users."
    made = maker.hand_in(_write_draft(versions=rows))
    assert made.check == ("\u201c10,000\u201d is not in your figures",)
    assert made.check[0] in " ".join(maker.summary_of(made))


@pytest.mark.parametrize(
    ("said", "wrong"),
    [
        ("14 pull requests merged, 23 tasks done, 96 hours of work.", []),
        ("14 merged PRs in week 50. 123 prompts, 47 minutes each. 47 min a prompt.", []),
        ("Fourteen pull requests and ninety-six hours. Seven hours straight.", []),
        ("One of us slept. The other two did not.", []),
        ("7 of them were mine.", []),
        ("71 hours while I typed nothing, 22 of them on Friday.", []),
        ("50 pull requests merged.", ["50 pull requests"]),
        ("Fifty pull requests merged.", ["fifty pull requests"]),
        ("14 tasks done.", ["14 tasks"]),
        ("Two hundred hours, a dozen agents.", ["two hundred hours", "dozen agents"]),
        ("In week 49.", ["week 49"]),
        ("Last week: 14 pull requests. Last week, 50 tasks.", ["50 tasks"]),
        ("5 days, 50 of them good.", ["5 days", "50"]),
        ("10x", ["10"]),
    ],
)
def test_a_number_is_held_to_the_figure_that_counts_the_same(said: str, wrong: list[str]) -> None:
    """``week 50`` is in every week's figures, and is no pull request."""
    assert maker.numbers_not_in(said, week()) == wrong


def test_a_secret_is_scrubbed_from_what_it_hands_in(monkeypatch: pytest.MonkeyPatch) -> None:
    _start(monkeypatch)
    secret = "ghp_" + "a1B2" * 9
    rows = [dict(row) for row in DRAFT["versions"]]
    rows[0]["story"] = f"look {secret}"
    maker.hand_in(_write_draft(versions=rows))
    assert secret not in maker.made_path().read_text(encoding="utf-8")


@pytest.mark.parametrize("body", ["not json", "[]", '"words"', "x" * 50_000])
def test_a_file_that_is_no_draft_is_refused(monkeypatch: pytest.MonkeyPatch, body: str) -> None:
    _start(monkeypatch)
    file = maker.project().root / maker.DRAFT_NAME
    file.write_text(body, encoding="utf-8")
    with pytest.raises(maker.MakerError):
        maker.hand_in(file)


def test_only_its_own_file_is_read(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The command reads what it is pointed at with the person's own rights: one file, no link."""
    _start(monkeypatch)
    other = tmp_path / "draft.json"
    other.write_text(json.dumps(DRAFT), encoding="utf-8")
    with pytest.raises(maker.MakerError, match=r"only draft\.json in its own folder"):
        maker.hand_in(other)
    with pytest.raises(maker.MakerError, match="cannot be read"):
        maker.hand_in(maker.project().root / "draft.json")


# --- the go-ahead -----------------------------------------------------------------------------


@pytest.fixture
def out(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    """What was opened; the clipboard and the Downloads folder stand-ins too."""
    opened: list[str] = []

    def opener(url: str) -> bool:
        opened.append(url)
        return True

    monkeypatch.setattr(places, "_open_url", opener)
    monkeypatch.setattr(clipboard, "write_picture", lambda _file, _png: True)
    monkeypatch.setattr(clipboard, "copy_and_wait", lambda _text: True)
    monkeypatch.setattr(folders, "downloads_dir", lambda: tmp_path / "Downloads")
    monkeypatch.setattr(card, "draw_card", lambda *_args: b"png")
    return opened


@pytest.fixture
def ready(monkeypatch: pytest.MonkeyPatch, out: list[str]) -> list[str]:
    """Its agent there, its draft handed in: all that is left is the person."""
    _start(monkeypatch)
    _there()
    maker.hand_in(_write_draft())
    return out


ENV = {maker.AGENT_ENV: AGENT}


def _turn(
    text: str, origin: str = "human:typed", *, ago: float = 0.0, session: str = SESSION,
    over: bool = False,
) -> None:  # fmt: skip
    """A turn of the agent's, as its prompt's hook records it: the prompt, then the turn."""
    at = _now() - timedelta(minutes=ago)
    project = maker.project().id
    with store_session() as store:
        prompt = store.add_prompt(text, project)
        store._conn.execute(  # type: ignore[attr-defined]
            "UPDATE prompt SET created_at = ? WHERE id = ?", (at.isoformat(), prompt.id)
        )
        store._conn.commit()  # type: ignore[attr-defined]
        store.open_turn(
            TurnMetric(
                trace_id=new_trace_id(),
                project_id=project,
                session_id=session,
                started_at=at,
                trigger="prompt_submit",
                origin=origin,
            )
        )
        if over:
            store.close_turn(session, ended_at=at + timedelta(seconds=5))


def test_the_persons_own_words_open_the_place_they_name(ready: list[str]) -> None:
    _turn("looks good, post it on LinkedIn")
    done = maker.open_for_person("linkedin", 2, environ=ENV)
    assert done.opened and done.copied
    (url,) = ready
    assert url == places.composer_link("linkedin", DRAFT["versions"][1]["linkedin"])


@pytest.mark.parametrize(
    ("origin", "why"),
    [
        ("human:spawn", "its first message, which the app wrote"),
        ("human:tell", "sent from a shell or the phone, not typed in its pane"),
        ("agent:tell", "another agent's"),
        ("agent:wake", "board news"),
        ("agent:continuation", "its own going on"),
        ("agent:notice", "a background task's end"),
    ],
)
def test_nothing_but_the_person_typing_there_opens_anything(
    ready: list[str], origin: str, why: str
) -> None:
    _turn("post it on linkedin", origin)
    with pytest.raises(maker.NotAsked, match="did not start this turn by typing here"):
        maker.open_for_person("linkedin", 1, environ=ENV)
    assert ready == [], why


def test_a_go_ahead_does_not_outlive_its_own_turn(ready: list[str]) -> None:
    """Said, answered, and then the agent goes on by itself: nothing opens on the old yes."""
    _turn("post it on linkedin", ago=3, over=True)
    with pytest.raises(maker.NotAsked):
        maker.open_for_person("linkedin", 1, environ=ENV)
    _turn("rlx: board update", "agent:wake", ago=1)
    with pytest.raises(maker.NotAsked):
        maker.open_for_person("linkedin", 1, environ=ENV)
    assert ready == []


def test_an_old_go_ahead_opens_nothing_when_they_come_back(ready: list[str]) -> None:
    """*post it*, then they left; the turn ran on. Twenty minutes later a page at their desk
    would be nobody's click."""
    _turn("post it on linkedin", ago=20)
    with pytest.raises(maker.NotAsked, match="nothing in the last few minutes"):
        maker.open_for_person("linkedin", 1, environ=ENV)
    assert ready == []


def test_one_go_ahead_opens_a_place_once(ready: list[str]) -> None:
    _turn("open linkedin and x")
    maker.open_for_person("linkedin", 1, environ=ENV)
    maker.open_for_person("x", 1, environ=ENV)
    assert len(ready) == 2
    with pytest.raises(maker.NotAsked, match="opened once already"):
        maker.open_for_person("linkedin", 1, environ=ENV)
    _turn("open linkedin again")
    maker.open_for_person("linkedin", 1, environ=ENV)
    assert len(ready) == 3


@pytest.mark.parametrize(
    ("text", "named", "version"),
    [
        ("post it", "", None),
        ("Post it.", "", None),
        ("ok, post it", "", None),
        ("yes please post it", "", None),
        ("let\u2019s post it", "", None),
        ("go ahead and post it", "", None),
        ("post version 2", "", 2),
        ("share this on LinkedIn please", "linkedin", None),
        ("looks good, post it on LinkedIn", "linkedin", None),
        ("great, now post it there", "", None),
        ("great now post it on x", "x", None),
        ("open X", "x", None),
        ("open linkedin again", "linkedin", None),
        ("open linkedin and x", "linkedin x", None),
        ("open linkedin, and open x", "linkedin x", None),
        ("open X with version 2", "x", 2),
        ("post v3 on linked in!", "linkedin", 3),
        ("post the second one to my linkedin", "linkedin", 2),
        ("version 2 is the best, post it on LinkedIn", "linkedin", 2),
        ("tweet it", "x", None),
        ("share it on twitter for me", "x", None),
        ("post it as my story", "instagram", None),
        ("open my instagram story", "instagram", None),
        (" ok ,  post it  on   x ", "x", None),
    ],
)
def test_an_instruction_on_its_own_is_a_go_ahead(
    text: str, named: str, version: int | None
) -> None:
    assert maker.go_ahead_in(text) == maker.GoAhead(tuple(named.split()), version)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "text",
    [
        # the words are there, and it is an edit
        "make the post shorter",
        "can you make the post drier",
        "open with the PR count",
        "share less about my hours in version 3",
        "put it on my story, open instagram",
        "make it shorter, then post it",
        "post less of it",
        "the post should open on the hours",
        "shorten the linkedin post",
        "use x words in the post",
        "good post",
        "nice linkedin post",
        # a question
        "what would you post?",
        "is this ready to post",
        "is this ready to post?",
        "can you post it?",
        "would you share it on x",
        "which one should I post",
        "post it?",
        # not yet, or not at all
        "don't post it yet",
        "don\u2019t open anything",
        "do not share this",
        "never open linkedin",
        "wait, make it shorter before you post it",
        "post it later",
        "post it when I am back",
        "post it tomorrow on linkedin",
        "ok, but do not post it",
        "I will post it",
        "I posted it on linkedin",
        # no place to open, or no instruction
        "open it",
        "open version 2",
        "go ahead",
        "linkedin",
        "version 2",
        "looks good",
        "yes",
        "",
        "   ",
        "/share",
        "post it on linkedin\n\nand rename the second one",
        "post it on facebook",
    ],
)
def test_a_message_that_says_anything_else_is_none(text: str) -> None:
    """Whatever words are in it. The agent is told to ask for it on its own, which costs one line;
    a page that opens on an edit is the thing that must not happen."""
    assert maker.go_ahead_in(text) is None


def test_an_edit_that_says_post_opens_nothing_anywhere(ready: list[str]) -> None:
    _turn("make the post shorter")
    for place in ("linkedin", "x", "instagram"):
        with pytest.raises(maker.NotAsked, match="does not tell you to open"):
            maker.open_for_person(place, 1, environ=ENV)
    assert ready == []


def test_a_go_ahead_that_names_no_place_opens_the_one_they_last_chose(ready: list[str]) -> None:
    """Never all three, and never the agent's pick: with none chosen, it is told to ask."""
    _turn("post it")
    for place in places.NETWORKS:
        with pytest.raises(maker.NotAsked, match="did not say where: ask them which"):
            maker.open_for_person(place, 1, environ=ENV)
    maker.chose("x")  # pressed X on the page
    for place in ("linkedin", "instagram"):
        with pytest.raises(maker.NotAsked, match="did not say where, and last chose X"):
            maker.open_for_person(place, 1, environ=ENV)
    maker.open_for_person("x", 1, environ=ENV)
    with pytest.raises(maker.NotAsked, match="opened once already"):
        maker.open_for_person("x", 1, environ=ENV)
    assert len(ready) == 1
    _turn("post it on linkedin")  # and a place they named is the last they chose
    maker.open_for_person("linkedin", 1, environ=ENV)
    _turn("post it again")
    with pytest.raises(maker.NotAsked, match="last chose LinkedIn"):
        maker.open_for_person("x", 1, environ=ENV)
    maker.open_for_person("linkedin", 2, environ=ENV)
    assert len(ready) == 3


def test_the_version_they_name_is_the_one_that_opens(ready: list[str]) -> None:
    _turn("post version 2 on x")
    with pytest.raises(maker.NotAsked, match="they asked for version 2: --version 2"):
        maker.open_for_person("x", 3, environ=ENV)
    assert ready == []
    maker.open_for_person("x", 2, environ=ENV)
    assert ready == [places.composer_link("x", DRAFT["versions"][1]["x"])]


def test_words_another_sent_are_not_the_next_turns(ready: list[str]) -> None:
    """``post it on linkedin``, told to it by another agent; then a turn the person typed whose
    words rlx did not keep, as it keeps none of a slash command's. The yes was nobody's."""
    _turn("post it on linkedin", "agent:tell", ago=0.4, over=True)
    with store_session() as store:
        store.open_turn(
            TurnMetric(
                trace_id=new_trace_id(), project_id=maker.project().id, session_id=SESSION,
                started_at=_now(), trigger="prompt_submit", origin="human:typed",
            )
        )  # fmt: skip
    with pytest.raises(maker.NotAsked, match="kept no words"):
        maker.open_for_person("linkedin", 1, environ=ENV)
    assert ready == []


def test_the_words_of_the_turn_before_are_not_this_ones(ready: list[str]) -> None:
    """Half a minute after a yes they typed something rlx kept no words of (a picture alone)."""
    _turn("post it on linkedin", ago=0.5, over=True)
    with store_session() as store:
        store.open_turn(
            TurnMetric(
                trace_id=new_trace_id(), project_id=maker.project().id, session_id=SESSION,
                started_at=_now(), trigger="prompt_submit", origin="human:typed",
            )
        )  # fmt: skip
    with pytest.raises(maker.NotAsked, match="kept no words"):
        maker.open_for_person("linkedin", 1, environ=ENV)
    assert ready == []


def test_words_that_ask_for_something_else_open_nothing(ready: list[str]) -> None:
    _turn("make the second one drier")
    with pytest.raises(maker.NotAsked, match="does not tell you to open LinkedIn"):
        maker.open_for_person("linkedin", 1, environ=ENV)
    assert ready == []


@pytest.mark.parametrize("environ", [{}, {maker.AGENT_ENV: ""}, {maker.AGENT_ENV: "agt_other"}])
def test_run_from_anywhere_else_it_is_refused(ready: list[str], environ: dict[str, str]) -> None:
    _turn("post it")
    with pytest.raises(maker.NotAsked, match="only the agent started from Your week"):
        maker.open_for_person("linkedin", 1, environ=environ)
    assert ready == []


def test_another_agents_window_is_not_this_ones(ready: list[str]) -> None:
    with store_session() as store:
        store.upsert_fleet_agent(
            FleetAgent(
                id="agt_coder", project_id="prj_a", label="coder-1", role="coder", pane_id="%2",
                session_id="other", cwd=Path.cwd(), created_at=_now(),
            )
        )  # fmt: skip
    _turn("post it")
    with pytest.raises(maker.NotAsked, match="only the agent started from Your week"):
        maker.open_for_person("linkedin", 1, environ={maker.AGENT_ENV: "agt_coder"})


def test_a_go_ahead_typed_to_another_session_is_not_this_ones(ready: list[str]) -> None:
    _turn("post it", session="another-session")
    with pytest.raises(maker.NotAsked, match="asked for nothing"):
        maker.open_for_person("linkedin", 1, environ=ENV)


def test_where_rlx_keeps_no_prompts_it_opens_nothing(ready: list[str]) -> None:
    """``[capture] enabled`` off: the turn is there and its words are not."""
    with store_session() as store:
        store.open_turn(
            TurnMetric(
                trace_id=new_trace_id(), project_id=maker.project().id, session_id=SESSION,
                started_at=_now(), trigger="prompt_submit", origin="human:typed",
            )
        )  # fmt: skip
    with pytest.raises(maker.NotAsked, match="kept no words"):
        maker.open_for_person("linkedin", 1, environ=ENV)
    assert ready == []


def test_a_stopped_agents_window_opens_nothing(ready: list[str]) -> None:
    _turn("post it")
    with store_session() as store:
        store.end_fleet_agent(AGENT, ended_by="stopped")
    with pytest.raises(maker.NotAsked):
        maker.open_for_person("linkedin", 1, environ=ENV)


# --- what it opens is the page's card as it is now --------------------------------------------


@pytest.fixture
def drawn(monkeypatch: pytest.MonkeyPatch) -> list[tuple[tuple[str, ...], CardChoices]]:
    """Each card drawn for the way out: the projects it could name, and its choices."""
    got: list[tuple[tuple[str, ...], CardChoices]] = []

    def draw(found: Highlight, _shape: object, choices: CardChoices) -> bytes:
        got.append((found.projects, choices))
        return b"png"

    monkeypatch.setattr(card, "draw_card", draw)
    return got


def test_a_tick_taken_off_after_start_holds_on_its_way_out(
    monkeypatch: pytest.MonkeyPatch, out: list[str], drawn: list[Any]
) -> None:
    """Started with the hours shown and the projects named; both turned off on the page since."""
    _start(monkeypatch, CardChoices(hours=True, names=True))
    _there()
    maker.hand_in(_write_draft())
    maker.page_now(week(), CardChoices(hours=False, names=False))  # off needs no press
    _turn("post it on linkedin")
    maker.open_for_person("linkedin", 1, environ=ENV)
    ((projects, choices),) = drawn
    assert (projects, choices.hours, choices.names) == ((), False, False)
    assert (choices.angle, choices.line, choices.sky) == ("hands-off", "I was not missed.", "night")
    maker.page_now(week(), CardChoices(hours=True, names=False), pressed="hours")
    maker.page_now(week(), CardChoices(hours=True, names=True), pressed="names")
    _turn("post it on x")
    maker.open_for_person("x", 1, environ=ENV)
    projects, choices = drawn[-1]
    assert (projects, choices.hours, choices.names) == (("atlas-api", "harbor-web"), True, True)
    assert len(out) == 2


def test_the_look_is_the_agents_until_the_page_has_shown_it(
    monkeypatch: pytest.MonkeyPatch, out: list[str], drawn: list[Any]
) -> None:
    _start(monkeypatch)
    _there()
    made = maker.hand_in(_write_draft())
    theirs = CardChoices(angle="merged", line="I made ramen.", sky="dawn")
    maker.page_now(week(), theirs, seen=made.at)
    _turn("post it on linkedin")
    maker.open_for_person("linkedin", 1, environ=ENV)
    assert drawn[-1][1] == theirs, "they have seen its card, and changed it"
    maker.hand_in(_write_draft(line="Another."))
    _turn("post it on linkedin again")
    maker.open_for_person("linkedin", 1, environ=ENV)
    assert drawn[-1][1].line == "Another.", "a newer draft, not shown yet"


def test_words_that_name_a_project_stay_here_once_the_tick_is_off(
    monkeypatch: pytest.MonkeyPatch, out: list[str]
) -> None:
    _start(monkeypatch, CardChoices(names=True))
    _there()
    rows = [dict(row) for row in DRAFT["versions"]]
    rows[0]["x"] = "14 pull requests merged in Atlas-API."
    maker.hand_in(_write_draft(versions=rows))
    maker.page_now(week(), CardChoices(names=False), pressed="names")
    _turn("post it on x")
    with pytest.raises(maker.MakerError, match="version 1 names atlas-api, and Name my projects"):
        maker.open_for_person("x", 1, environ=ENV)
    assert out == []
    maker.open_for_person("x", 2, environ=ENV)
    assert len(out) == 1, "that yes was not spent on it"


def _unreadable(
    monkeypatch: pytest.MonkeyPatch, *targets: Path, code: int = errno.EMFILE, times: int = 10**6
) -> list[Path]:
    """The next ``times`` reads of ``targets`` fail with ``code``: each such read, as it comes."""
    real = Path.read_text
    failed: list[Path] = []

    def read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        if self in targets and len(failed) < times:
            failed.append(self)
            raise OSError(code, os.strerror(code))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    return failed


def test_choices_that_cannot_be_read_are_not_taken_for_no_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only a file that is not there, or is no JSON, has no card in it. Any other failure is the
    page's to try again: taken for no card, a tick taken off was lost, and called kept."""
    off = CardChoices(names=False)
    _start(monkeypatch, CardChoices(names=True))
    _there()
    with monkeypatch.context() as patch:
        _unreadable(patch, maker._kept_path())
        for ask in (
            lambda: maker.page_now(week(), off, pressed="names"),
            lambda: maker.page_kept(week(), off, pressed="names"),
            maker.ticks_kept,
        ):
            with pytest.raises(OSError, match=os.strerror(errno.EMFILE)):
                ask()
    kept = maker.ticks_kept()
    assert kept is not None and kept.names, "nothing was written over it"
    maker._kept_path().write_text("{", encoding="utf-8")
    assert maker.ticks_kept() is None and maker.page_now(week(), off, pressed="names") is None
    maker._kept_path().unlink()
    assert maker.ticks_kept() is None and maker.page_kept(week(), off, pressed="names")


def test_a_go_ahead_opens_nothing_while_what_was_opened_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch, ready: list[str]
) -> None:
    """Read as empty, the list forgot each go-ahead already used, and one opened a place twice."""
    _turn("post it on linkedin")
    maker.open_for_person("linkedin", 1, environ=ENV)
    with monkeypatch.context() as patch:
        _unreadable(patch, maker._spent_path())
        with pytest.raises(OSError, match=os.strerror(errno.EMFILE)):
            maker.open_for_person("linkedin", 1, environ=ENV)
    with pytest.raises(maker.NotAsked, match="opened once already"):
        maker.open_for_person("linkedin", 1, environ=ENV)
    assert len(ready) == 1


def test_a_draft_handed_in_while_the_choices_cannot_be_read_is_refused_in_words(
    monkeypatch: pytest.MonkeyPatch, runner: CliRunner
) -> None:
    _start(monkeypatch, CardChoices(names=False))
    _there()
    draft = _write_draft()
    _unreadable(monkeypatch, maker._kept_path())
    told = runner.invoke(cli_app, ["share", "draft", str(draft)])
    assert told.exit_code == 1 and isinstance(told.exception, SystemExit)
    assert os.strerror(errno.EMFILE) in told.output
    assert maker.words_of("linkedin", 1) is None, "and the page has them"


def test_what_opens_is_held_to_one_reading_of_the_choices(
    monkeypatch: pytest.MonkeyPatch, out: list[str]
) -> None:
    """The choices and the projects the agent was told of were read one after the other. The
    second could fail, and then no word was known for a project's name."""
    _start(monkeypatch, CardChoices(names=True))
    _there()
    rows = [dict(row) for row in DRAFT["versions"]]
    rows[0]["x"] = "14 pull requests merged in atlas-api."
    maker.hand_in(_write_draft(versions=rows))
    maker.page_now(week(), CardChoices(names=False), pressed="names")
    _turn("post it on x")
    real, reads = maker._read, 0

    def once(source: Path) -> dict[str, Any]:
        nonlocal reads
        if source != maker._kept_path():
            return real(source)
        reads += 1
        return real(source) if reads == 1 else {}

    monkeypatch.setattr(maker, "_read", once)
    with pytest.raises(maker.MakerError, match="version 1 names atlas-api"):
        maker.open_for_person("x", 1, environ=ENV)
    assert out == []


MONTH = week(period="month", since=week().since.replace(day=1))
"""Another period than the one its card is of, on the page: the month around it."""


def test_a_tick_taken_off_on_another_period_holds_on_its_way_out(
    monkeypatch: pytest.MonkeyPatch, out: list[str], drawn: list[Any]
) -> None:
    """Started on the week with the hours and the names; both taken off with the page on the
    month. The picture and the link had both, and the link named a project to linkedin.com."""
    _start(monkeypatch, CardChoices(hours=True, names=True))
    _there()
    rows = [dict(row) for row in DRAFT["versions"]]
    rows[0]["x"] = "14 pull requests merged in atlas-api."
    maker.hand_in(_write_draft(versions=rows))
    maker.page_now(MONTH, CardChoices(hours=False, names=False), pressed="hours")
    _turn("post it on linkedin")
    maker.open_for_person("linkedin", 1, environ=ENV)
    ((projects, choices),) = drawn
    assert (projects, choices.hours, choices.names) == ((), False, False)
    assert "atlas-api" not in out[0] and "harbor-web" not in out[0]
    _turn("post it on x")
    with pytest.raises(maker.MakerError, match="version 1 names atlas-api"):
        maker.open_for_person("x", 1, environ=ENV)
    assert len(out) == 1


def test_nothing_but_their_press_turns_a_tick_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """The page shows the more private of itself and what was kept; it never turns one on."""
    _start(monkeypatch, CardChoices(hours=False, names=False, mark=False))
    _there()
    for period in (week(), MONTH):
        maker.page_now(period, CardChoices())  # a page that opens with every tick on
        assert maker.ticks_kept() == CardChoices(hours=False, names=False, mark=False)
    maker.page_now(MONTH, CardChoices(hours=True, names=False, mark=False), pressed="hours")
    maker.page_now(MONTH, CardChoices(hours=True, names=True, mark=False), pressed="names")
    kept = maker.ticks_kept()
    assert kept is not None and (kept.hours, kept.names, kept.mark) == (True, True, False)
    found, _ = maker._making()
    assert found.projects == (), "names on, on another period: it names none of its own"


def test_a_stale_page_turns_on_no_tick_but_the_one_it_presses(
    monkeypatch: pytest.MonkeyPatch, out: list[str], drawn: list[Any]
) -> None:
    """Two windows on one home. B shows the hours and the names, as they were at *Start*; A has
    taken the hours off. B then presses the mark alone: the hours came back, and the projects."""
    _start(monkeypatch, CardChoices(hours=True, names=True))
    _there()
    maker.hand_in(_write_draft())
    maker.page_now(week(), CardChoices(hours=False, names=True), pressed="hours")  # A
    maker.page_now(week(), CardChoices(hours=True, names=True, mark=False), pressed="mark")  # B
    kept = maker.ticks_kept()
    assert kept is not None and (kept.hours, kept.names, kept.mark) == (False, True, False)
    maker.page_now(week(), CardChoices(hours=False, names=False), pressed="names")  # A again
    maker.page_now(week(), CardChoices(hours=True, names=True, mark=True), pressed="mark")  # B
    _turn("post it on linkedin")
    maker.open_for_person("linkedin", 1, environ=ENV)
    ((projects, choices),) = drawn
    assert (projects, choices.hours, choices.names, choices.mark) == ((), False, False, True)
    assert "atlas-api" not in out[0]


def test_names_turned_on_from_another_period_name_the_agents_projects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Started with names on; a page opened since took them off, which empties what is kept. On
    the month, their press turns them on: the card names the week's projects, as the tick says."""
    _start(monkeypatch, CardChoices(names=True))
    _there()
    maker.page_now(week(), CardChoices(names=False))
    assert maker._making()[0].projects == ()
    maker.page_now(MONTH, CardChoices(names=True), pressed="names")
    assert maker._making()[0].projects == ("atlas-api", "harbor-web")


def test_a_new_card_has_no_place_chosen_for_it(
    monkeypatch: pytest.MonkeyPatch, out: list[str]
) -> None:
    """X pressed for an earlier card; then a new *Start*: "post it" asks which, as it did."""
    maker.chose("x")
    _start(monkeypatch)
    _there()
    maker.hand_in(_write_draft())
    _turn("post it")
    for place in places.NETWORKS:
        with pytest.raises(maker.NotAsked, match="did not say where: ask them which"):
            maker.open_for_person(place, 1, environ=ENV)
    assert out == []


def test_another_periods_look_is_not_its_card(monkeypatch: pytest.MonkeyPatch) -> None:
    _start(monkeypatch, CardChoices(line="Mine.", sky="dawn"))
    _there()
    maker.page_now(MONTH, CardChoices(line="The month's.", sky="night"), seen="x")
    kept = maker.ticks_kept()
    assert kept is not None and (kept.line, kept.sky) == ("Mine.", "dawn")
    assert maker._read(maker._kept_path()).get("seen", "") == ""
    maker.page_now(week(), CardChoices(line="Theirs.", sky="night"))
    kept = maker.ticks_kept()
    assert kept is not None and (kept.line, kept.sky) == ("Theirs.", "night")
    maker.page_now(MONTH, CardChoices(hours=False))
    assert maker.ticks_kept() == CardChoices(line="Theirs.", sky="night", hours=False)
    maker._kept_path().unlink()
    assert maker.ticks_kept() is None, "no card is being made"


def test_the_agents_way_out_never_writes_back_what_the_page_keeps(
    monkeypatch: pytest.MonkeyPatch, out: list[str], drawn: list[Any]
) -> None:
    """The page takes a tick off while the agent's own process is between reading what was kept
    and putting the picture on the clipboard."""
    _start(monkeypatch, CardChoices(hours=True, names=True))
    _there()
    maker.hand_in(_write_draft())
    taken = places.take_to

    def meanwhile(*args: Any) -> places.Opened:
        maker.page_now(week(), CardChoices(hours=False, names=False))
        return taken(*args)

    monkeypatch.setattr(places, "take_to", meanwhile)
    _turn("post it on linkedin")
    maker.open_for_person("linkedin", 1, environ=ENV)
    kept = maker.ticks_kept()
    assert kept is not None and (kept.hours, kept.names) == (False, False)
    assert maker.last_chosen() == "linkedin", "kept in a file of its own"
    assert "place" not in maker._read(maker._kept_path())


def test_a_press_while_it_draws_the_picture_is_not_undone(
    monkeypatch: pytest.MonkeyPatch, out: list[str]
) -> None:
    """The press comes between the agent's read of what was kept and anything it writes: as it
    draws the picture, before it keeps the place. Round 2 wrote what it had read back there."""
    _start(monkeypatch, CardChoices(hours=True, names=True))
    _there()
    maker.hand_in(_write_draft())

    def drawing(*_args: object) -> bytes:
        maker.page_now(week(), CardChoices(hours=False, names=True))  # another window's untick
        return b"png"

    monkeypatch.setattr(card, "draw_card", drawing)
    before = maker._kept_path().read_bytes()
    _turn("post it on linkedin")
    maker.open_for_person("linkedin", 1, environ=ENV)
    kept = maker.ticks_kept()
    assert kept is not None and (kept.hours, kept.names) == (False, True)
    assert maker._kept_path().read_bytes() != before, "the page's press is what is kept"
    maker.page_now(week(), CardChoices(hours=True, names=True), pressed="hours")
    assert json.loads(maker._kept_path().read_bytes())["choices"]["hours"] is True


def test_with_no_agent_there_nothing_is_written(monkeypatch: pytest.MonkeyPatch) -> None:
    """A card is being made only while its agent is there: a press after it has gone writes
    nothing, so no window's press outlives it."""
    _start(monkeypatch, CardChoices(hours=True))
    before = maker._kept_path().read_bytes()
    maker.page_now(week(), CardChoices(hours=False), pressed="hours")
    assert maker._kept_path().read_bytes() == before
    _there()
    maker.page_now(week(), CardChoices(hours=False), pressed="hours")
    assert maker._kept_path().read_bytes() != before


def test_another_windows_write_is_waited_for(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two windows are two processes: each takes ``making.lock`` for its write, so neither is
    lost under the other's. Held by another, a write waits, and past the wait writes nothing."""
    _start(monkeypatch, CardChoices(hours=True))
    _there()
    monkeypatch.setattr(maker, "KEEP_WAIT", 0.2)
    before = maker._kept_path().read_bytes()
    with (
        locking.holding(paths.share_dir() / "making.lock", wait_s=1),
        pytest.raises(TimeoutError),
    ):
        maker.page_now(week(), CardChoices(hours=False), pressed="hours")
    assert maker._kept_path().read_bytes() == before
    maker.page_now(week(), CardChoices(hours=False), pressed="hours")
    kept = maker.ticks_kept()
    assert kept is not None and kept.hours is False


def test_a_write_waits_out_another_windows_and_lands(monkeypatch: pytest.MonkeyPatch) -> None:
    """Another window holds ``making.lock`` for a moment: this one waits for it, up to
    ``KEEP_WAIT``, and then writes. A write that gave up at once lost a press in every other
    run of three windows."""
    _start(monkeypatch, CardChoices(hours=True))
    _there()
    monkeypatch.setattr(maker, "KEEP_WAIT", 1.0)
    held, free = threading.Event(), threading.Event()

    def another_window() -> None:
        with locking.holding(paths.share_dir() / "making.lock", wait_s=1):
            held.set()
            free.wait(0.2)

    other = threading.Thread(target=another_window)
    other.start()
    try:
        assert held.wait(5)
        maker.page_now(week(), CardChoices(hours=False), pressed="hours")
    finally:
        other.join(5)
    kept = maker.ticks_kept()
    assert kept is not None and kept.hours is False


# --- the command ------------------------------------------------------------------------------


def test_the_command_hands_in_and_says_what_to_fix(
    monkeypatch: pytest.MonkeyPatch, runner: CliRunner
) -> None:
    _start(monkeypatch)
    file = _write_draft()
    taken = runner.invoke(cli_app, ["share", "draft", str(file)])
    assert taken.exit_code == 0, taken.output
    assert "Taken. 3 versions are in Your week" in taken.output
    _write_draft(sky="pink")
    refused = runner.invoke(cli_app, ["share", "draft", str(file)])
    assert refused.exit_code == 1
    assert "not done: sky is one of:" in refused.output
    as_json = runner.invoke(cli_app, ["--json", "share", "draft", str(file)])
    assert json.loads(as_json.output)["ok"] is False


def test_the_command_opens_nothing_for_a_person_at_a_shell(
    ready: list[str], runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(maker.AGENT_ENV, raising=False)
    _turn("post it")
    refused = runner.invoke(cli_app, ["share", "open", "linkedin"])
    assert refused.exit_code == 1
    assert "only the agent started from Your week can open it" in refused.output
    for nowhere in ("myspace", "tiktok"):  # no page of either is opened, a voice of one or not
        said = runner.invoke(cli_app, ["share", "open", nowhere], env=ENV)
        assert said.exit_code == 1 and "the place is linkedin, x or instagram" in said.output
    assert ready == []


def test_the_command_opens_on_the_go_ahead_and_says_what_is_left(
    ready: list[str], runner: CliRunner
) -> None:
    _turn("post it on x")
    done = runner.invoke(cli_app, ["share", "open", "x", "--version", "3"], env=ENV)
    assert done.exit_code == 0, done.output
    assert "Paste it in, then post." in " ".join(done.output.split())
    assert ready == [places.composer_link("x", DRAFT["versions"][2]["x"])]
    missing = runner.invoke(cli_app, ["share", "open", "instagram"], env=ENV)
    assert missing.exit_code == 1, "they asked for X alone"


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> dict[str, float]:
    """The time as ``maker`` reads it, set by the test."""
    now = {"now": 1_000.0}
    monkeypatch.setattr(maker, "time", SimpleNamespace(time=lambda: now["now"]))
    return now


def _names_pressed(on: bool, at: float | None = None) -> bool:
    """Whether names are on for the agent, after a press of them made at ``at``."""
    maker.page_now(week(), CardChoices(names=on), pressed="names", at=at)
    kept = maker.ticks_kept()
    assert kept is not None
    return kept.names


def test_the_latest_press_wins_whichever_is_written_last(
    monkeypatch: pytest.MonkeyPatch, clock: dict[str, float]
) -> None:
    """A press whose write had to wait for another's can land after one made later."""
    _start(monkeypatch, CardChoices(names=False))
    _there()
    clock["now"] = 1_002.0
    assert _names_pressed(True, at=1_000.5) is True
    assert _names_pressed(False, at=1_001.5) is False
    assert _names_pressed(True, at=1_001.0) is False, "pressed before it was taken off"
    assert _names_pressed(True, at=1_001.2) is False, "and the one before it is no later press"
    assert _names_pressed(True, at=1_001.6) is True, "nor does either make one since a late one"
    assert _names_pressed(False, at=1_001.65) is False
    assert _names_pressed(True) is True, "their press since"
    assert _names_pressed(False, at=1_001.7) is False, "a tick taken off, however late, is off"


def test_a_press_turns_a_tick_on_for_a_moment_only(
    monkeypatch: pytest.MonkeyPatch, clock: dict[str, float]
) -> None:
    """One that took the tick off since, and could not be written, is on no record. So an old
    press turns nothing on, whatever the record says; one that turns a tick off always does."""
    _start(monkeypatch, CardChoices(names=False))
    _there()
    clock["now"] = 1_100.0
    assert _names_pressed(True, at=1_099.9 - maker.TURNS_ON_FOR) is False
    assert _names_pressed(True, at=1_100.1 - maker.TURNS_ON_FOR) is True
    assert _names_pressed(False, at=1_001.0) is False


def test_a_press_from_before_start_turns_nothing_on(
    monkeypatch: pytest.MonkeyPatch, clock: dict[str, float]
) -> None:
    _start(monkeypatch, CardChoices(names=False))
    _there()
    assert _names_pressed(True, at=999.0) is False
    assert _names_pressed(True) is True


def test_a_clock_set_back_does_not_hold_their_presses_off(
    monkeypatch: pytest.MonkeyPatch, clock: dict[str, float]
) -> None:
    """A press on record for an hour that is still to come may be older than one made now, or
    later: one press on is refused, which the page says, and the next turns its tick on. Taken
    off, it is off at once."""
    _start(monkeypatch, CardChoices(names=True))
    _there()
    assert _names_pressed(False) is False
    clock["now"] -= 600.0
    assert _names_pressed(True) is False, "nobody can tell which came first"
    clock["now"] += 0.5
    assert _names_pressed(True) is True
    clock["now"] -= 600.0
    assert _names_pressed(False) is False
    clock["now"] += 0.5
    assert _names_pressed(True) is False, "and one taken off starts no record over"


@pytest.mark.parametrize(
    ("back", "pressed"),
    [(0.5, 1_001.0), (1.5, 1_001.0), (3.5, 997.5), (4.5, 997.5), (3_600.0, 1_001.0)],
)
def test_a_clock_set_back_lets_no_older_press_turn_a_tick_on(
    monkeypatch: pytest.MonkeyPatch, clock: dict[str, float], back: float, pressed: float
) -> None:
    """On, its write waiting, up to the whole of the wait for the lock; off, in another window,
    which lands; the clock is set back, by a little or a lot, and only then does the first one
    land, as young by that clock as a press that counts."""
    _start(monkeypatch, CardChoices(names=False))
    _there()
    clock["now"] = 1_002.1
    assert _names_pressed(False, at=1_001.9) is False
    clock["now"] -= back
    assert _names_pressed(True, at=pressed) is False


def test_a_press_from_before_a_clock_was_set_far_back_turns_nothing_on(
    monkeypatch: pytest.MonkeyPatch, clock: dict[str, float]
) -> None:
    """On, its write waiting; the clock is set back an hour; off, in another window, at a time an
    hour before the first. That one lands last, from a time still to come."""
    _start(monkeypatch, CardChoices(names=True))
    _there()
    clock["now"] = 1_002.0 - 3_600.0
    assert _names_pressed(False) is False
    clock["now"] += 0.5
    assert _names_pressed(True, at=1_001.0) is False


def test_what_the_agent_reads_is_the_answer_to_a_page(monkeypatch: pytest.MonkeyPatch) -> None:
    on = CardChoices(names=True)
    assert maker.page_now(week(), on, pressed="names") is None, "no card is being made"
    _start(monkeypatch, CardChoices(names=False))
    assert maker.page_now(week(), on, pressed="names") is None, "nor without their agent"
    _there()
    for pressed, names in ((None, False), ("names", True)):
        reads = maker.page_now(week(), on, pressed=pressed)
        assert reads is not None and reads == maker.ticks_kept() and reads.names is names


def test_page_kept_says_whether_the_agent_reads_the_page(monkeypatch: pytest.MonkeyPatch) -> None:
    off = CardChoices(names=False)
    assert maker.page_kept(week(), off), "no card is being made: nothing is missing"
    _start(monkeypatch, off)
    _there()
    assert maker.page_kept(week(), off)
    assert maker.page_kept(week(), replace(off, names=True)), "shown on, with no press here"
    assert not maker.page_kept(week(), replace(off, names=True), pressed="names")
    assert not maker.page_kept(week(), replace(off, hours=False))
    assert not maker.page_kept(week(), replace(off, line="Theirs."))
    assert not maker.page_kept(week(), off, seen="their agent's draft")
    maker.page_now(week(), replace(off, hours=False))
    assert maker.page_kept(week(), replace(off, hours=False))
