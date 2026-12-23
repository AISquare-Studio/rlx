"""MS1 (#179): what each role's session start must tell it, whatever the words.

The packs are always-injected text, so they are cut and reworded. This is the list that may not
be cut: written from the packs as they were before 0.10.6's rewording, and passing on them. An
item is what an agent must be told, as the commands and the few words no phrasing of it can do
without, in any order and on any line. Where a role loses an item on purpose, its line goes here
with the evidence, in the commit that removes it.

Each role is asked twice: spawned for a task, and with none (its work comes from the pool).
"""

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

import pytest
import typer
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import paths
from aisquare.core.config import AppConfig, FleetRoleSettings
from aisquare.core.entries import new_entry
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, TeamSession, TeamTask
from aisquare.services import context as context_service
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from tests.projects import add_project

ME = "aaaa1111-0000-0000-0000-000000000000"
SID = "aaaa1111"
MANAGER = "bbbb2222-0000-0000-0000-000000000000"

#: The program's word in a command an agent runs: RX1 changes it, and this list does not care.
RLX = r"(?:aisquare|rlx)"


class Must(NamedTuple):
    """One thing a pack must say: every one of ``parts``, each a pattern found anywhere."""

    what: str
    parts: tuple[str, ...]
    when: str = "both"
    """``task``, ``pool`` or ``both``: whom it is said to."""


def must(what: str, *parts: str, when: str = "both") -> Must:
    return Must(what, parts, when)


# --- said to more than one role ----------------------------------------------------------------

NOTE = must("how to share a result", rf'{RLX} note "[^"]*"[^`]*--as {SID}')
UPDATES = must("updates come by themselves, and how to read one whole", r"team show <seq>")
BOARD = must("where the whole board is", rf"`{RLX} board`")
CLEAN_UP = must(
    "remove its own scratch trees and temp dirs, never its spawned worktree",
    r"git worktree remove",
    r"git worktree prune",
    r"temp dir",
    r"never the (?:worktree|one) you were spawned in",
    r"fleet reap",
)
NEVER_MERGE = must("never merge", r"never merge")
READ_ONLY_IS_FINE = must("looking is always allowed", r"read-only investigation is always fine")
IF_THE_HUMAN_INSISTS = must("what to do when the human insists", r"human insists", r"which role")
NOTHING_LEFT = must("what to do with nothing to do", r"tell the user and stop")
WHO = must("who it is", rf"You are team session {SID} \(role: \S+\) in project repo")
POOL = must(
    "the open tasks it may take", r"#1 .{0,60}The assigned one", r"Another one", when="pool"
)
NEWS = must("what the manager last told everyone", r"manager note: carry on")
#: A note sent to it by its session's id, as agents do write them (MS1 round 2: 7 of 4,913 lines
#: on rlx's own board); ``relevant`` matched its role and label alone.
BY_ID = must("a note sent to it by its session's id", rf"→ {SID}: ready for you")
SHARED = (WHO, NOTE, UPDATES, BOARD, READ_ONLY_IS_FINE, IF_THE_HUMAN_INSISTS)

VERDICTS = (
    must("run the full check, not a smoke test", r"full check", r"not a smoke test"),
    must("try to break it first", r"try to make the change fail", r"counterexample"),
    must(
        "pass, with evidence of its own",
        rf"{RLX} task done <id> [^`]*--as {SID}",
        r"evidence you produced this session",
    ),
    must("fail, with a repro", rf'{RLX} task reopen <id> --reason "[^"]*repro[^"]*" --as {SID}'),
    must("no criteria is a reopen", r"criteria missing\?", r"underspecified", r"rubber-stamp"),
    must(
        "a UI task is the ui-tester's",
        r'"UI: …"',
        r"ui-tester",
        r"\(stale\)",
        r"non-browser checks",
        r"UI not browser-verified",
    ),
    must("never fix it itself", r"asked to edit or fix the code", r"the coder fixes"),
)

CHECKLIST: dict[str, tuple[Must, ...]] = {
    "coder": (
        *SHARED,
        BY_ID,
        NEWS,
        POOL,
        CLEAN_UP,
        NEVER_MERGE,
        NOTHING_LEFT,
        must(
            "its task, by id and title",
            r"ASSIGNED TO YOU: {task}",
            r"The assigned one",
            when="task",
        ),
        must("claim it first", rf"{RLX} task claim {{task}} --as {SID}", when="task"),
        must("the pool only after it", r"only (?:when|after)[^.]*(?:finished|done)", when="task"),
        must("take work from the pool", rf"{RLX} task next --role coder --claim --as {SID}"),
        must("read the contract and the feedback first", r"contract", r"reopen feedback"),
        must(
            "do not guess", rf'{RLX} task block <id> --reason "needs spec: …" --as {SID}', r"guess"
        ),
        must("check its own work", r"self-check", r"acceptance"),
        must("hand it over", rf"{RLX} task review <id> --note \"[^\"]*evidence[^\"]*\" --as {SID}"),
        must("not its own verifier, reviewer or planner", r"asked to verify, review or plan"),
    ),
    "tester": (
        *SHARED,
        BY_ID,
        NEWS,
        POOL,
        *VERDICTS,
        CLEAN_UP,
        NEVER_MERGE,
        NOTHING_LEFT,
        must(
            "its task, by id and title",
            r"ASSIGNED TO YOU: {task}",
            r"The assigned one",
            when="task",
        ),
        must("read the criteria", rf"{RLX} task show {{task}}", when="task"),
        must("take that task", rf"task next --status review --task \d+ --as {SID}", when="task"),
        must("one verdict, then stop", r"one verdict", r"take no other task", when="task"),
        must(
            "take work from the pool", rf"{RLX} task next --status review --as {SID}", when="pool"
        ),
        must("check a teammate's receipt", r"team verify <seq>"),
    ),
    "reviewer": (
        *SHARED,
        POOL,
        CLEAN_UP,
        NEVER_MERGE,
        NOTHING_LEFT,
        must(
            "its task, by id and title",
            r"ASSIGNED TO YOU: {task}",
            r"The assigned one",
            when="task",
        ),
        must("read the criteria", rf"{RLX} task show {{task}}", when="task"),
        must("take work", rf"{RLX} task next --status review --as {SID}"),
        must("read it as its maintainer", r"gh pr diff", r"stranger", r"contract", r"tests"),
        must("read-only", r"never edit", r"never push"),
        must("findings on the PR", r"gh pr review --comment", r"--request-changes"),
        must("in order, with evidence", r"critical\|major\|minor\|nit", r"evidence"),
        must("one summary", rf'{RLX} note "REVIEW <pr>: …" --kind result --as {SID}'),
        must("no browser evidence, no approval", r"frontend", r"request-changes, not approval"),
        must("approve only what it would merge", r"approve only what you would merge yourself"),
        must("never fix it itself", r"asked to edit or fix the code", r"the coder fixes"),
    ),
    "validator": (
        *SHARED,
        BY_ID,
        CLEAN_UP,
        NEVER_MERGE,
        must("gate once, at the end", r"gate the assembled deliverable", r"once", r"not per-task"),
        must("read it all, fresh", r"whole artifact fresh", r"acceptance criteria"),
        must("check the claims that matter", r"load-bearing claims"),
        must("contradictions and the stranger", r"contradictions", r"stranger question"),
        must("the verdict", rf'{RLX} note "GATE: PASS\|PASS-WITH-FIXES\|FAIL — …" --kind result'),
        must("in order, with evidence", r"critical\|major\|minor\|nit", r"evidence per finding"),
        must("never fix it itself", r"asked to edit or fix the code", r"the coder fixes"),
        must("its task is context, not work", r"not yours to claim", r"GATE note", when="task"),
    ),
    "ui-tester": (
        *SHARED,
        BY_ID,
        CLEAN_UP,
        NEVER_MERGE,
        NOTHING_LEFT,
        must(
            "a real browser, in this order",
            r"real browser",
            r"Claude in Chrome",
            r"DevTools MCP",
            r"Playwright",
        ),
        must("which tools answer, before it starts", r"which of them answer BEFORE you start"),
        must("measure", r"as written", r"screenshots", r"console errors", r"network responses"),
        must("never by reading code", r"never pass a visual requirement by reading code"),
        must("say which build", r"which build", r"branch or commit", r"URL", r"underspecified"),
        must("pass", rf"{RLX} task done <id> --note \"verified in <tool> on [^\"]*\" --as {SID}"),
        must("fail", rf'{RLX} task reopen <id> --reason "[^"]*<screenshot path>" --as {SID}'),
        must("no browser", r"no browser tool answers\?", r"UI not browser-verified", r"never done"),
        must("read-only", r"never edit, never push"),
        must("its UI tasks in the pool", r'titled "UI: …"', when="pool"),
        must("one verdict, then stop", r"one verdict", r"take no other task", when="task"),
        must("never fix it itself", r"asked to edit or fix the code", r"the coder fixes"),
    ),
    "planner": (
        *SHARED,
        BY_ID,
        NEVER_MERGE,
        must(
            "tasks that carry contracts", rf'{RLX} task add "<title>" --role coder\|runner --detail'
        ),
        must(
            "what a contract states",
            r"objective",
            r"why",
            r"already known",
            r"acceptance",
            r"boundaries",
        ),
        must("re-add only what is open", r"re-(?:emit|add) only what is", r"open"),
        must("record choices", rf'{RLX} note "…" --kind decision --as {SID}'),
        # The protocol said it to every role until MS1 moved it into the cycles (round 2).
        must("close a task", rf"{RLX} task done <id> [^`]*--as {SID}"),
        must("twice reopened is its own", r"reopened twice", r"re-spec or split"),
        must("UI tasks are browser steps", r'"UI: …"', r"browser steps", r"URL"),
        must(
            "never build it itself", r"asked to fix or build something yourself", r"check the board"
        ),
    ),
    "manager": (
        *SHARED,
        must("it runs the fleet, and does no work", r"never do its work", r"never write code"),
        must("intake", r"ask until the acceptance criteria are executable"),
        must(
            "contracts in --detail", rf'{RLX} task add "<title>" --role coder --detail', r"--needs"
        ),
        must(
            "what a contract states", r"objective", r"why", r"known", r"acceptance", r"boundaries"
        ),
        must("re-add only what is open", r"re-(?:emit|add) only what is", r"open"),
        # One command for every role, then what each is for (MS1, #179): there were five of
        # them, each with the project in it.
        must(
            "spawn for a task", r"fleet spawn --project \S+ <role> --task <id> --as", r"agent cap"
        ),
        must(
            "a coder per task", r"- coder: one per parallelisable task", r"--label coder-<purpose>"
        ),
        must("a tester at review", r"- tester: one tester per task, at its task_review"),
        must("a ui-tester, told where", r"- ui-tester: ", r"branch or worktree", r"URL to open"),
        must("a reviewer per PR", r"- reviewer: once a PR exists"),
        must("the final gate", r"- validator: once every task is done", r"single final gate"),
        # A manager closes most of a board's tasks: 149 of the last 195 task_done on rlx's own
        # (reviewer-ms1, 14931). Lost from its pack in MS1's first round, which this missed.
        must("close a task", rf"{RLX} task done <id> [^`]*--as {SID}"),
        must("send one back, with reasons", rf'{RLX} task reopen <id> --reason "[^"]*" --as {SID}'),
        must("steer", r"fleet tell --project \S+ <label>", r"re-spec or split"),
        must("the pause", r"`fleet-paused` signal"),
        must(
            "limits",
            r"handover_failed",
            r"fleet switch --project \S+ <label>",
            r"leave it",
            r"USED",
        ),
        must("stop and reap", r"fleet stop --project \S+ <label>", r"fleet reap --project \S+"),
        must("finished workers stop by themselves", r"auto-stop", r"stop the others yourself"),
        must("the end", rf'{RLX} note "READY: [^"]*" --kind result --as {SID}', r"gate is PASS"),
        must(
            "sessions begun outside", r"fleet adopt --list", r"fleet adopt <id>", r"let them pick"
        ),
        must("its state file", r"state\.md", r"4,000 chars", r"before you stop"),
        must("rules by path", r"scripts and rule text live in files", r"by path"),
        must("one watcher", rf"{RLX} watch --detach", r"never watch panes, CI or pull requests"),
        must("standby", rf"{RLX} (?:team )?standby --as {SID}"),
        must("when it may merge", r"merge a PR only when a person approved it on GitHub", r"green"),
        must("never push", r"never push"),
        must(
            "ask the human",
            r"blocked twice on one task",
            rf'{RLX} note "…" --kind question --as {SID}',
        ),
        must("labels", r"at most 24 characters", r"descriptive"),
        must(
            "never code itself", r"asked to write code or fix something yourself", r"spawn a coder"
        ),
        must("its state, at the end", r"Resume: ", r"goal: the state file's own words"),
        must("every open task", r"The assigned one", r"Another one"),
    ),
}
CHECKLIST["runner"] = tuple(one for one in CHECKLIST["tester"])


@pytest.fixture(autouse=True)
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    work = tmp_path / "repo"
    work.mkdir()
    monkeypatch.chdir(work)
    add_project(work)
    monkeypatch.setattr(fleet_service, "nudge_manager", lambda *a, **k: False)
    return work


def _pack(
    monkeypatch: pytest.MonkeyPatch, work: Path, role: str, *, task: bool
) -> tuple[str, TeamTask]:
    """What ``role``'s session start prints, on a board of three tasks: for a worker with a
    ``task``, spawned for the first of them, in the state its role takes it in."""
    now = datetime.now(tz=UTC)
    project = team_service.activate(work)
    with store_session() as store:
        store.upsert_session(
            TeamSession(
                id=MANAGER, project_id=project.id, role="manager", started_at=now, last_seen_at=now
            )
        )
    assigned, _ = team_service.add_task(
        "The assigned one", role="coder", detail="objective: x", session_ref=MANAGER
    )
    team_service.add_task("Another one", role="coder", session_ref=MANAGER)
    if role not in ("coder", "validator"):
        team_service.review_task(assigned.id, session_ref=MANAGER)
    team_service.add_note("carry on", session_ref=MANAGER)
    team_service.add_note("ready for you", to_role=SID, session_ref=MANAGER)
    state = paths.manager_state_file(project.id)
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text("goal: the state file's own words\n", encoding="utf-8")
    with monkeypatch.context() as patch:
        patch.setenv("AISQUARE_ROLE", role)
        # What a spawn gives each role (`fleet.roles.<role>.board_context`), unless the test
        # says: a coder and a tester read only what concerns them, so are checked that way.
        if not os.environ.get("AISQUARE_BOARD_CONTEXT"):
            default = AppConfig().fleet.roles.get(role, FleetRoleSettings()).board_context
            patch.setenv("AISQUARE_BOARD_CONTEXT", default)
        if task:
            with store_session() as store:
                store.upsert_fleet_agent(
                    FleetAgent(
                        id="agt_me",
                        project_id=project.id,
                        label=f"{role}-sky",
                        role=role,
                        pane_id="%1",
                        session_id=ME,
                        task_id=assigned.id,
                        cwd=work,
                        created_at=now,
                    )
                )
            patch.setenv("AISQUARE_FLEET_AGENT", "agt_me")
        payload = json.dumps({"cwd": str(work), "session_id": ME, "source": "startup"})
        result = CliRunner().invoke(app, ["hook", "session-start"], input=payload)
    assert result.exit_code == 0, result.output
    return result.stdout, assigned


WHEN = [
    (role, when)
    for role in CHECKLIST
    for when in ("task", "pool")
    if not (when == "task" and role in ("manager", "planner"))  # neither is spawned for one
]


@pytest.mark.parametrize(("role", "when"), WHEN, ids=[f"{r}-{w}" for r, w in WHEN])
def test_a_pack_says_everything_its_role_must_be_told(
    monkeypatch: pytest.MonkeyPatch, work: Path, role: str, when: str
) -> None:
    started, task = _pack(monkeypatch, work, role, task=when == "task")
    said = " ".join(started.split())  # whatever line it is on
    missing = [
        (item.what, part)
        for item in CHECKLIST[role]
        if item.when in (when, "both")
        for part in item.parts
        if not re.search(part.replace("{task}", task.id), said, re.IGNORECASE)
    ]
    assert not missing, started


def test_the_checklist_covers_every_role_that_has_a_cycle() -> None:
    from aisquare.core import harness

    cycles = {
        role
        for role in harness.ROLE_PROFILES
        if harness.role_cycle(role, SID, fleet=lambda verb: f"rlx fleet {verb}")
    }
    assert cycles == set(CHECKLIST)


# --- the commands it names are commands --------------------------------------------------------

_COMMAND = re.compile(rf"`{RLX} ([^`]+)`")


def _is_a_command(line: str) -> str | None:
    """What is wrong with ``line`` (less the program's word) as a command, or ``None``: each
    sub-command is one, and every option after it is one of its own."""
    # Asked by what it has, not by its class: Typer carries a click of its own.
    node: Any = typer.main.get_command(app)
    words = line.replace("|", " ").split()
    while words and hasattr(node, "get_command") and not words[0].startswith("-"):
        found = node.get_command(None, words[0])
        if found is None:
            return f"{words[0]!r} is no command"
        node, words = found, words[1:]
    if hasattr(node, "get_command") and not node.invoke_without_command:
        return "it stops at a group"
    if " -- " in f" {line} ":
        line = line.split(" -- ")[0]
    known = {name for param in node.params for name in (*param.opts, *param.secondary_opts)}
    bare = re.sub(r'"[^"]*"', "", line)
    wrong = [word for word in re.findall(r"(?<!\S)--?[a-z][a-z-]*", bare) if word not in known]
    return f"no such option: {wrong}" if wrong else None


@pytest.mark.parametrize(("role", "when"), WHEN, ids=[f"{r}-{w}" for r, w in WHEN])
def test_every_command_a_pack_names_is_one(
    monkeypatch: pytest.MonkeyPatch, work: Path, role: str, when: str
) -> None:
    started, _ = _pack(monkeypatch, work, role, task=when == "task")
    named = _COMMAND.findall(" ".join(started.split()))
    assert len(named) >= 6, "the premise: the commands are found"
    wrong = {line: problem for line in named if (problem := _is_a_command(line))}
    assert not wrong


def test_a_command_that_is_none_is_found() -> None:
    assert _is_a_command("task claim 4 --as x") is None
    assert _is_a_command("fleet gate -- pytest --no-such") is None
    assert _is_a_command("task grab 4") == "'grab' is no command"
    assert _is_a_command("task claim 4 --for x") == "no such option: ['--for']"
    assert _is_a_command("task") == "it stops at a group"


# --- what each role is spared (MS1, #179) ------------------------------------------------------


@pytest.mark.parametrize("role", ["coder", "tester", "reviewer"])
def test_an_agent_with_its_own_task_is_not_listed_the_others(
    monkeypatch: pytest.MonkeyPatch, work: Path, role: str
) -> None:
    started, task = _pack(monkeypatch, work, role, task=True)
    board = started.split("recent updates:")[0]
    assert task.title in board and "Another one" not in board and "sessions:" not in board
    assert "Other open tasks: 1 (`rlx task list`). Teammates: `rlx board`." in board


def test_one_whose_task_is_not_its_to_do_yet_is_sent_to_the_pool_with_the_list(
    monkeypatch: pytest.MonkeyPatch, work: Path
) -> None:
    """A tester spawned for a task not in review is told to take pool work: it needs the list."""
    monkeypatch.setattr(team_service, "review_task", lambda *a, **k: None)
    started, _ = _pack(monkeypatch, work, "tester", task=True)
    assert "nothing for you to verify yet" in started
    assert "sessions:" in started and "Another one" in started.split("recent updates:")[0]


@pytest.mark.parametrize("role", ["coder", "tester", "reviewer", "manager"])
def test_no_role_is_told_the_same_command_twice(
    monkeypatch: pytest.MonkeyPatch, work: Path, role: str
) -> None:
    """Each rule once. The lane rule names a substitute command on purpose, so the count leaves
    it out, and the board's own commands (`board`, `task list`) are pointers, not rules."""
    started, _ = _pack(monkeypatch, work, role, task=role != "manager")
    said = started.split("Stay in your lane")[0]
    named = [c for c in _COMMAND.findall(said) if c not in ("board", "task list", "task add")]
    again = {c for c in named if named.count(c) > 1 and not c.startswith("fleet reap")}
    assert not again


def test_questions_go_to_a_planner_only_where_there_is_no_manager(
    monkeypatch: pytest.MonkeyPatch, work: Path
) -> None:
    started, _ = _pack(monkeypatch, work, "coder", task=False)
    assert "--to manager" in started and "planner" not in started
    with store_session() as store:
        store.update_session(MANAGER, role="planner")
    started = _start_again(monkeypatch, work, "coder")
    assert "note it to the planner" in started and "--to planner" in started


def _start_again(monkeypatch: pytest.MonkeyPatch, work: Path, role: str) -> str:
    with monkeypatch.context() as patch:
        patch.setenv("AISQUARE_ROLE", role)
        payload = json.dumps({"cwd": str(work), "session_id": ME, "source": "clear"})
        return CliRunner().invoke(app, ["hook", "session-start"], input=payload).stdout


@pytest.mark.parametrize(
    ("context", "says"),
    [
        ("all", "Teammates' updates reach you with each prompt"),
        ("relevant", "Updates that concern you"),
        ("none", "Only notes sent to you reach you"),
    ],
)
def test_the_protocol_says_which_updates_come(
    monkeypatch: pytest.MonkeyPatch, work: Path, context: str, says: str
) -> None:
    """A reviewer reads no board, and was told teammates' updates arrive on each prompt."""
    monkeypatch.setenv("AISQUARE_BOARD_CONTEXT", context)
    assert says in _pack(monkeypatch, work, "reviewer", task=False)[0]


# --- saved entries, per role ---------------------------------------------------------------------


def _saved(work: Path) -> tuple[str, str]:
    everyone = context_service.add_entry("Use uv for every Python command", "user", [])
    routed = context_service.add_entry("Slack goes through account 1", "user", ["slack"])
    with store_session() as store:
        project = store.list_projects(all=True)[0]
        store.add(new_entry("Has a Makefile", "project", project.id, ["onboarding"], "onboard"))
        store.add(new_entry("Deploys on Friday", "project", project.id, [], "cli"))
    return everyone.id, routed.id


def test_an_entry_kept_for_a_role_reaches_that_role_and_the_owner(
    monkeypatch: pytest.MonkeyPatch, work: Path
) -> None:
    _, routed = _saved(work)
    for role in ("coder", "manager"):  # the control: with no role set, everyone gets it
        assert "Slack goes through" in _start_again(monkeypatch, work, role)

    kept = CliRunner().invoke(app, ["--json", "context", "roles", routed, "manager", "agent"])
    assert json.loads(kept.stdout)["tags"] == ["slack", "role:agent", "role:manager"]

    for role, given in [("coder", False), ("tester", False), ("manager", True), ("manager2", True)]:
        started = _start_again(monkeypatch, work, role)
        assert ("Slack goes through" in started) is given, role
        assert "Use uv for every Python command" in started, role
    assert "Slack goes through" in CliRunner().invoke(app, ["context", "preview"]).stdout

    again = CliRunner().invoke(app, ["context", "roles", routed])
    assert again.exit_code == 0 and "for every role" in again.stdout
    assert "Slack goes through" in _start_again(monkeypatch, work, "coder")


def test_a_role_that_is_none_is_refused_and_changes_nothing(work: Path) -> None:
    _, routed = _saved(work)
    refused = CliRunner().invoke(app, ["context", "roles", routed, "manger"])
    assert refused.exit_code == 1 and "no such role: manger" in refused.stderr
    assert context_service.show_entry(routed).tags == ["slack"]


def test_what_onboarding_noted_is_not_given_to_agents(
    monkeypatch: pytest.MonkeyPatch, work: Path
) -> None:
    """ "Has a Makefile": an agent's first listing says it. It stays in `rlx context list`."""
    _saved(work)
    started = _start_again(monkeypatch, work, "coder")
    assert "Has a Makefile" not in started and "Deploys on Friday" in started
    assert "Has a Makefile" in CliRunner().invoke(app, ["--json", "context", "list"]).stdout
