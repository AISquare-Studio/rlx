"""The sidebar's ``+``: *From this computer* or *Clone from GitHub* (#95, the owner's sandbox
feedback F on 0.10.2), in the whole app.

A clone here is real git cloning a LOCAL bare repository (``tests.test_git_clone``'s): the two
attempts ``services.git_clone.attempts`` hands the view stand in for SSH and HTTPS, so nothing
reaches the network or GitHub. Onboarding's own run (``services.onboarding.onboard``, the CLI as
a subprocess) is a stand-in that registers the folder, as ``init`` does.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widgets import Button, Input, OptionList, Static

from aisquare.cli.ui.add_menu import CLONE_FROM_GITHUB, FROM_THIS_COMPUTER, TITLE, AddMenu
from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.views.clone import CloneView
from aisquare.cli.ui.views.onboard import OnboardView, ProjectTree
from aisquare.core.store import store_session
from aisquare.models import ProjectInfo
from aisquare.services import git_clone, onboarding
from aisquare.services.git_clone import Attempt, Repo
from aisquare.services.onboarding import OnboardOutcome
from tests import test_ui_shell as ui_suite
from tests import toast_log
from tests.test_git_clone import GIT, bare_repo, stand_in_ssh
from tests.test_ui_shell import Script, drive, from_welcome, seed, settle
from tests.ui_workers import settle_until

# The UI suite's fixtures, bound here so pytest finds them for this module's tests
# (``no_real_tmux`` is autouse there: every tmux call held to a private socket).
no_real_tmux = ui_suite.no_real_tmux
script = ui_suite.script

needs_git = pytest.mark.skipif(GIT is None, reason="git is not installed")

HELD = "a-group-no-worker-is-in"
"""``settle_until``'s group while a test holds the clone worker on purpose: the settle then waits
for none of the page's workers (``tests.ui_workers.settle_page``), only for its messages."""


def screen_words(app: FleetApp) -> str:
    """Everything the screen on top draws, line by line, as plain text."""
    return "\n".join(strip.text for strip in app.screen._compositor.render_strips())


def shown(widget: Static) -> str:
    return str(getattr(widget.visual, "plain", widget.visual))


async def quiet(app: FleetApp, group: str | None = None) -> None:
    """``settle``; with ``group`` (:data:`HELD`), while a worker is held: its messages only."""
    if group is None:
        await settle(app)
    else:
        await settle_until(app, lambda: True, group=group)


async def open_the_menu(pilot: Pilot[None], app: FleetApp, group: str | None = None) -> AddMenu:
    await pilot.click("#add-project")
    await quiet(app, group)
    menu = app.screen
    assert isinstance(menu, AddMenu), "the + opens its menu"
    return menu


async def choose(pilot: Pilot[None], app: FleetApp, entry: str, group: str | None = None) -> None:
    menu = await open_the_menu(pilot, app, group)
    options = menu.query_one(OptionList)
    options.highlighted = options.get_option_index(entry)
    await pilot.press("enter")
    await quiet(app, group)


async def open_clone(pilot: Pilot[None]) -> tuple[FleetApp, CloneView]:
    app = await from_welcome(pilot)
    await choose(pilot, app, CLONE_FROM_GITHUB)
    assert app.content.current == "clone"
    return app, app.content.query_one(CloneView)


async def fill(
    app: FleetApp, view: CloneView, parent: Path, repo: str, group: str | None = None
) -> None:
    view.query_one("#clone-parent", Input).value = str(parent)
    view.query_one("#clone-repo", Input).value = repo
    await quiet(app, group)


@dataclass
class Tried:
    """What the view is to try (:attr:`plan`, local paths: no network), and each repository it
    asked ``git_clone.attempts`` for."""

    plan: list[Attempt] = field(default_factory=list)
    asked: list[Repo] = field(default_factory=list)


def registers(onboarded: list[Path], held: dict[Path, threading.Event] | None = None) -> Any:
    """``services.onboarding.onboard`` as ``init`` registers a folder, with no subprocess: the
    project is ``prj_<folder's name>``. A folder in ``held`` waits for its event first."""

    def onboard(path: Path, **kwargs: Any) -> OnboardOutcome:
        onboarded.append(path)
        if held and path in held:
            held[path].wait(timeout=60)  # never longer than a run
        project_id = f"prj_{path.name}"
        with store_session() as store:
            store.onboard_project(ProjectInfo(id=project_id, root=path))
        return OnboardOutcome(path=path, project_id=project_id)

    return onboard


@pytest.fixture
def tried(monkeypatch: pytest.MonkeyPatch) -> Tried:
    seen = Tried()

    def attempts(repo: Repo) -> list[Attempt]:
        seen.asked.append(repo)
        return seen.plan

    monkeypatch.setattr(git_clone, "attempts", attempts)
    return seen


def test_plus_offers_from_this_computer_and_clone_from_github_and_no_adopt(
    tmp_path: Path, script: Script
) -> None:
    seed(tmp_path, ("prj_a", "alpha", None))

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = await from_welcome(pilot)
        menu = await open_the_menu(pilot, app)
        options = menu.query_one(OptionList)
        seen: dict[str, Any] = {
            "entries": [
                (options.get_option_at_index(i).id, str(options.get_option_at_index(i).prompt))
                for i in range(options.option_count)
            ],
            "title": menu.query_one("#add-menu").border_title,
            "words": screen_words(app),
        }
        await pilot.press("escape")
        await settle(app)
        seen["after esc"] = (isinstance(app.screen, AddMenu), app.content.current)
        await choose(pilot, app, FROM_THIS_COMPUTER)
        tree = app.content.query_one(OnboardView).query_one(ProjectTree)
        seen["from this computer"] = (app.content.current, tree.region.height > 0)
        await choose(pilot, app, CLONE_FROM_GITHUB)
        clone_tree = app.content.query_one(CloneView).query_one(ProjectTree)
        seen["clone"] = (app.content.current, clone_tree.region.height > 0)
        seen["clone words"] = screen_words(app)
        return seen

    seen = drive(go)
    assert seen["entries"] == [
        (FROM_THIS_COMPUTER, "From this computer"),
        (CLONE_FROM_GITHUB, "Clone from GitHub"),
    ]
    assert seen["title"] == TITLE == "Add a project"
    assert "Adopt" not in seen["words"] and "adopt" not in seen["words"]
    assert seen["after esc"] == (False, "welcome"), "Esc: the menu closed, nothing opened"
    assert seen["from this computer"] == ("onboard", True), "the folder picker onboarding uses"
    assert seen["clone"] == ("clone", True), "the same folder tree, to pick where it goes"
    assert "pick the folder to clone into, then paste the repository" in seen["clone words"]


@needs_git
def test_a_clone_falls_back_to_https_then_is_added_and_opened_as_a_folder_is(
    tmp_path: Path, script: Script, tried: Tried, monkeypatch: pytest.MonkeyPatch
) -> None:
    bare = bare_repo(tmp_path, "https-side", {"README.md": "cloned\n"})
    tried.plan = [Attempt("SSH", str(tmp_path / "no-ssh.git")), Attempt("HTTPS", str(bare))]
    parent = tmp_path / "Code"
    parent.mkdir()
    onboarded: list[Path] = []
    monkeypatch.setattr(onboarding, "onboard", registers(onboarded))

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app, view = await open_clone(pilot)
        await fill(app, view, parent, "https://github.com/octo/hello")
        seen: dict[str, Any] = {"verdict": shown(view.query_one("#clone-verdict", Static))}
        await pilot.click("#clone-run")
        await settle_until(app, lambda: app.content.current == "project-prj_hello")
        seen["open"] = app.content.current
        seen["log"] = list(view.log_lines)
        seen["result"] = shown(view.query_one("#clone-result", Static))
        seen["box"] = app.content.query_one(OnboardView).query_one("#onboard-path", Input).value
        seen["clone view after"] = (
            view.query_one("#clone-repo", Input).value,
            shown(view.query_one("#clone-verdict", Static)),
        )
        # The tester's NIT 1 on round 1: the last clone's result stayed under a new verdict.
        await choose(pilot, app, CLONE_FROM_GITHUB)
        seen["shown again"] = shown(view.query_one("#clone-result", Static))
        await fill(app, view, parent, "octo/hello")  # the folder just cloned: refused now
        seen["typed again"] = shown(view.query_one("#clone-verdict", Static))
        return seen

    seen = drive(go)
    target = parent / "hello"
    assert seen["verdict"] == f"✓ Clones octo/hello into {target}"
    assert (target / "README.md").read_text(encoding="utf-8") == "cloned\n"
    assert tried.asked == [Repo("octo", "hello")]
    assert seen["log"][0] == f"Trying SSH: {tmp_path / 'no-ssh.git'}"
    assert f"SSH did not work; trying HTTPS: {bare}" in seen["log"]
    assert seen["result"].startswith(f"✓ Cloned octo/hello into {target} over HTTPS")
    assert onboarded == [target], "added as a project, as a folder picked there is"
    assert seen["box"] == str(target)
    assert seen["open"] == "project-prj_hello", "and opened"
    assert seen["clone view after"] == ("", git_clone.PASTE_HINT), "ready for the next clone"
    assert seen["shown again"] == "", "shown again, the last clone's result has gone"
    assert seen["typed again"] == f"✗ {target} already exists and is not empty: pick another folder"


def test_a_non_empty_folder_is_refused_and_nothing_is_cloned(
    tmp_path: Path, script: Script, tried: Tried
) -> None:
    parent = tmp_path / "Code"
    (parent / "hello").mkdir(parents=True)
    (parent / "hello" / "notes.txt").write_text("mine", encoding="utf-8")

    async def go(pilot: Pilot[None]) -> tuple[str, bool, bool]:
        app, view = await open_clone(pilot)
        await fill(app, view, parent, "octo/hello")
        view.query_one("#clone-repo", Input).focus()
        await pilot.press("enter")  # Enter in the box: what Clone would do
        await settle(app)
        return (
            shown(view.query_one("#clone-verdict", Static)),
            view.query_one("#clone-run", Button).disabled,
            view.running,
        )

    verdict, disabled, running = drive(go)
    assert verdict == f"✗ {parent / 'hello'} already exists and is not empty: pick another folder"
    assert disabled and not running
    assert tried.asked == []
    assert sorted(p.name for p in (parent / "hello").iterdir()) == ["notes.txt"]


@needs_git
def test_a_clone_that_fails_both_ways_shows_one_tip_naming_no_command(
    tmp_path: Path, script: Script, tried: Tried
) -> None:
    tried.plan = [
        Attempt("SSH", str(tmp_path / "no-ssh.git")),
        Attempt("HTTPS", str(tmp_path / "no-https.git")),
    ]
    parent = tmp_path / "Code"
    parent.mkdir()

    async def go(pilot: Pilot[None]) -> tuple[str, str, bool, tuple[str, str]]:
        app, view = await open_clone(pilot)
        await fill(app, view, parent, "git@github.com:octo/hello.git")
        await pilot.click("#clone-run")
        await settle_until(app, lambda: view.outcome is not None)
        seen = (
            shown(view.query_one("#clone-result", Static)),
            str(app.content.current),
            view.query_one("#clone-run", Button).disabled,
        )
        # The tester's NIT 1 on round 1: a new verdict came with the last clone's result under it.
        view.query_one("#clone-repo", Input).value = "octo/other"
        await settle(app)
        typed = (
            shown(view.query_one("#clone-verdict", Static)),
            shown(view.query_one("#clone-result", Static)),
        )
        return (*seen, typed)

    result, current, disabled, typed = drive(go)
    assert result == f"✗ Could not clone octo/hello over SSH or HTTPS.\n{git_clone.tip()}"
    assert result.count("Tip:") == 1
    for command in ("gh ", "git ", "ssh-keygen", "ssh-add", "auth login", "`"):
        assert command not in result, command
    assert current == "clone", "nothing was added"
    assert not disabled, "it can be tried again"
    assert not (parent / "hello").exists()
    assert typed == (f"✓ Clones octo/other into {parent / 'other'}", ""), "no old result under it"


@needs_git
def test_cancel_stops_the_clone_and_keeps_nothing(
    tmp_path: Path, script: Script, tried: Tried, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The SSH attempt hangs (the person's ssh, a held stand-in, waits for a file nobody makes);
    while it does, progress and Cancel are shown and the boxes are off. Cancel ends it, nothing
    is kept, and HTTPS is never tried."""
    https_side = bare_repo(tmp_path, "https-side", {"b.txt": "b\n"})
    tried.plan = [
        Attempt("SSH", "git@example.invalid:octo/hello.git"),
        Attempt("HTTPS", str(https_side)),
    ]
    ssh = stand_in_ssh(tmp_path)
    monkeypatch.setenv("GIT_SSH_COMMAND", ssh.command)  # the person's own ssh, kept
    for name, value in ssh.env(hold=True).items():
        monkeypatch.setenv(name, value)
    parent = tmp_path / "Code"
    parent.mkdir()

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app, view = await open_clone(pilot)
        await fill(app, view, parent, "octo/hello")
        await pilot.click("#clone-run")
        # The clone is held on purpose: wait on no worker of ours, only the messages.
        await settle_until(app, ssh.started.exists, group=HELD)
        await settle_until(app, lambda: bool(view.log_lines), group=HELD)
        seen: dict[str, Any] = {
            "running": (view.running, view.query_one("#clone-cancel", Button).disabled),
            "boxes off": all(box.disabled for box in view.query(Input).results(Input)),
            "log so far": list(view.log_lines),
        }
        await pilot.click("#clone-cancel")
        await settle_until(app, lambda: view.outcome is not None, group=HELD, timeout=30)
        seen["result"] = shown(view.query_one("#clone-result", Static))
        seen["log"] = list(view.log_lines)
        seen["after"] = (view.running, view.query_one("#clone-cancel", Button).disabled)
        return seen

    # A cancel that does not work must fail this test, not hang it: the ssh is let go a minute
    # on, whatever happened, and the run's own shutdown then ends.
    safety = threading.Timer(60, ssh.release.touch)
    safety.start()
    try:
        seen = drive(go)
    finally:
        safety.cancel()
        ssh.release.touch()  # whatever still waits ends

    assert seen["running"] == (True, False), "while it runs, Cancel is offered"
    assert seen["boxes off"]
    assert seen["log so far"][0] == "Trying SSH: git@example.invalid:octo/hello.git"
    assert all("BatchMode=yes" in " ".join(argv) for argv in ssh.runs()), ssh.runs()
    assert seen["result"] == "Cancelled: nothing was kept."
    assert seen["after"] == (False, True)
    assert not (parent / "hello").exists(), "nothing is left at the target"
    assert not any("HTTPS" in line for line in seen["log"]), seen["log"]


@needs_git
def test_a_clone_that_lands_while_a_folder_is_being_added_is_added_after_it(
    tmp_path: Path, script: Script, tried: Tried, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tester's MINOR 1 on round 1: + ▸ From this computer adds ~/Code/demo (its doctor
    takes tens of seconds); meanwhile + ▸ Clone from GitHub clones octo/widget. The clone was
    never added, and nothing said so. It waits for demo's onboarding now, the log says so, and
    it is added and opened once demo is."""
    bare = bare_repo(tmp_path, "ssh-side", {"README.md": "widget\n"})
    tried.plan = [Attempt("SSH", str(bare)), Attempt("HTTPS", "unused")]
    parent = tmp_path / "Code"
    demo = parent / "demo"
    demo.mkdir(parents=True)
    target = parent / "widget"
    demo_may_end = threading.Event()
    onboarded: list[Path] = []
    monkeypatch.setattr(onboarding, "onboard", registers(onboarded, {demo: demo_may_end}))

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = await from_welcome(pilot)
        await choose(pilot, app, FROM_THIS_COMPUTER)
        adding = app.content.query_one(OnboardView)
        adding.query_one("#onboard-path", Input).value = str(demo)
        await settle(app)
        await pilot.click("#onboard-run")
        # demo's onboarding is held on purpose: wait on no worker of ours, only the messages.
        await settle_until(app, lambda: onboarded == [demo], group=HELD)
        await choose(pilot, app, CLONE_FROM_GITHUB, group=HELD)
        view = app.content.query_one(CloneView)
        await fill(app, view, parent, "octo/widget", group=HELD)
        await pilot.click("#clone-run")
        await settle_until(app, lambda: adding.waiting == [target], group=HELD, timeout=30)
        seen: dict[str, Any] = {
            "while demo is added": (app.content.current, adding.running, list(adding.log_lines)),
            "clone result": shown(view.query_one("#clone-result", Static)),
        }
        demo_may_end.set()
        await settle_until(app, lambda: app.content.current == "project-prj_widget", timeout=30)
        seen["open"] = app.content.current
        seen["waiting"] = list(adding.waiting)
        return seen

    safety = threading.Timer(60, demo_may_end.set)  # a broken wait fails, never hangs
    safety.start()
    try:
        seen = drive(go)
    finally:
        safety.cancel()
        demo_may_end.set()

    current, running, log = seen["while demo is added"]
    assert (current, running) == ("onboard", True), "on the Onboard view, demo still being added"
    assert f"Next: {target}, once this one is added" in log
    assert seen["clone result"].startswith(f"✓ Cloned octo/widget into {target} over SSH")
    assert onboarded == [demo, target], "the clone is added, after demo"
    with store_session() as store:
        roots = {project.id: project.root for project in store.list_projects()}
    assert roots.get("prj_demo") == demo and roots.get("prj_widget") == target
    assert seen["open"] == "project-prj_widget", "and opened, as a folder added there is"
    assert seen["waiting"] == []


def test_a_cloned_folder_that_cannot_be_added_says_so(
    tmp_path: Path, script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A folder handed on that onboarding refuses (gone from the disk since its clone) is not
    dropped in silence: a toast says it was not added, and why."""
    gone = tmp_path / "Code" / "widget"
    onboarded: list[Path] = []
    monkeypatch.setattr(onboarding, "onboard", registers(onboarded))

    async def go(pilot: Pilot[None]) -> tuple[bool, list[str]]:
        app = await from_welcome(pilot)
        told = toast_log.record(app)
        await choose(pilot, app, FROM_THIS_COMPUTER)
        started = app.content.query_one(OnboardView).add_folder(gone)
        await settle_until(app, lambda: bool(told))
        return started, told

    started, told = drive(go)
    assert not started and onboarded == []
    assert told == [f"{gone}: not added as a project: {gone} does not exist"]


@needs_git
def test_a_quit_mid_clone_cancels_it_and_does_not_wait_for_git(
    tmp_path: Path, script: Script, tried: Tried, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tester's MINOR 2 on round 1: ctrl+q while the SSH attempt hangs left the clone
    running, and rlx sat after the quit until git ended (the thread is joined at exit), a clone
    that then worked left unadded. The quit cancels it now: git and its ssh end, the partial
    folder goes, HTTPS is never tried, and the quit is over long before the ssh is let go."""
    https_side = bare_repo(tmp_path, "https-side", {"b.txt": "b\n"})
    tried.plan = [
        Attempt("SSH", "git@example.invalid:octo/hello.git"),
        Attempt("HTTPS", str(https_side)),
    ]
    ssh = stand_in_ssh(tmp_path)
    monkeypatch.setenv("GIT_SSH_COMMAND", ssh.command)  # the person's own ssh, kept
    for name, value in ssh.env(hold=True).items():
        monkeypatch.setenv(name, value)
    parent = tmp_path / "Code"
    parent.mkdir()

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app, view = await open_clone(pilot)
        await fill(app, view, parent, "octo/hello")
        await pilot.click("#clone-run")
        await settle_until(app, ssh.started.exists, group=HELD)
        seen: dict[str, Any] = {"partial": (parent / "hello" / ".git").is_dir()}
        seen["pressed"] = time.monotonic()
        await pilot.press("ctrl+q")
        seen["quit"] = app.return_code
        return seen

    # A quit that does not cancel must fail this test, not hang it: the ssh is let go a minute
    # on, and the run's own shutdown then ends.
    safety = threading.Timer(60, ssh.release.touch)
    safety.start()
    try:
        seen = drive(go)
        quit_took = time.monotonic() - seen["pressed"]
        let_go = ssh.release.exists()
    finally:
        safety.cancel()
        ssh.release.touch()  # whatever still waits ends

    assert seen["partial"], "git had made its folder: the clone was under way"
    assert seen["quit"] == 0, "ctrl+q quit"
    assert not let_go, f"the quit waited for the ssh to be let go ({quit_took:.1f}s)"
    assert quit_took < 30, quit_took
    assert not (parent / "hello").exists(), "nothing is left at the target"
