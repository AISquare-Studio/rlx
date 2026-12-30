"""Each agent's own list for the one model for every agent (UM1, ``AgentAdapter.model_list``):
what it offers, what a launch is given for a name, and how a session's reading is told to be on
it. The recorded shapes are Codex 0.180.0's own list and Kimi Code 2.9.0's settings file."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.agent_adapters import adapters, get_adapter
from aisquare.core.agent_adapters.types import AgentModelList


def _of(agent: str) -> AgentModelList:
    models = get_adapter(agent).model_list
    assert models is not None
    return models


CLAUDE, CODEX, KIMI = _of("claude-code"), _of("codex"), _of("kimi")


@pytest.mark.parametrize("agent", [each.id for each in adapters()])
def test_every_agent_rlx_runs_offers_a_list_and_a_start(agent: str, tmp_path: Path) -> None:
    models = _of(agent)
    assert models.start.model and models.offers([tmp_path]) is not None
    levels = models.efforts(models.start.model, [tmp_path])
    assert models.start.effort is None or models.start.effort in levels
    assert models.shown(models.start.model, [tmp_path])


# --- Claude Code -------------------------------------------------------------------------------


def test_claude_offers_the_latest_of_each_family_then_the_exact_versions() -> None:
    labels = [offer.label for offer in CLAUDE.offers(())]
    assert labels == [
        "Opus (latest)",
        "Sonnet (latest)",
        "Fable (latest)",
        "Haiku (latest)",
        "Opus 5.6",
        "Opus 5.5",
        "Sonnet 5.6",
        "Fable 5.2",
        "Haiku 5.5",
    ]
    assert CLAUDE.start.model == "opus" and CLAUDE.start.effort == "high"
    assert CLAUDE.asked("opus", None) == "opus", "Claude Code itself knows which is the latest"
    assert CLAUDE.can_ask("opus", Path("nowhere"))


@pytest.mark.parametrize(
    ("name", "runs", "met"),
    [
        ("opus", "claude-opus-5-6", True),
        ("opus", "claude-opus-5-5", True),
        ("opus", "claude-opus-5-6[1m]", True),
        ("fable", "claude-sonnet-5-6", False),
        ("claude-opus-5-6", "claude-opus-5-6", True),
        ("claude-opus-5-6", "claude-opus-5-5", False),
        ("claude-haiku-5-5", "claude-haiku-5-5-20260901", True),
        ("claude-opus-5-6", "opus", False),
        ("opusplan", "claude-sonnet-5-6", True),
        ("opusplan", "claude-haiku-5-5", False),
    ],
)
def test_a_session_is_on_a_claude_choice_by_family_or_by_version(
    name: str, runs: str, met: bool
) -> None:
    assert CLAUDE.meets(name, runs, None) is met


@pytest.mark.parametrize(
    ("name", "given", "whole"),
    [
        ("opus[1m]", "opus[1m]", True),
        ("opus[1m]", "claude-opus-5-6[1M]", True),
        ("opus[1m]", "opus", False),
        ("opus[1m]", None, False),
        ("opus", "opus[1m]", True),
        ("opus", None, True),
    ],
)
def test_a_larger_window_is_told_by_what_was_asked_for(
    name: str, given: str | None, whole: bool
) -> None:
    """No reply names it (``claude-opus-5-6`` with the window or without)."""
    assert CLAUDE.whole(name, given) is whole
    assert CODEX.whole(name, given) and KIMI.whole(name, given), "no other has such a name"


def test_a_claude_model_of_no_known_family_is_named_as_it_is() -> None:
    """A gateway's own name, typed under *Another model…*: met by itself, newer than none."""
    assert CLAUDE.shown("my-gateway-model") == "my-gateway-model"
    assert CLAUDE.shown("opus-latest") == "opus-latest", "of a family, and no version"
    assert CLAUDE.meets("my-gateway-model", "my-gateway-model", None)
    assert not CLAUDE.meets("my-gateway-model", "claude-opus-5-6", None)
    assert not CLAUDE.later("my-gateway-model", "my-gateway-model")


def test_only_a_newer_one_of_the_same_claude_family_is_later() -> None:
    assert CLAUDE.later("claude-opus-5-6", "claude-opus-5-5")
    assert not CLAUDE.later("claude-opus-5-5", "claude-opus-5-6")
    assert not CLAUDE.later("claude-opus-5-6", "claude-sonnet-5-5")
    assert not CLAUDE.later("claude-opus-5-6", "opus")
    assert CLAUDE.later("claude-opus-5-10", "claude-opus-5-9")


@pytest.mark.parametrize(
    ("model", "than", "later"),
    [
        ("gpt-6.3-astra", "gpt-6.2-sol", True),
        ("gpt-7", "gpt-6.3-astra", True),
        ("gpt-6.10", "gpt-6.9-sol", True),
        ("openai/gpt-6.3-astra-2026-12-01", "gpt-6.2-sol", True),
        ("gpt-6.2-sol", "gpt-6.3-astra", False),
        ("gpt-6.3-sol", "gpt-6.3-astra", False),
        ("o4-mini", "o3", True),
        ("o4-mini", "gpt-5.2", False),
        ("my-own-model", "gpt-6.2-sol", False),
        ("gpt-6.3-astra", "my-own-model", False),
    ],
)
def test_a_codex_model_is_later_by_the_version_in_its_name(
    model: str, than: str, later: bool
) -> None:
    """What *Recommended by Codex* has come to mean: never one of the same version, nor an older
    one that the list went back to."""
    assert CODEX.later(model, than) is later


def test_no_kimi_model_is_later_than_another() -> None:
    """Each is chosen by its name: none of them is "the latest"."""
    assert not KIMI.later("kimi-code/k3.2-flash", "kimi-code/k3.1-pro")


@pytest.mark.parametrize(
    ("models", "error", "message", "refused"),
    [
        (CLAUDE, "model_not_found", None, True),
        (CLAUDE, "unknown", "There's an issue with the selected model (x). It may not", True),
        (CLAUDE, "rate_limit", "You've hit your usage limit", False),
        (CLAUDE, None, None, False),
        (CODEX, None, "The 'gpt-9' model is not supported when using Codex with a", True),
        (CODEX, None, "The model `gpt-9` does not exist or you do not have access to it.", True),
        (CODEX, None, "stream disconnected before completion", False),
        (KIMI, None, 'Model "kimi-code/x" is not configured in config.toml', True),
        (KIMI, "rate_limit", "quota exceeded", False),
    ],
)
def test_a_turn_that_failed_for_its_model_is_told_from_any_other(
    models: AgentModelList, error: str | None, message: str | None, refused: bool
) -> None:
    assert models.refused(error, message) is refused


# --- Codex -------------------------------------------------------------------------------------


def _codex_home(root: Path, *listed: dict[str, Any]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "models_cache.json").write_text(
        json.dumps({"fetched_at": "2026-12-29T00:00:00Z", "models": list(listed)})
    )
    return root


def _slug(name: str, place: int, label: str, *efforts: str, shown: bool = True) -> dict[str, Any]:
    return {
        "slug": name,
        "display_name": label,
        "priority": place,
        "visibility": "list" if shown else "hide",
        "supported_reasoning_levels": [{"effort": e, "description": e} for e in efforts],
    }


def test_codex_offers_its_accounts_own_list_in_its_own_order(tmp_path: Path) -> None:
    home = _codex_home(
        tmp_path / "one",
        _slug("gpt-6.2-sol", 2, "GPT-6.2-Sol", "low", "medium"),
        _slug("gpt-6.3-astra", 1, "GPT-6.3-Astra", "low", "medium", "high", "ultra", "novel"),
        _slug("gpt-6.1-hidden", 0, "Hidden", "low", shown=False),
    )
    offers = CODEX.offers([home])
    assert [offer.label for offer in offers] == [
        "Recommended by Codex",
        "GPT-6.3-Astra",
        "GPT-6.2-Sol",
    ]
    assert offers[1].efforts == ("low", "medium", "high", "ultra"), "none rlx cannot pass"
    assert CODEX.asked("recommended", home) == "gpt-6.3-astra"
    assert CODEX.can_ask("gpt-6.2-sol", home) and not CODEX.can_ask("gpt-7", home)
    assert CODEX.meets("recommended", "gpt-6.3-astra", home)
    assert CODEX.shown("gpt-6.2-sol", [home]) == "GPT-6.2-Sol"


@pytest.mark.parametrize("text", [None, "", "{", "[]", '{"models": 3}', '{"models": [3, {}]}'])
def test_a_codex_home_with_no_list_to_read_is_asked_for_nothing_it_lacks(
    tmp_path: Path, text: str | None
) -> None:
    if text is not None:
        (tmp_path / "models_cache.json").write_text(text)
    assert [offer.label for offer in CODEX.offers([tmp_path])] == ["Recommended by Codex"]
    assert CODEX.asked("recommended", tmp_path) is None, "Codex then starts on it by itself"
    assert CODEX.can_ask("gpt-6.3-astra", tmp_path)


# --- Kimi Code ---------------------------------------------------------------------------------


def test_kimi_code_offers_the_models_its_sign_in_wrote_and_no_effort(tmp_path: Path) -> None:
    (tmp_path / "config.toml").write_text(
        '[models."kimi-code/k3.1-pro"]\nmodel = "k3.1-pro"\ndisplay_name = "K3.1 Pro"\n'
        '[models."kimi-code/k3.2-flash"]\nmodel = "k3.2-flash"\n'
        '[models."kimi-code/k3.2-flash".overrides]\ndisplay_name = "My Flash"\n'
    )
    offers = KIMI.offers([tmp_path])
    assert [(offer.name, offer.label) for offer in offers] == [
        ("kimi-code/k3.1-pro", "K3.1 Pro"),
        ("kimi-code/k3.2-flash", "My Flash"),
    ]
    assert KIMI.efforts("kimi-code/k3.1-pro", [tmp_path]) == ()
    assert KIMI.can_ask("kimi-code/k3.1-pro", tmp_path)
    assert not KIMI.can_ask("kimi-code/k9", tmp_path)
    assert KIMI.meets("kimi-code/k3.1-pro", "k3.1-pro", tmp_path)
    assert KIMI.shown("k3.1-pro", [tmp_path]) == "K3.1 Pro"
