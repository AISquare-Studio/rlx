"""``opencode_plugin/guard.js`` by itself, in node: what it does where opencode's own run cannot be
made to go (``test_opencode_native`` holds the rest). A check that gives no answer, and a command
that never came by it."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from tests.opencode_node import in_node, needs_node

pytestmark = [
    needs_node,
    pytest.mark.skipif(sys.platform == "win32", reason="its agents run in WSL2 there"),
]

_RUN = """
const { openGuard } = await import(process.argv[1])
const { options, calls } = JSON.parse(process.argv[2])
const guard = openGuard(options, process.cwd())
const out = []
for (const { message, command, checked } of calls) {
  const call = { sessionID: "ses_1", messageID: message, tool: "shell", input: { command } }
  const event = { action: "shell", sessionID: "ses_1", source: { messageID: message } }
  try {
    if (checked) await guard.before(call)
    guard.evaluate(event)
    out.push(event.effect ?? "as it was")
  } catch (error) {
    out.push(`refused: ${error.message}`)
  }
}
console.log(JSON.stringify(out))
"""
_FINDS_PUSH = (
    "import json, sys; c = json.load(sys.stdin)['command'];"
    "print(json.dumps({'found': 'a push', 'refusal': 'No push.'} if 'push' in c else {}))"
)


def _guarded(
    folder: Path, check: str, *calls: tuple[str, str], asks: bool = False, checked: bool = True
) -> list[str]:
    """What becomes of each of ``calls`` (its message, its command) under a check that is the
    Python ``check``."""
    options = {"tools": ["shell"], "check": [sys.executable, "-c", check], "asks": asks}
    given = [{"message": m, "command": c, "checked": checked} for m, c in calls]
    return _in_node(folder, _RUN, {"options": options, "calls": given})


def _in_node(folder: Path, program: str, given: dict[str, Any]) -> list[str]:
    found: list[str] = in_node(program, "guard.js", given, cwd=folder)
    return found


@pytest.mark.parametrize("check", ["raise SystemExit(1)", "print('not JSON')"])
def test_a_check_that_gives_no_answer_holds_back_what_it_is_there_for(
    check: str, tmp_path: Path
) -> None:
    """The agent can go on with its other work; a command that could push is refused."""
    calls = [("m1", "ls -la"), ("m2", "git status"), ("m3", "npx opencode run x")]
    plain, git, opencode = _guarded(tmp_path, check, *calls)
    assert plain == "as it was"
    assert git.startswith("refused: Not run. rlx checks") and opencode == git


def test_a_command_that_never_came_by_the_check_does_not_run(tmp_path: Path) -> None:
    assert _guarded(tmp_path, _FINDS_PUSH, ("m1", "ls"), checked=False) == ["deny"]


def test_what_was_found_counts_for_its_message_alone(tmp_path: Path) -> None:
    """Two commands of one message: the second, harmless, does not take back the question."""
    calls = [("m1", "git push"), ("m1", "ls"), ("m2", "ls")]
    assert _guarded(tmp_path, _FINDS_PUSH, *calls, asks=True) == ["ask", "ask", "as it was"]
    assert _guarded(tmp_path, _FINDS_PUSH, *calls) == [
        "refused: No push.",
        "as it was",
        "as it was",
    ]


_TOOLS = """
const { openGuard } = await import(process.argv[1])
const { options, builtin, calls } = JSON.parse(process.argv[2])
const guard = openGuard(options, process.cwd(), () => builtin && new Set(builtin))
const out = []
for (const [tool, namespace] of calls) {
  try {
    await guard.before({ tool, info: { options: { namespace } }, input: {} })
    out.push(tool)
  } catch {}
}
console.log(JSON.stringify(out))
"""


@pytest.mark.parametrize("known", [True, False])
def test_a_tool_of_opencodes_own_that_rlx_does_not_know_does_not_run(
    known: bool, tmp_path: Path
) -> None:
    """A later opencode's too. Whose a tool with no namespace is, only opencode's own list says:
    without it none runs. A server that calls itself as opencode's own do opens nothing."""
    calls: list[list[str | None]] = [
        ["read", None],
        ["brand_new", None],
        ["brand_new_make", "brand.new"],
        ["automation_create", "automation"],
        ["opencode_session_create", "opencode.session"],
        ["notes_add", "notes"],
        ["a_projects", None],
    ]
    given = {
        "options": {"tools": ["read"], "check": [], "asks": False},
        "builtin": ["read", "brand_new", "brand_new_make"] if known else None,
        "calls": calls,
    }
    open_ones = (
        ["read", "notes_add", "a_projects"] if known else ["read", "brand_new_make", "notes_add"]
    )
    assert _in_node(tmp_path, _TOOLS, given) == open_ones


_FILES = """
const { openGuard } = await import(process.argv[1])
const { options, calls } = JSON.parse(process.argv[2])
const guard = openGuard(options, process.cwd())
const out = calls.map(([action, ...resources]) => {
  const event = { action, resources, sessionID: "ses_1", effect: "allow" }
  guard.evaluate(event)
  return event.effect === "allow" ? "allow" : event.message
})
console.log(JSON.stringify(out))
"""
_KEPT = "Not changed. rlx keeps this agent's file tools in the project"


@pytest.fixture
def linked(tmp_path: Path) -> Path:
    """A project, and folders beside it that links in it lead to."""
    project = tmp_path / "project"
    for each in (project / "src", tmp_path / "shared" / "deep", tmp_path / "temp"):
        each.mkdir(parents=True)
    (tmp_path / "shared" / "there.txt").write_text("x")
    (project / "own.txt").write_text("x")
    for name, to in (
        ("docs", "../shared"),
        ("deep", "../shared/deep"),
        ("file", "../shared/there.txt"),
        ("not_there", "../shared/new.txt"),
        ("round_about", "docs/new.txt"),
        ("up", "deep/../new.txt"),
        ("loop", "loop"),
        ("inner", "src"),
        ("scratch", "../temp"),
        ("same", "own.txt"),
    ):
        try:
            (project / name).symlink_to(to)
        except OSError:
            pytest.skip("no links here")
    (tmp_path / "shared" / "back").symlink_to(project / "own.txt")
    return project


def _of_files(project: Path, *calls: tuple[str, ...], **options: Any) -> list[str]:
    given = {"tools": [], "check": [], "asks": False, "within": [str(project.parent / "temp")]}
    return _in_node(project, _FILES, {"options": {**given, **options}, "calls": calls})


def test_a_link_out_of_the_project_is_no_way_out(linked: Path) -> None:
    """opencode writes through a link, makes the file one leads to, and takes the link itself
    away: where each of those is counts, not how the path is written."""
    outside = str(linked.parent / "shared" / "back")
    out = ["docs/there.txt", "docs/new/x.txt", "file", "not_there", "round_about", "up", "loop/x"]
    said = _of_files(linked, *(("edit", each) for each in (*out, outside)))
    assert [each.startswith(_KEPT) for each in said] == [True] * 8, said
    shared = (linked.parent / "shared").resolve()
    assert f"and {shared / 'new.txt'} is in neither" in said[3], "it says where it leads"
    assert _of_files(linked, ("edit", "own.txt", "docs/x"))[0].startswith(_KEPT), "any of them"


def test_a_link_that_stays_with_the_agent_is_no_matter(linked: Path) -> None:
    fine = ["own.txt", "new.txt", "a/new/folder/x.txt", "inner/x.txt", "scratch/x.txt", "same"]
    assert _of_files(linked, *(("edit", each) for each in fine)) == ["allow"] * 6
    by_link = [str(linked / "scratch")]  # as macOS's /tmp is one
    assert _of_files(linked, ("edit", "../temp/x"), within=by_link) == ["allow"]
    assert _of_files(linked, ("edit", "docs/x"), within=None) == ["allow"], "one with no limit"
    assert _of_files(linked, ("read", "docs/there.txt")) == ["allow"], "reading is not held"


@pytest.mark.parametrize("within", [None, []])
def test_no_link_leads_a_file_tool_into_what_is_rlxs_own(
    linked: Path, within: list[str] | None
) -> None:
    shut = [str(linked.parent / "shared")]
    calls = [(action, file) for action in ("read", "edit") for file in ("docs/x", "file")]
    said = _of_files(linked, *calls, ("read", "own.txt"), within=within, shut=shut)
    assert [each.startswith("Not done. ") for each in said] == [True] * 4 + [False]


def test_a_star_in_what_is_closed_stands_for_any_one_name(linked: Path) -> None:
    """The sign-ins of every account are closed so: by a link too, with what the database keeps
    beside it, and where an account's folder is a link itself."""
    accounts, elsewhere = linked.parent / "accounts", linked.parent / "elsewhere"
    for folder in (accounts / "2" / "data", elsewhere):
        folder.mkdir(parents=True)
        for name in ("opencode.db", "opencode.db-wal", "notes.txt"):
            (folder / name).write_text("x")
    (accounts / "2" / "opencode.db").write_text("x")
    (accounts / "3").symlink_to(elsewhere)
    (linked / "two").symlink_to(accounts / "2")
    (linked / "three").symlink_to(elsewhere)
    (linked / "sign_ins").symlink_to(accounts / "2" / "opencode.db")
    shut = [str(accounts / "*" / "opencode.db")]
    kept = ["sign_ins", "two/opencode.db", "two/opencode.db-wal", "three/opencode.db"]
    kept += [str(accounts / "4" / "opencode.db")]
    said = _of_files(linked, *(("read", each) for each in kept), within=None, shut=shut)
    assert [each.startswith("Not done. ") for each in said] == [True] * 5, said
    fine = ["two/data/opencode.db", "two/data/notes.txt", "three/notes.txt", "own.txt"]
    said = _of_files(linked, *(("read", each) for each in fine), within=None, shut=shut)
    assert said == ["allow"] * 4, "one name, and no more than it"
