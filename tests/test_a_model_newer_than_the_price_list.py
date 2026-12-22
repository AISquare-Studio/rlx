"""A Claude Code released after rlx's price list asks for a model the list lacks (CP1: 2.1.354
asked for ``claude-opus-5-6`` before rlx listed it). Its tokens are counted and its cost left
out, and every view that sums usage says so by name: that the model is newer than rlx's price
list, of its date. A week on it never reads as a cost of $0. An older model the list lacks is
named bare, as before."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aisquare.cli import outcomes as outcomes_cli
from aisquare.cli import usage_format as fmt
from aisquare.cli.app import app
from aisquare.core import pricing
from aisquare.services import outcomes, usage_stats
from tests.usage_stats_support import IST, Machine, prompt, request, tokens

NEWER = "claude-opus-5-7"
OLDER = "claude-opus-4-5"
SAID = f"{NEWER} (newer than rlx's price list of {pricing.PRICES_AS_OF})"
NOW = datetime(2026, 10, 29, 15, 0, tzinfo=IST)


def _at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 10, day, hour, minute, tzinfo=IST)


def _sessions(machine: Machine, *models: str) -> Path:
    """One Claude Code session in ``alpha`` with a request on each of ``models``."""
    repo = machine.repo("alpha")
    entries = [prompt(_at(27, 10), cwd=repo, text="go")]
    for n, model in enumerate(models):
        entries.append(request(_at(27, 10, n + 1), f"m{n}", cwd=repo, model=model))
    return machine.session(1, repo, "s-newer", *entries)


def test_the_models_are_what_this_file_says() -> None:
    assert pricing.newer_than_list(NEWER) and pricing.price_for(NEWER) is None
    assert not pricing.newer_than_list(OLDER) and pricing.price_for(OLDER) is None


def test_metrics_stats_names_a_newer_model_as_newer_than_the_list(machine: Machine) -> None:
    _sessions(machine, NEWER, OLDER)
    runner = CliRunner()
    as_json = runner.invoke(app, ["--json", "metrics", "stats", "--range", "lifetime"])
    assert as_json.exit_code == 0, as_json.output
    payload = json.loads(as_json.output)
    assert sorted(payload["unpriced_models"]) == [OLDER, NEWER]
    assert payload["cost_usd"] == 0
    as_text = runner.invoke(app, ["metrics", "stats", "--range", "lifetime", "--no-sweep"])
    assert as_text.exit_code == 0, as_text.output
    [warning] = [line for line in as_text.output.splitlines() if "no list price for" in line]
    names = ", ".join(SAID if name == NEWER else name for name in payload["unpriced_models"])
    assert warning == f"⚠ no list price for {names}: in the token totals, not in the cost", warning


@pytest.mark.usefixtures("project_capture")
def test_metrics_tokens_names_a_newer_model_as_newer_than_the_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_metrics_usage import SESSION, _assistant, _turn

    monkeypatch.chdir(tmp_path)
    newer = _assistant("m1")
    newer["message"]["model"] = NEWER
    _turn(tmp_path, tmp_path / f"{SESSION}.jsonl", newer)
    printed = CliRunner().invoke(app, ["metrics", "tokens"])
    assert printed.exit_code == 0, printed.output
    assert f"⚠ 1,155 tokens on unpriced models are in the raw totals only: {SAID}" in (
        printed.output
    ), printed.output
    summed = json.loads(CliRunner().invoke(app, ["--json", "metrics", "tokens"]).stdout)
    assert summed["unpriced_models"] == [NEWER] and summed["cost_usd"] == 0


def test_outcomes_says_which_tokens_it_could_not_price_and_why(machine: Machine) -> None:
    """Before CP1 a week on a model the list lacks read ``list-price cost $0.00`` and nothing
    more: its tokens in the total, their cost nowhere, and no word of it."""
    _sessions(machine, NEWER, OLDER)
    usage_stats.sweep(now=NOW, tz=IST)
    result = outcomes.week_report(None, now=NOW, tz=IST, use_gh=False)
    assert result.effort.unpriced == {NEWER: tokens(), OLDER: tokens()}
    assert result.effort.cost_usd == 0 and result.effort.tokens.total == 2 * tokens()
    lines = outcomes_cli.render_outcomes(result)
    said = fmt.tokens(tokens())
    assert [line for line in lines if line.startswith("  not priced ")] == [
        f"  not priced           {said} tokens on {OLDER}",
        f"  not priced           {said} tokens on {SAID}",
    ], lines
    assert outcomes.outcomes_json(result)["effort"]["unpriced"] == {
        NEWER: tokens(),
        OLDER: tokens(),
    }


def test_outcomes_json_has_no_unpriced_key_when_every_model_is_priced(machine: Machine) -> None:
    """A week priced throughout prints the ``effort`` it printed before CP1."""
    _sessions(machine, "claude-opus-5-6")
    usage_stats.sweep(now=NOW, tz=IST)
    result = outcomes.week_report(None, now=NOW, tz=IST, use_gh=False)
    assert result.effort.cost_usd > 0
    assert "unpriced" not in outcomes.outcomes_json(result)["effort"]
    assert not [line for line in outcomes_cli.render_outcomes(result) if "not priced" in line]
