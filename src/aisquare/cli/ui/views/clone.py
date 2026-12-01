"""The + ▸ *Clone from GitHub* view: pick a folder, paste a repository, clone it into that folder,
then add it as a project as *From this computer* adds one (#95, the owner's sandbox feedback F
on 0.10.2).

The folder tree is onboarding's own (``views.onboard.ProjectTree``); picking a folder in it, or
typing one, fills *Into this folder*. *Repository* takes ``owner/repo``, an https link or an SSH
link (``services.git_clone.parse_repo``). The line under them says where the clone goes, or why
it cannot: a folder of that name already there and not empty is refused.

**Clone** runs ``services.git_clone.Cloning`` on a thread worker: SSH first, then HTTPS, with
git's progress shown as it comes and every step in the log. **Cancel** stops it; the partial
folder is removed. So does a quit (the view's unmount): a quit does not wait out a clone. A clone
that failed both ways says so with one short tip. A clone that worked posts :class:`RepoCloned`,
and the shell hands the folder to the Onboard view, which adds it and opens the project
(``FleetApp.on_repo_cloned``), once any onboarding running there has ended.

The result line is the last clone's: it goes when either box changes, or the view is shown again.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches
from textual.message import Message
from textual.widgets import Button, DirectoryTree, Input, RichLog, Static

from aisquare.cli.ui.views.onboard import ProjectTree
from aisquare.services import git_clone
from aisquare.services.git_clone import Attempt, CloneOutcome, CloneRefused, Repo

CLONE_WORKER = "clone-repo"
"""The worker a clone runs on. It writes a folder, so Update and Uninstall refuse while it runs
(``app._writing_workers``); a quit cancels it instead (:meth:`CloneView.on_unmount`)."""

HINT = "Clone from GitHub — pick the folder to clone into, then paste the repository:"
PICK_A_FOLDER = "Pick the folder to clone into: in the tree, or type its path."
PARENT_PLACEHOLDER = "~/Code"
REPO_PLACEHOLDER = "owner/repo, or its https or SSH link"

AttemptsFor = Callable[[Repo], Sequence[Attempt]]


class RepoCloned(Message):
    """A repository was cloned into ``path``: the shell adds it as a project."""

    def __init__(self, path: Path, repo: Repo) -> None:
        self.path = path
        self.repo = repo
        super().__init__()


@dataclass(frozen=True)
class CloneVerdict:
    """What the two boxes say together: where the clone goes, or why it cannot go yet."""

    repo: Repo | None = None
    target: Path | None = None
    problem: str | None = None
    """Why it cannot be cloned as typed (shown in red)."""
    missing: str | None = None
    """What is still to fill in (shown dim)."""

    @property
    def ok(self) -> bool:
        return self.target is not None and self.repo is not None and self.problem is None

    def text(self) -> Text:
        if self.problem is not None:
            return Text(f"✗ {self.problem}", style="red")
        if self.ok and self.repo is not None:
            return Text(f"✓ Clones {self.repo.slug} into {self.target}", style="green")
        return Text(self.missing or "", style="dim")


def parent_folder(text: str) -> Path | None:
    """The folder *Into this folder* names: ``~`` expanded, a relative path read from home."""
    typed = text.strip()
    if not typed:
        return None
    folder = Path(typed).expanduser()
    return folder if folder.is_absolute() else Path.home() / folder


def judge(parent_text: str, repo_text: str) -> CloneVerdict:
    """The verdict for what the two boxes hold: the folder first, then the repository."""
    parent = parent_folder(parent_text)
    if parent is not None and not parent.is_dir():
        return CloneVerdict(problem=f"{parent} is not a folder")
    if not repo_text.strip():
        return CloneVerdict(missing=PICK_A_FOLDER if parent is None else git_clone.PASTE_HINT)
    try:
        repo = git_clone.parse_repo(repo_text)
    except CloneRefused as refused:
        return CloneVerdict(problem=str(refused))
    if parent is None:
        return CloneVerdict(repo=repo, missing=PICK_A_FOLDER)
    target = git_clone.target_folder(parent, repo)
    return CloneVerdict(repo=repo, target=target, problem=git_clone.target_refusal(target))


def outcome_text(repo: Repo, outcome: CloneOutcome) -> Text:
    """What a finished clone says: cloned, cancelled, or why not (with the one tip when git
    failed every way it was tried)."""
    if outcome.ok:
        return Text(
            f"✓ Cloned {repo.slug} into {outcome.target} over {outcome.way}: adding it as a "
            "project…",
            style="green",
        )
    if outcome.cancelled:
        kept = f" ({outcome.left})" if outcome.left else ": nothing was kept"
        return Text(f"Cancelled{kept}.", style="yellow")
    if outcome.exhausted:
        ways = " or ".join(way for way, _ in outcome.failures)
        said = Text(f"✗ Could not clone {repo.slug} over {ways}.\n", style="red")
        said.append(git_clone.tip(repo.host), style="dim")
        return said
    return Text(f"✗ {outcome.error or 'the clone did not finish'}", style="red")


class CloneView(Vertical):
    """Folder tree + *Into this folder* + *Repository* + Clone/Cancel + git's progress."""

    DEFAULT_CSS = """
    CloneView { padding: 1 2; }
    CloneView .hint { height: auto; }
    CloneView #clone-body { height: 1fr; }
    CloneView #clone-tree { width: 40%; min-width: 24; border-right: solid $primary; }
    CloneView #clone-form { width: 1fr; padding: 0 0 0 1; }
    CloneView .clone-label { height: 1; color: $text-muted; }
    CloneView #clone-parent, CloneView #clone-repo { margin-bottom: 1; }
    CloneView #clone-verdict, CloneView #clone-result { height: auto; margin-bottom: 1; }
    CloneView #clone-buttons { height: auto; margin-bottom: 1; }
    CloneView #clone-buttons Button { margin-right: 1; }
    CloneView #clone-progress { height: 1; color: $text-muted; }
    CloneView #clone-log { height: 1fr; min-height: 4; border: round $primary; }
    """

    def __init__(
        self,
        root: Path | None = None,
        *,
        attempts_for: AttemptsFor | None = None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__(id=id, classes=classes)
        self.root = root if root is not None else Path.home()
        self._attempts_for = attempts_for
        self.verdict = judge("", "")
        self.running = False
        self.outcome: CloneOutcome | None = None
        self.log_lines: list[str] = []
        self._cloning: git_clone.Cloning | None = None

    def compose(self) -> ComposeResult:
        yield Static(HINT, classes="hint")
        with Horizontal(id="clone-body"):
            yield ProjectTree(self.root, id="clone-tree")
            with Vertical(id="clone-form"):
                yield Static("Into this folder", classes="clone-label")
                yield Input(placeholder=PARENT_PLACEHOLDER, id="clone-parent")
                yield Static("Repository", classes="clone-label")
                yield Input(placeholder=REPO_PLACEHOLDER, id="clone-repo")
                yield Static(self.verdict.text(), id="clone-verdict")
                with Horizontal(id="clone-buttons"):
                    yield Button("Clone", variant="primary", id="clone-run", disabled=True)
                    yield Button("Cancel", id="clone-cancel", disabled=True)
                yield Static("", id="clone-result")
                yield Static("", id="clone-progress")
                yield RichLog(id="clone-log", wrap=True, markup=False, highlight=False)

    def on_mount(self) -> None:
        self.query_one(ProjectTree).focus()

    def on_unmount(self) -> None:
        """The view goes (the app quits): a clone still running is cancelled, its git ended
        and its partial folder removed. Left running, it held the quit for as long as git took
        (asyncio.run joins the thread), and one that then worked was never added."""
        cloning = self._cloning
        if cloning is not None:
            cloning.cancel()

    def shown_again(self) -> None:
        """The shell shows the view again: the last clone's result goes, and the boxes are
        judged again (the disk may have changed). Not while a clone runs: that one is still
        being shown."""
        if self.running:
            return
        self._forget_result()
        self.judge_boxes()

    # ---------------------------------------------------------------- the two boxes

    def on_directory_tree_directory_selected(self, event: DirectoryTree.DirectorySelected) -> None:
        event.stop()
        self.query_one("#clone-parent", Input).value = str(event.path)

    def on_directory_tree_file_selected(self, event: DirectoryTree.FileSelected) -> None:
        event.stop()  # a file is no folder to clone into

    @on(Input.Changed, "#clone-parent, #clone-repo")
    def _typed(self, event: Input.Changed) -> None:
        event.stop()
        self._forget_result()  # a new verdict: the last clone's result is not about it
        self.judge_boxes()

    @on(Input.Submitted, "#clone-parent, #clone-repo")
    def _submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.start()

    def judge_boxes(self) -> None:
        """Judge the two boxes again; the verdict line and the Clone button follow."""
        parent = self.query_one("#clone-parent", Input).value
        repo = self.query_one("#clone-repo", Input).value
        self.verdict = judge(parent, repo)
        self.query_one("#clone-verdict", Static).update(self.verdict.text())
        self.query_one("#clone-run", Button).disabled = not self.verdict.ok or self.running

    # ---------------------------------------------------------------- the clone

    @on(Button.Pressed, "#clone-run")
    def _run_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.start()

    @on(Button.Pressed, "#clone-cancel")
    def _cancel_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.cancel()

    def start(self) -> bool:
        """Clone what the boxes say; ``False`` when there is nothing valid to clone (or a clone
        runs already)."""
        self.judge_boxes()  # the disk may have changed since the last keystroke
        verdict = self.verdict
        if self.running or not verdict.ok or verdict.repo is None or verdict.target is None:
            return False
        repo, target = verdict.repo, verdict.target
        app = self.app
        tried = (self._attempts_for or git_clone.attempts)(repo)
        self._cloning = git_clone.Cloning(
            target,
            tried,
            say=lambda line: app.call_from_thread(self._append_log, line),
            progress=lambda text: app.call_from_thread(self._show_progress, text),
        )  # a listener that raises (the app has quit) is told no more: ``Cloning._tell``
        self.running = True
        self.outcome = None
        self.log_lines = []
        self._paint_running()
        self._forget_result()
        self.query_one("#clone-log", RichLog).clear()
        self._clone(app, repo, self._cloning)
        return True

    def cancel(self) -> None:
        """Stop the clone that runs: its partial folder is removed, and nothing is added."""
        cloning = self._cloning
        if not self.running or cloning is None:
            return
        cloning.cancel()
        self.query_one("#clone-cancel", Button).disabled = True
        self._show_progress("Cancelling…")

    @work(thread=True, exclusive=True, name=CLONE_WORKER, group=CLONE_WORKER, exit_on_error=False)
    def _clone(self, app: App[Any], repo: Repo, cloning: git_clone.Cloning) -> None:
        """git runs here, off the UI thread; every line goes back onto it."""
        try:
            outcome = cloning.run()
        except Exception as exc:  # `run` does not raise for git; this is the belt to its braces
            outcome = CloneOutcome(
                cloning.target, error=f"the clone crashed: {exc or type(exc).__name__}"
            )
        # After a quit (it cancelled the clone) the app has stopped, or its view has gone:
        # the outcome has nowhere to go.
        with contextlib.suppress(RuntimeError, NoMatches):
            app.call_from_thread(self._finish, repo, outcome)

    def _append_log(self, line: str) -> None:
        self.log_lines.append(line)
        self.query_one("#clone-log", RichLog).write(line)

    def _show_progress(self, text: str) -> None:
        self.query_one("#clone-progress", Static).update(Text(text))

    def _forget_result(self) -> None:
        self.query_one("#clone-result", Static).update("")

    def _paint_running(self) -> None:
        for box in self.query(Input).results(Input):
            box.disabled = self.running
        self.query_one("#clone-cancel", Button).disabled = not self.running
        self.query_one("#clone-run", Button).disabled = self.running or not self.verdict.ok

    def _finish(self, repo: Repo, outcome: CloneOutcome) -> None:
        self.running = False
        self._cloning = None
        self.outcome = outcome
        self._show_progress("")
        self._paint_running()
        self.query_one("#clone-result", Static).update(outcome_text(repo, outcome))
        if outcome.ok:
            # Ready for the next one: the box empties (the folder picked stays), and the line
            # under it asks for a repository again rather than refuse the folder just made.
            # Quietly: the result just shown is about this clone, and stays.
            box = self.query_one("#clone-repo", Input)
            with box.prevent(Input.Changed):
                box.value = ""
            self.post_message(RepoCloned(outcome.target, repo))
        self.judge_boxes()
