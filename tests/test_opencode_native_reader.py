"""Opt-in, as ``tests/test_opencode_native.py`` and on its kit: what rlx reads of an opencode
agent while one runs. Its conversation, its cost and its screen, and the card a question makes,
whose keys do what they say."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.agent_adapters import get_adapter, opencode_screen
from aisquare.core.agent_adapters.types import AgentScreen
from aisquare.core.store import store_session
from aisquare.core.usage import Usage
from aisquare.models import FleetAgent
from aisquare.services import fleet, remote_needs, transcript
from tests.opencode_model import Model
from tests.test_opencode_native import AGENT, Kit, opencode_kit

pytestmark = pytest.mark.skipif(
    os.environ.get("AISQUARE_TEST_OPENCODE") != "1", reason="opt-in native opencode test"
)

NAME = "stand/m1"
A_CALL = (1200 * 1 + 34 * 10) / 1_000_000
"""What opencode makes of the stand-in's 1200 tokens in and 34 out at :class:`Priced`'s prices."""


class Priced(Model):
    @property
    def settings(self) -> dict[str, Any]:
        settings = super().settings
        cost = {"input": 1, "output": 10, "cache": {"read": 0.1, "write": 1.25}}
        settings["providers"]["stand"]["models"]["m1"]["cost"] = cost
        return settings


@pytest.fixture
def model() -> Iterator[Model]:
    with Priced() as running:
        yield running


def _screen() -> AgentScreen:
    screen = get_adapter(AGENT).screen
    assert screen is not None
    return screen


def _rows(kit: Kit, row: FleetAgent) -> list[str]:
    return kit.screen(row).splitlines()


def _transcript(row: FleetAgent) -> Path:
    with store_session() as store:
        on = store.get_fleet_agent(row.id)
        session = store.get_session(on.session_id) if on and on.session_id else None
    assert session and session.transcript_path
    return Path(session.transcript_path)


def _page(row: FleetAgent) -> str:
    return "\n".join(transcript.read_page(_transcript(row), agent=AGENT, width=100).lines)


def _spent(row: FleetAgent) -> tuple[int, float] | None:
    """The requests and dollars the hooks have recorded of the agent's session."""
    with store_session() as store:
        on = store.get_fleet_agent(row.id)
        kept = store.session_usage(on.session_id) if on and on.session_id else None
    if kept is None:
        return None
    found = Usage.from_dict(kept.usage).models.get(NAME)
    return (found.requests, found.cost_usd) if found else None


def test_what_an_agent_says_and_costs_is_read_as_it_goes(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with opencode_kit(model, monkeypatch) as kit:
        row = kit.spawn("the first message")
        kit.answered("the first message", row)
        kit.until(lambda: _screen().ready(_rows(kit, row)) or None, "its empty prompt", row)
        journal = _transcript(row)
        page = _page(row)
        assert "the first message" in page and "Answer to:" in page
        assert "aisquare-team" not in page, "the start pack is no part of the conversation"

        kit.srv.run("send-keys", "-t", row.pane_id, "-l", "half a line")
        kit.until(
            lambda: opencode_screen.composer_on_screen(_rows(kit, row)) == "half a line" or None,
            "the draft",
            row,
        )
        assert not _screen().ready(_rows(kit, row))
        fleet.tell(kit.project, row.label, "SLOW 8 told at rest")
        kit.until(
            lambda: opencode_screen.working_on_screen(_rows(kit, row)) or None,
            "a turn running",
            row,
        )
        kit.answered("told at rest", row)

        # Every call of the model's, and the one that named the session.
        def all_of_it() -> tuple[int, float] | None:
            spent = _spent(row)
            return spent if spent and spent[0] == len(model.calls) + 1 else None

        requests, cost = kit.until(all_of_it, "its cost", row)
        assert cost == pytest.approx(requests * A_CALL)

        kit.srv.run("send-keys", "-t", row.pane_id, "C-u")  # no restart over a half-typed line
        kit.until(lambda: _screen().ready(_rows(kit, row)) or None, "its empty prompt", row)
        again = fleet.restart(kit.project, row.label)
        assert again.resumed, again.notes
        row = again.started
        kit.answered("restarted and resumed", row)
        assert _transcript(row) == journal, "one journal a session, whoever runs it"
        assert "the first message" in _page(row) and "restarted and resumed" in _page(row)
        requests, cost = kit.until(all_of_it, "its cost after it came back", row)
        assert cost == pytest.approx(requests * A_CALL), "nothing twice"
        fleet.stop(kit.project, row.label)


def test_a_question_is_a_card_whose_keys_do_what_they_say(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with opencode_kit(model, monkeypatch) as kit:

        def card(command: str) -> remote_needs.NeedsItem | None:
            items = remote_needs.needs_agent_now(kit.project, row.label).items
            return next((item for item in items if command in str(item.needs_item_json())), None)

        row = kit.spawn("RUN echo let-it", permission_mode="workspace:ask")
        kit.reaches("attention", row)
        asked = kit.until(lambda: card("echo let-it"), "its card", row)
        assert asked.kind == "permission"
        assert _screen().modal(_rows(kit, row)) == "Permission required $ echo let-it"
        keys = {answer.label: answer.keys for answer in asked.answers}
        assert list(keys) == ["Allow once", "No"]
        kit.srv.run("send-keys", "-t", row.pane_id, *keys["Allow once"])
        kit.reaches("waiting", row)
        assert any("let-it" in result for call in model.calls for result in call.results)
        assert card("echo let-it") is None

        fleet.tell(kit.project, row.label, "RUN echo keep-it")
        kit.reaches("attention", row)
        kit.until(lambda: card("echo keep-it"), "its second card", row)
        kit.srv.run("send-keys", "-t", row.pane_id, *keys["No"])
        kit.until(lambda: "declined" in _page(row) or None, "the refusal on its page", row)
        assert card("echo keep-it") is None
        kit.until(lambda: _screen().ready(_rows(kit, row)) or None, "its empty prompt", row)
        fleet.stop(kit.project, row.label)
