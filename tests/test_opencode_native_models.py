"""Opt-in, as ``tests/test_opencode_native.py`` and on its kit: the list of models a running
opencode leaves in its account's folder, which rlx reads once it is gone."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from typing import Any

import pytest

from aisquare.core.agent_adapters import opencode_models
from aisquare.core.agent_adapters.opencode_models import Listed
from aisquare.services import fleet
from tests.opencode_model import Model
from tests.test_opencode_native import opencode_kit

pytestmark = pytest.mark.skipif(
    os.environ.get("AISQUARE_TEST_OPENCODE") != "1", reason="opt-in native opencode test"
)


@pytest.fixture
def model() -> Iterator[Model]:
    with Model() as running:
        yield running


def test_an_account_says_which_models_it_has_once_an_agent_ran_on_it(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The account's own, with the efforts each takes. A trusted project's settings may add one:
    a list made there says nothing of what the account lacks."""
    with opencode_kit(model, monkeypatch) as kit:
        home = kit.account.config_dir
        assert opencode_models.listed(home) == ()
        row = kit.spawn("the first message")
        kit.answered("the first message", row)
        kit.until(lambda: opencode_models.listed(home) or None, "the list of its models", row)
        stand = {each.id: each for each in opencode_models.listed(home)}["stand/m1"]
        assert isinstance(stand, Listed) and "high" in stand.efforts, stand
        assert not opencode_models.lacks(home, "stand/m1#high")
        assert opencode_models.lacks(home, "stand/other")
        fleet.stop(kit.project, row.label)
        (home / opencode_models.FILE).unlink()

        added = {"providers": {"stand": {"models": {"theirs": {"name": "Theirs"}}}}}
        (kit.project.root / "opencode.json").write_text(json.dumps(added), encoding="utf-8")
        kit.trust()
        second = kit.spawn("the second message")
        kit.answered("the second message", second)
        kit.until(lambda: opencode_models.listed(home) or None, "the list with the project", second)
        assert "stand/theirs" in {each.id for each in opencode_models.listed(home)}
        assert not opencode_models.lacks(home, "stand/other")
