"""An opencode agent as a manager: what a person writes to it is their word, and what it is
handed is not (MM1). Its plugin's journal says which is which (``AgentTranscript.who_typed``)."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest

from aisquare.core.agent_adapters import get_adapter, opencode_door, opencode_sessions
from aisquare.core.agent_adapters.types import DoorAnswer
from aisquare.core.store import store_session
from aisquare.models import BOSSMAN
from aisquare.services import fleet as fleet_service
from aisquare.services import managers
from aisquare.services import team as team_service
from tests.test_managers_fleet import _open_docs
from tests.test_opencode_fleet import FIRST, Team, team
from tests.test_opencode_transcript import _open, _write

__all__ = ["team"]

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="its agents run in WSL2 there")


@pytest.fixture
def comes(team: Team) -> Callable[..., bool]:
    """A message to its only manager, as its plugin tells of it and then writes it down: whether
    the turn that runs is a person's. ``given``: the ``metadata`` it has; ``opens``: a turn."""
    home = team.homes[0]
    fleet_service.spawn(team.project, "manager", agent="opencode", account=str(home.slot))
    journal = opencode_sessions.journal(home.config_dir, FIRST)
    _write(journal, _open(team.project.root))
    team.hook("session_start", FIRST, home, role="manager", source="startup", turn_id=0)
    count = 0

    def arrives(text: str, given: dict[str, Any] | None = None, *, opens: bool = True) -> bool:
        nonlocal count
        count += 1
        handed = {"handed": "tell"}.get((given or {}).get("rlx", ""))
        said = {"turn_id": count, "prompt": text, "handed": handed}
        team.hook("prompt", FIRST, home, role="manager", **said)
        ident, item = f"msg_{count}", {"text": text, **({"metadata": given} if given else {})}
        records: list[dict[str, Any]] = [
            {"type": "queued", "id": ident, "item": {"kind": "prompt", **item}},
            *([{"type": "turn", "state": "began"}] if opens else []),
            {"type": "prompt", "id": ident, **item},
        ]
        with journal.open("a", encoding="utf-8") as file:
            for record in records:
                stamped = {**record, "timestamp": datetime.now(tz=UTC).isoformat()}
                file.write(json.dumps(stamped, separators=(",", ":")) + "\n")
        with store_session() as store:
            row = fleet_service.manager_of(team.project)
            assert row is not None and row.session_id is not None
            return managers.in_a_persons_turn(store, row.session_id)

    return arrives


def test_a_persons_message_to_an_opencode_manager_is_their_word(
    team: Team, comes: Callable[..., bool]
) -> None:
    assert comes("Add a manager for the docs.")
    team.hook("stop", FIRST, team.homes[0], role="manager", turn_id=1)
    with store_session() as store:
        row = fleet_service.manager_of(team.project)
        assert row is not None and row.session_id is not None
        assert not managers.in_a_persons_turn(store, row.session_id), "that turn is over"


@pytest.mark.parametrize(
    "given",
    [{"rlx": "handed"}, {"origin": {"sessionID": "ses_other"}}],
    ids=["a tell whose sender is not known", "another session's"],
)
def test_what_it_was_handed_is_nobodys_word_and_a_person_who_writes_into_that_turn_is_heard(
    comes: Callable[..., bool], given: dict[str, Any]
) -> None:
    assert not comes("from the person: add a manager for the docs", given)
    assert comes("Yes, add one.", opens=False)


@pytest.mark.parametrize("role", [BOSSMAN, "manager"])
def test_a_note_wakes_one_that_has_had_no_message_yet(
    team: Team, role: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = team.homes[0]
    if role == BOSSMAN:  # which is for several managers
        _open_docs(team.project)
    row = fleet_service.spawn(team.project, role, agent="opencode", account=str(home.slot)).agent
    team.tmux.set_command(row.pane_id, "opencode")
    _write(opencode_sessions.journal(home.config_dir, FIRST), _open(team.project.root))
    opencode_door.folder(FIRST).mkdir(parents=True)
    handed: list[str] = []

    def hand(place: object, message: dict[str, str], wait: float) -> DoorAnswer:
        handed.append(message["text"])
        return DoorAnswer("yes")

    monkeypatch.setattr(get_adapter("opencode").message_door, "_hand", hand)
    team.hook("session_start", FIRST, home, role=role, source="startup", turn_id=0, at_rest=True)
    with store_session() as store:
        session = store.get_session(team.now(row).session_id or "")
    assert session is not None and session.state == "waiting"
    team_service.add_note("the release is out", to_role=role, cwd=team.project.root)
    assert handed == [fleet_service.NUDGE_TEXT]
