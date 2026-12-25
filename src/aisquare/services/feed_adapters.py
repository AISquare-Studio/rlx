"""Adapters that read outside sources as feed items.

These readers belong to the watcher's feed step. They do not write board events, wake an
agent, or inject a prompt. A later publisher stores their :class:`feeds.Read` answers.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime

from aisquare.core.config import FeedCommand, load_config
from aisquare.core.spawn import untraced_env
from aisquare.models import ProjectInfo
from aisquare.services import feeds, github_prs

OUTPUT_MAX = 1_000_000
LINES_MAX = 1_000
COMMAND_TIMEOUT = 60.0

Runner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]


def _run_command(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(command),
        capture_output=True,
        text=True,
        timeout=COMMAND_TIMEOUT,
        check=False,
        env=untraced_env(),
    )


def command_line(name: str, line: Mapping[str, object], now: datetime) -> feeds.Item:
    """Normalize one command's JSON object, then apply the feed item's strict schema."""
    raw = dict(line)
    own = str(raw.get("id") or "").strip()
    if not own:
        raise feeds.Refused("id: an item needs an id")
    if "feed" in raw and raw["feed"] != name:
        raise feeds.Refused("feed: a command writes its own feed alone")
    raw["feed"] = name
    raw["id"] = own if own.startswith(f"{name}:") else f"{name}:{own}"
    raw.setdefault("at", now.isoformat())
    return feeds.check(raw)


class Command:
    """A user's command that prints feed items as JSON lines."""

    adapter = "command"

    def __init__(
        self,
        name: str,
        command: list[str],
        *,
        every: float = 300,
        shape: feeds.Shape = "stream",
        runner: Runner | None = None,
    ) -> None:
        self.id = name
        self.name = name
        self.command = command
        self.every = float(every)
        self.shape = shape
        self._runner = runner or _run_command
        self.said = f"Items printed by your {name} command."

    def read(self, reach: feeds.Reach, cursor: str) -> feeds.Read:
        if not self.command:
            raise feeds.NotRead(feeds.NOT_CONNECTED)
        try:
            done = self._runner(self.command)
        except (OSError, subprocess.SubprocessError) as exc:
            raise feeds.NotRead(feeds.UNREACHABLE) from exc
        if done.returncode != 0 or len(done.stdout) > OUTPUT_MAX:
            raise feeds.NotRead(feeds.UNREACHABLE)
        lines = [raw for raw in done.stdout.splitlines() if raw.strip()]
        if len(lines) > LINES_MAX:
            raise feeds.NotRead(feeds.UNREACHABLE)
        found: list[feeds.Item] = []
        for raw in lines:
            try:
                parsed = json.loads(raw)
            except ValueError as exc:
                raise feeds.NotRead(feeds.UNREACHABLE) from exc
            if not isinstance(parsed, dict):
                raise feeds.NotRead(feeds.UNREACHABLE)
            found.append(command_line(self.id, parsed, reach.now))
        digest = hashlib.sha256(done.stdout.encode()).hexdigest()[:24]
        projects = {item.project for item in found}
        return feeds.Read(
            None if cursor == digest else tuple(found),
            cursor=digest,
            said=self.said,
            project=projects.pop() if len(projects) == 1 else feeds.ALL,
            connection="this machine",
            as_of=reach.now,
        )


def configured_commands() -> tuple[Command, ...]:
    """The user's ``[feeds.<name>]`` command tables, in declared order."""

    def read(settings: FeedCommand, name: str) -> Command:
        return Command(name, settings.run, every=settings.every, shape=settings.shape)

    try:
        commands = load_config(copy=False).feeds.commands()
    except Exception:
        return ()
    return tuple(read(settings, name) for name, settings in commands.items())


def _projects(reach: feeds.Reach) -> list[ProjectInfo]:
    wanted: tuple[str, ...]
    if reach.only is not None:
        wanted = (reach.only,)
    elif reach.named:
        wanted = reach.named
    else:
        return list(reach.known.values())
    return [reach.known[one] for one in wanted if one in reach.known]


def _at(state: github_prs.PrState, fallback: datetime) -> datetime:
    try:
        return datetime.fromisoformat(state.updated_at.replace("Z", "+00:00"))
    except ValueError:
        return fallback


def _review_items(
    project_id: str, repo: str, states: Sequence[github_prs.PrState], now: datetime
) -> list[feeds.Item]:
    found: list[feeds.Item] = []
    for state in states:
        at = _at(state, now)
        for reviewer in state.requested_reviewers:
            found.append(
                feeds.Item(
                    id=f"github-reviews:{repo}#{state.number}:{reviewer}@{state.updated_at}",
                    feed="github-reviews",
                    project=project_id,
                    kind="review",
                    title=f"Review {repo}#{state.number}: {state.title}",
                    owner=f"@{reviewer.lstrip('@')}",
                    from_=f"@{state.author.lstrip('@')}" if state.author else "",
                    link=state.url,
                    at=at,
                    changed_at=at,
                )
            )
    return found


class GitHubReviews:
    """Review requests on open pull requests, read through the existing conditional reader."""

    id = "github-reviews"
    name = "GitHub reviews"
    adapter = "github"
    shape: feeds.Shape = "list"
    every = 120.0
    said = "Open GitHub review requests; a row leaves when its request or pull request leaves."

    def read(self, reach: feeds.Reach, cursor: str) -> feeds.Read:
        found: list[feeds.Item] = []
        why = ""
        attempted = 0
        failed = 0
        for project in _projects(reach):
            repo = github_prs.repo_of(project.root)
            if repo is None:
                continue
            attempted += 1
            cache = github_prs.Cache.load()
            try:
                read = github_prs.read_pull_requests(repo, cache)
            except github_prs.GhError:
                failed += 1
                why = feeds.UNREACHABLE
                continue
            finally:
                cache.save()
            if not read.complete:
                why = feeds.UNREACHABLE
            found += _review_items(project.id, repo, read.states, reach.now)
        if attempted and failed == attempted:
            raise feeds.NotRead(feeds.UNREACHABLE)
        digest = hashlib.sha256()
        for item in found:
            digest.update(item.model_dump_json().encode())
        content = digest.hexdigest()[:24]
        return feeds.Read(
            None if cursor == content and not why else tuple(found),
            cursor=content,
            said=self.said,
            project=feeds.ALL,
            connection="gh",
            as_of=reach.now,
            why=why,
        )
