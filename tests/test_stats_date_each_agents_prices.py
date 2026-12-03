"""PL1 (#6481 N1): ``metrics stats`` dates each agent's cost by the price list that priced it.

``metrics stats`` ended "cost at list prices as of 2026-10-06", the date of Anthropic's table,
and its ``--json`` ``prices_as_of`` said the same, even when every dollar was Codex's, priced off
Codex's table of 2026-12-01. ``metrics tokens`` already named each agent's list. Now the stats
say one date when one agent's list priced it all, and each agent's own date when both did, in
the text and in ``--json``'s ``price_lists``. ``prices_as_of`` stays, a date as before: the date
of the list that priced the most dollars, or Anthropic's when nothing was priced.

Driven as ``tests/test_codex_usage_sweep.py`` drives the stats: Claude Code transcripts built by
``tests/usage_stats_support.py`` and Codex 0.164.0's own recorded rollout, swept by
``metrics stats`` itself.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import pricing
from aisquare.core.agent_adapters import get_adapter
from aisquare.services import metrics as metrics_service
from tests import test_codex_usage_sweep as sweep_suite
from tests.test_codex_usage_sweep import THREAD, _rollout
from tests.usage_stats_support import MODEL, NOW, Machine, prompt, request

codex_home = sweep_suite.codex_home

CLAUDE = get_adapter("claude-code")
CODEX = get_adapter("codex")
ANTHROPICS = pricing.PRICES_AS_OF
"""The date of Claude Code's list: Anthropic's table."""

UNPRICED = "model-no-list-prices"
"""A model no agent's price table has."""


def _codexs() -> str:
    assert CODEX.price_table is not None
    return CODEX.price_table.as_of


def _listed(adapter: Any) -> dict[str, str]:
    """``adapter``'s list as ``price_lists`` names it (``metrics tokens``' shape)."""
    table = adapter.price_table
    assert table is not None
    return {"agent": adapter.label, "as_of": table.as_of, "source": table.source}


def _claude_session(machine: Machine, repo: Path, *, output: int = 20) -> None:
    """One Claude Code turn in ``repo`` on the plain ``claude``: one request of ``MODEL``."""
    machine.account(1, "max")
    machine.session(
        1,
        repo,
        "claude-one",
        prompt(NOW - timedelta(minutes=5), cwd=repo),
        request(NOW - timedelta(minutes=4), "msg_claude_one", cwd=repo, output=output),
    )


def _stats() -> tuple[dict[str, Any], str]:
    """``metrics stats --range lifetime`` as ``--json`` (it sweeps) and as text: the payload as
    a reader of the JSON gets it, and the text's last line."""
    runner = CliRunner()
    as_json = runner.invoke(app, ["--json", "metrics", "stats", "--range", "lifetime"])
    assert as_json.exit_code == 0, as_json.output
    as_text = runner.invoke(app, ["metrics", "stats", "--range", "lifetime", "--no-sweep"])
    assert as_text.exit_code == 0, as_text.output
    return json.loads(as_json.output), as_text.output.rstrip().splitlines()[-1]


def _dollars(payload: dict[str, Any], adapter: Any) -> float:
    """What ``adapter``'s list priced of the stats' cost, from its model rows."""
    table = adapter.price_table
    return sum(
        float(row["cost_usd"])
        for row in payload["models"]
        if row["priced"] and table.price_for(row["model"]) is not None
    )


def test_claude_code_alone_is_dated_by_anthropics_list(machine: Machine) -> None:
    """The pin: what rc said, and still says, when Claude Code's list priced everything."""
    _claude_session(machine, machine.repo("alpha"))

    payload, last = _stats()

    assert payload["turns"] == 1 and payload["cost_usd"] > 0, payload
    assert payload["prices_as_of"] == ANTHROPICS
    assert last == f"cost at list prices as of {ANTHROPICS}"


def test_claude_code_alone_names_its_list_beside_the_date(machine: Machine) -> None:
    _claude_session(machine, machine.repo("alpha"))

    payload, _ = _stats()

    assert payload["price_lists"] == [_listed(CLAUDE)], payload["price_lists"]


def test_codex_alone_is_dated_by_codexs_list(machine: Machine, codex_home: Path) -> None:
    """The finding: every dollar Codex's, and the stats said Anthropic's date."""
    _rollout(codex_home, machine.repo("alpha"), THREAD)

    payload, last = _stats()

    assert payload["cost_usd"] > 0 and not payload["unpriced_models"], payload
    assert {row["model"] for row in payload["models"]} == {"gpt-6.1-sol"}, "the fixture"
    assert _codexs() != ANTHROPICS, "the two lists' dates, which this test tells apart"
    assert payload["prices_as_of"] == _codexs()
    assert payload["price_lists"] == [_listed(CODEX)], payload["price_lists"]
    assert last == f"cost at list prices as of {_codexs()}"


@pytest.mark.parametrize("most", ["codex", "claude-code"])
def test_a_mixed_team_shows_each_agents_date(most: str, machine: Machine, codex_home: Path) -> None:
    """Both lists priced a share: each agent's date, in adapter order, as ``metrics tokens``
    names them. ``prices_as_of`` keeps one date, the date of the list that priced the most
    dollars: a reader of the old key gets the date most of the cost is at."""
    alpha = machine.repo("alpha")
    _rollout(codex_home, alpha, THREAD)
    _claude_session(machine, alpha, output=20_000_000 if most == "claude-code" else 20)

    payload, last = _stats()

    claude, codex = _dollars(payload, CLAUDE), _dollars(payload, CODEX)
    assert claude > 0 and codex > 0, payload["models"]
    assert (claude > codex) is (most == "claude-code"), ("the fixture", claude, codex)
    assert payload["price_lists"] == [_listed(CLAUDE), _listed(CODEX)], payload["price_lists"]
    assert payload["prices_as_of"] == (ANTHROPICS if most == "claude-code" else _codexs())
    assert last == (
        f"cost at list prices: Claude Code's as of {ANTHROPICS}, {CODEX.label}'s as of {_codexs()}"
    )
    assert {row["model"] for row in payload["models"]} == {MODEL, "gpt-6.1-sol"}


def test_a_tie_is_dated_by_the_first_list_claude_codes(
    machine: Machine, codex_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rule's tie part (#7988 m2): both lists priced the same dollars, and ``prices_as_of``
    is the first list's in adapter order, Claude Code's. The lists are the ones the stats found,
    in their order; only their dollars are made equal."""
    alpha = machine.repo("alpha")
    _rollout(codex_home, alpha, THREAD)
    _claude_session(machine, alpha)
    found = metrics_service.price_lists_with_cost

    def tied(costs: Mapping[str, float]) -> list[tuple[dict[str, str], float]]:
        return [(listed, 1.0) for listed, _ in found(costs)]

    monkeypatch.setattr(metrics_service, "price_lists_with_cost", tied)

    payload, _ = _stats()

    assert payload["price_lists"] == [_listed(CLAUDE), _listed(CODEX)], payload["price_lists"]
    assert payload["prices_as_of"] == ANTHROPICS != _codexs()


def test_nothing_priced_is_dated_by_anthropics_list(machine: Machine) -> None:
    """The rule's last part (#7988 m2): no list priced a dollar (a model no agent's table has),
    and ``prices_as_of`` is Anthropic's date, as rc gave it, never blank; no list is named."""
    repo = machine.repo("alpha")
    machine.account(1, "max")
    machine.session(
        1,
        repo,
        "claude-unpriced",
        prompt(NOW - timedelta(minutes=5), cwd=repo),
        request(NOW - timedelta(minutes=4), "msg_unpriced", cwd=repo, model=UNPRICED),
    )

    payload, _ = _stats()

    assert payload["turns"] == 1 and payload["unpriced_models"] == [UNPRICED], payload
    assert payload["price_lists"] == [], payload["price_lists"]
    assert payload["prices_as_of"] == ANTHROPICS
