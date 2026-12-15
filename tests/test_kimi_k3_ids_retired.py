"""K3 retires on 2026-12-18 at 20:00 UTC+8 (Kimi Code 2.10's banner): its ids are no longer
offered, are refused by name, and still read as Kimi's."""

from __future__ import annotations

from pathlib import Path

import pytest

from aisquare.core.agent_adapters import claude_kimi, claude_provider


def _provider(model: str = "k3.1-pro") -> claude_provider.SlotProvider:
    return claude_provider.SlotProvider(
        name="kimi",
        region="global",
        base_url="https://api.kimi.ai/coding/",
        model=model,
        key_path=Path("/nonexistent/kimi-code.key"),
    )


def test_k3s_ids_are_not_offered_and_the_default_is() -> None:
    assert claude_kimi.RETIRED_IDS == ("k3", "k3-256k")
    assert not set(claude_kimi.RETIRED_IDS) & set(claude_kimi.KIMI_IDS)
    assert "k3.1-pro" in claude_kimi.KIMI_IDS
    assert not set(claude_kimi.RETIRED_IDS) & set(claude_provider.KIMI_MODELS)


@pytest.mark.parametrize("asked", ["k3", "k3-256k", "K3", "kimi-code/k3-256k"])
def test_a_launch_asking_for_k3_is_refused_with_the_date_and_what_to_use(asked: str) -> None:
    with pytest.raises(claude_kimi.ModelRefused) as refused:
        claude_kimi.model_for(asked, _provider(), slot=3)
    said = str(refused.value)
    assert asked in said and "retires on 2026-12-18 at 20:00 UTC+8" in said
    assert "k3.1-pro" in said and "not a Kimi model" not in said
    offered = said.split("Use one of ", 1)[1]
    assert "k3," not in offered and "k3-256k" not in offered


def test_a_session_that_ran_on_k3_still_reads_as_kimis() -> None:
    for model in (*claude_kimi.RETIRED_IDS, "kimi-code/k3"):
        assert claude_kimi.is_kimi_model(model)


def test_the_default_is_untouched() -> None:
    assert claude_kimi.model_for(None, _provider()) == "k3.1-pro"
    assert claude_kimi.model_for("k3.1-pro", _provider()) == "k3.1-pro"
