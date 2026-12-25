"""Outside feed adapters: command output and GitHub review requests."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.config import FeedsSettings, load_config, save_config
from aisquare.models import ProjectInfo
from aisquare.services import feed_adapters, feeds, github_prs
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
PROJECT = ProjectInfo(id="prj_app", root=Path("/feed-app"))


def _reach() -> feeds.Reach:
    return feeds.Reach(now=NOW, here=PROJECT.id, known={PROJECT.id: PROJECT})


def _line(number: int = 1, **extra: object) -> dict[str, object]:
    return {"id": str(number), "kind": "note", "title": f"item {number}", **extra}


def _done(lines: Sequence[Mapping[str, object]]) -> subprocess.CompletedProcess[str]:
    text = "".join(json.dumps(line) + "\n" for line in lines)
    return subprocess.CompletedProcess(["feed-command"], 0, text, "")


def test_a_command_line_becomes_an_item_and_an_unchanged_answer_uses_its_cursor() -> None:
    adapter = feed_adapters.Command("local", ["feed-command"], runner=lambda _: _done([_line()]))

    first = adapter.read(_reach(), "")
    second = adapter.read(_reach(), first.cursor)

    assert first.items is not None
    assert first.items[0].id == "local:1"
    assert first.items[0].feed == "local"
    assert first.items[0].at == NOW
    assert second.items is None
    assert second.cursor == first.cursor


def test_a_command_line_with_message_text_is_refused_by_field_name() -> None:
    with pytest.raises(feeds.Refused, match="text"):
        feed_adapters.command_line("local", _line(text="not an item"), NOW)


def test_a_command_link_must_be_http_https_or_rlx() -> None:
    with pytest.raises(feeds.Refused, match="link"):
        feed_adapters.command_line("local", _line(link="file:///tmp/item"), NOW)

    item = feed_adapters.command_line("local", _line(link="https://example.test/item"), NOW)
    assert item.link == "https://example.test/item"


def test_a_long_bracketed_command_title_is_cut_to_one_plain_line() -> None:
    item = feed_adapters.command_line(
        "local", _line(title="[b]8750[/b] " + "x" * 5_000 + "\nnext"), NOW
    )

    assert item.title.startswith("[b]8750[/b]")
    assert item.title.endswith("…")
    assert len(item.title) == feeds.TITLE_MAX
    assert "\n" not in item.title


@pytest.mark.parametrize(
    "result",
    [
        subprocess.CompletedProcess(["feed-command"], 1, "", "failed"),
        subprocess.CompletedProcess(["feed-command"], 0, "not json\n", ""),
    ],
)
def test_a_failed_or_malformed_command_is_not_read(
    result: subprocess.CompletedProcess[str],
) -> None:
    adapter = feed_adapters.Command("local", ["feed-command"], runner=lambda _: result)

    with pytest.raises(feeds.NotRead):
        adapter.read(_reach(), "")


def test_a_command_timeout_is_not_read() -> None:
    def timeout(_: Sequence[str]) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(["feed-command"], 60)

    adapter = feed_adapters.Command("local", ["feed-command"], runner=timeout)
    with pytest.raises(feeds.NotRead):
        adapter.read(_reach(), "")


def test_an_oversized_command_answer_is_not_read() -> None:
    result = subprocess.CompletedProcess(
        ["feed-command"], 0, " " * (feed_adapters.OUTPUT_MAX + 1), ""
    )
    adapter = feed_adapters.Command("local", ["feed-command"], runner=lambda _: result)

    with pytest.raises(feeds.NotRead):
        adapter.read(_reach(), "")


def test_feed_command_settings_use_the_declared_toml_tables() -> None:
    config = load_config()
    config.feeds = FeedsSettings.model_validate(
        {"handles": [], "local": {"run": ["feed-command"], "every": 5, "shape": "list"}}
    )
    save_config(config)

    [adapter] = feed_adapters.configured_commands()
    assert (adapter.id, adapter.every, adapter.shape) == ("local", 5.0, "list")
    assert adapter.command == ["feed-command"]


def test_a_failed_list_read_keeps_rows_and_the_next_complete_read_removes_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers = iter(
        [
            _done([_line(1), _line(2)]),
            subprocess.CompletedProcess(["feed-command"], 1, "", "failed"),
            _done([]),
        ]
    )
    adapter = feed_adapters.Command(
        "local", ["feed-command"], shape="list", every=60, runner=lambda _: next(answers)
    )
    feeds._KEPT.clear()
    monkeypatch.setattr(feeds, "_now", lambda: NOW)

    first_feed, first_rows = feeds._read_one(adapter, _reach())
    failed_feed, failed_rows = feeds._read_one(adapter, _reach())
    final_feed, final_rows = feeds._read_one(adapter, _reach())
    feeds._KEPT.clear()

    assert first_feed.state == "ok" and len(first_rows) == 2
    assert failed_feed.state == "error"
    assert failed_feed.as_of == first_feed.as_of
    assert [item.id for item in failed_rows] == ["local:1", "local:2"]
    assert final_feed.state == "ok" and final_rows == ()


def test_twenty_outside_items_write_no_board_line_and_wake_or_inject_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(team_service, "_emit", lambda *a, **k: calls.append("board"))
    monkeypatch.setattr(fleet_service, "nudge_manager", lambda *a, **k: calls.append("nudge"))
    monkeypatch.setattr(
        team_service, "hook_prompt_heartbeat", lambda *a, **k: calls.append("prompt")
    )
    adapter = feed_adapters.Command(
        "local", ["feed-command"], runner=lambda _: _done([_line(n) for n in range(20)])
    )

    read = adapter.read(_reach(), "")

    assert read.items is not None and len(read.items) == 20
    assert calls == []


def test_an_unread_feed_becomes_stale_after_three_intervals() -> None:
    last_read = NOW - timedelta(seconds=181)

    assert feeds._health(last_read, 60, "", NOW) == "stale"
    assert feeds._health(last_read, 60, "", NOW) != "ok"


class FakeCache(github_prs.Cache):
    def __init__(self, listed: list[dict[str, Any]]) -> None:
        super().__init__()
        self.listed = listed

    def get(self, path: str) -> Any:
        if "/pulls?" in path:
            return self.listed
        if path.endswith("/reviews?per_page=100"):
            return []
        return {"check_runs": []}


def _pr(number: int = 12) -> dict[str, Any]:
    return {
        "number": number,
        "title": "wire auth",
        "html_url": f"https://example.test/pull/{number}",
        "head": {"sha": "abc123"},
        "updated_at": "2026-12-25T11:30:00Z",
        "user": {"login": "author-a"},
        "requested_reviewers": [{"login": "reviewer-a"}],
        "requested_teams": [],
    }


def test_the_github_reader_keeps_review_request_identity() -> None:
    read = github_prs.read_pull_requests("acme/app", FakeCache([_pr()]))

    assert read.complete
    [state] = read.states
    assert state.author == "author-a"
    assert state.requested_reviewers == ("reviewer-a",)
    assert state.updated_at == "2026-12-25T11:30:00Z"


def test_a_full_github_page_is_not_a_complete_list() -> None:
    read = github_prs.read_pull_requests("acme/app", FakeCache([_pr(n) for n in range(100)]))

    assert len(read.states) == 100
    assert not read.complete


def test_a_github_review_request_becomes_an_owned_review_item(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(github_prs, "repo_of", lambda _: "acme/app")
    state = github_prs.read_pull_requests("acme/app", FakeCache([_pr()])).states[0]
    monkeypatch.setattr(
        github_prs,
        "read_pull_requests",
        lambda repo, cache: github_prs.PrRead([state], complete=True),
    )
    adapter = feed_adapters.GitHubReviews()

    read = adapter.read(_reach(), "")

    assert read.items is not None
    [item] = read.items
    assert item.id.startswith("github-reviews:acme/app#12:")
    assert item.kind == "review"
    assert item.owner == "@reviewer-a"
    assert item.from_ == "@author-a"
    assert item.title == "Review acme/app#12: wire auth"
    assert item.link == "https://example.test/pull/12"
    assert item.at == datetime(2026, 12, 25, 11, 30, tzinfo=UTC)
    assert read.why == ""


def test_a_partial_github_read_keeps_items_and_marks_the_read_not_whole(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(github_prs, "repo_of", lambda _: "acme/app")
    state = github_prs.read_pull_requests("acme/app", FakeCache([_pr()])).states[0]
    monkeypatch.setattr(
        github_prs,
        "read_pull_requests",
        lambda repo, cache: github_prs.PrRead([state], complete=False),
    )

    read = feed_adapters.GitHubReviews().read(_reach(), "")

    assert read.items is not None and len(read.items) == 1
    assert read.why == feeds.UNREACHABLE


def test_a_github_failure_is_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(github_prs, "repo_of", lambda _: "acme/app")

    def failed(repo: str, cache: github_prs.Cache) -> github_prs.PrRead:
        raise github_prs.GhError("unavailable")

    monkeypatch.setattr(github_prs, "read_pull_requests", failed)
    with pytest.raises(feeds.NotRead):
        feed_adapters.GitHubReviews().read(_reach(), "")


def test_a_partial_read_preserves_only_the_unread_repository(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = ProjectInfo(id="prj_other", root=Path("/feed-other"))
    reach = feeds.Reach(
        now=NOW,
        here=PROJECT.id,
        known={PROJECT.id: PROJECT, other.id: other},
    )
    states = {
        "acme/app": github_prs.read_pull_requests("acme/app", FakeCache([_pr(1)])).states,
        "acme/other": github_prs.read_pull_requests("acme/other", FakeCache([_pr(2)])).states,
    }
    repos = {str(PROJECT.root): "acme/app", str(other.root): "acme/other"}
    monkeypatch.setattr(github_prs, "repo_of", lambda root: repos[str(root)])
    answers = {
        "acme/app": github_prs.PrRead(states["acme/app"], complete=True),
        "acme/other": github_prs.PrRead(states["acme/other"], complete=True),
    }
    monkeypatch.setattr(github_prs, "read_pull_requests", lambda repo, cache: answers[repo])
    adapter = feed_adapters.GitHubReviews()
    feeds._KEPT.clear()

    _, before = feeds._read_one(adapter, reach)
    assert len(before) == 2

    def changed(repo: str, cache: github_prs.Cache) -> github_prs.PrRead:
        if repo == "acme/other":
            raise github_prs.GhError("unavailable")
        return github_prs.PrRead([], complete=True)

    monkeypatch.setattr(github_prs, "read_pull_requests", changed)
    failed_feed, after = feeds._read_one(adapter, reach)
    feeds._KEPT.clear()

    assert failed_feed.state == "error"
    assert [item.id for item in after] == [
        item.id for item in before if item.id.startswith("github-reviews:acme/other:")
    ]
