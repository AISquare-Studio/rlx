"""R1's B4: one provider rewrite of a launch's argv and env, on every launching path.

An Anthropic model id and thinking-off reached Kimi on two paths: ``rlx accounts run <kimi>``
applied the permission stand-in and the scrub but never the model mapping, and ``rlx launch``
in a Kimi pane with no managed account chosen was routed by its environment for the scrub but
mapped models only for an account it chose. Kimi silently falls back to another model without
thinking on an id it does not know. Each path now goes through
``account_provider.on_provider``, keyed on the slot the environment runs on; one test a path.

Keys are fake (``sk-kimi-test-…``); nothing here reaches Kimi.
"""

from __future__ import annotations

import json
import subprocess
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import claude_accounts as core
from aisquare.core.agent_adapters import claude_provider
from aisquare.core.agent_adapters.types import option_values
from aisquare.services import claude_accounts as service
from tests.test_kimi_fleet import _REAL_MANAGER, _kimi, _said, launched  # noqa: F401
from tests.test_one_priority_order_across_agents import (  # noqa: F401 - fixture, by name
    _claude,
    _usage,
    machine,
)


def test_a_launch_in_a_kimi_pane_that_chooses_no_account_asks_only_kimi_ids(
    launched: Mock,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reviewer's ``test_r9``: no managed account chosen, so the launch runs on the slot
    the pane's ``CLAUDE_CONFIG_DIR`` names. It is rewritten for that slot all the same."""
    kimi = _kimi(_claude("kimi@example.com"))
    monkeypatch.setattr(
        service, "choose", lambda *a, **k: service.AccountChoice(account=None, source=None)
    )
    monkeypatch.setenv(core.CONFIG_DIR_VAR, str(kimi.config_dir))
    monkeypatch.setenv("MAX_THINKING_TOKENS", "0")

    mapped = CliRunner().invoke(app, ["launch", "coder", "--model", "opus", "--effort", "xhigh"])

    assert mapped.exit_code == 0, _said(mapped)
    _binary, argv, env = launched.call_args.args
    assert env[core.CONFIG_DIR_VAR] == str(kimi.config_dir)  # the premise: it runs on Kimi
    assert option_values(argv[1:], "--model") == ["k3.1-pro"]
    assert option_values(argv[1:], "--effort") == ["max"]
    assert "MAX_THINKING_TOKENS" not in env
    assert "model 'opus' → 'k3.1-pro'" in _said(mapped)

    refused = CliRunner().invoke(app, ["launch", "coder", "--model", "claude-opus-5-5"])
    assert refused.exit_code != 0
    assert "'claude-opus-5-5' is not a Kimi model" in _said(refused)
    assert launched.call_count == 1  # nothing started for the refused one


def test_accounts_run_on_a_kimi_slot_asks_only_kimi_ids_with_thinking_on(
    machine: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reviewer's ``test_r7``: ``rlx accounts run <kimi> --model claude-opus-5-5`` passed
    the Anthropic id and kept ``MAX_THINKING_TOKENS=0``."""
    kimi = _kimi(_claude("kimi@example.com"))
    anthropic = _claude("anthropic@example.com")
    monkeypatch.setattr(
        service,
        "install",
        lambda agent: SimpleNamespace(installed=True, binary="/opt/bin/claude", too_old=None),
    )
    runs: list[tuple[list[str], dict[str, str]]] = []
    monkeypatch.setattr(
        import_module("aisquare.cli.accounts"),
        "_exec",
        lambda b, argv, env: runs.append((argv, env)),
    )
    monkeypatch.setenv("MAX_THINKING_TOKENS", "0")
    runner = CliRunner()

    refused = runner.invoke(app, ["accounts", "run", str(kimi.slot), "--model", "claude-opus-5-5"])
    mapped = runner.invoke(app, ["accounts", "run", str(kimi.slot), "--model", "sonnet"])
    control = runner.invoke(
        app, ["accounts", "run", str(anthropic.slot), "--model", "claude-opus-5-5"]
    )

    assert refused.exit_code != 0 and "'claude-opus-5-5' is not a Kimi model" in _said(refused)
    assert mapped.exit_code == 0 and control.exit_code == 0, _said(mapped)
    assert len(runs) == 2  # nothing started for the refused one
    (kimi_argv, kimi_env), (plain_argv, plain_env) = runs
    assert option_values(kimi_argv[1:], "--model") == ["k3.1-pro"]
    assert "MAX_THINKING_TOKENS" not in kimi_env
    # The control: an Anthropic slot's line and environment are its own.
    assert option_values(plain_argv[1:], "--model") == ["claude-opus-5-5"]
    assert plain_env.get("MAX_THINKING_TOKENS") == "0"


def test_a_fallback_model_on_a_kimi_slot_is_mapped_or_refused_as_the_model_is(
    machine: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The hard reviewer's N1 on #744: ``accounts run <kimi> --model opus --fallback-model
    claude-sonnet-5-5`` exec'd with the Anthropic fallback, which Claude Code takes in any
    session and would ask of Kimi when the first model is overloaded. Each comma-separated
    fallback goes through the slot's model mapping: tiers and Kimi ids are the slot's model,
    anything else refuses the run before it starts. An Anthropic slot's fallback is its own."""
    kimi = _kimi(_claude("kimi@example.com"))
    anthropic = _claude("anthropic@example.com")
    monkeypatch.setattr(
        service,
        "install",
        lambda agent: SimpleNamespace(installed=True, binary="/opt/bin/claude", too_old=None),
    )
    runs: list[list[str]] = []
    monkeypatch.setattr(
        import_module("aisquare.cli.accounts"), "_exec", lambda b, argv, env: runs.append(argv)
    )
    runner = CliRunner()
    run = ["accounts", "run"]

    refused = runner.invoke(
        app, [*run, str(kimi.slot), "--model", "opus", "--fallback-model", "claude-sonnet-5-5"]
    )
    mapped = runner.invoke(
        app, [*run, str(kimi.slot), "--fallback-model=sonnet,k3.1-pro", "-p", "hi"]
    )
    control = runner.invoke(
        app, [*run, str(anthropic.slot), "--fallback-model", "claude-sonnet-5-5"]
    )

    assert refused.exit_code != 0 and "'claude-sonnet-5-5' is not a Kimi model" in _said(refused)
    assert mapped.exit_code == 0 and control.exit_code == 0, _said(mapped)
    assert len(runs) == 2  # nothing started for the refused one
    kimi_argv, plain_argv = runs
    assert option_values(kimi_argv[1:], "--fallback-model") == ["k3.1-pro"]
    assert option_values(plain_argv[1:], "--fallback-model") == ["claude-sonnet-5-5"]


def test_persona_imports_manager_engine_on_a_kimi_slot_runs_through_the_one_rewrite(
    machine: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Persona import's manager engine is the third launching seam: its headless call names the
    slot's Kimi id and keeps thinking on, as a launch's does."""
    kimi = _kimi(_claude("kimi@example.com"))
    service.reorder([str(kimi.slot)])
    service.set_disabled(str(kimi.slot), False)  # opted in: the import takes no --account
    _usage(monkeypatch, {kimi.slot: 10.0})
    monkeypatch.setenv("MAX_THINKING_TOKENS", "0")
    from aisquare.core import harness

    real_probe_env = harness._probe_env
    monkeypatch.setattr(
        harness, "_probe_env", lambda: {**real_probe_env(), "MAX_THINKING_TOKENS": "0"}
    )
    started: dict[str, Any] = {}
    draft = {"name": "skeptic", "description": "Doubts.", "body": "Ask why."}

    class Done:
        returncode = 0

        def __init__(self, argv: list[str], **kwargs: Any) -> None:
            started.update(argv=argv, env=kwargs["env"])

        def communicate(self, input: str | None = None, timeout: float | None = None) -> Any:
            return json.dumps({"structured_output": draft}), ""

    monkeypatch.setattr(subprocess, "Popen", Done)

    assert _REAL_MANAGER("a persona", condense=False).name == "skeptic"

    argv, env = started["argv"], started["env"]
    assert option_values(argv[1:], "--model") == [claude_provider.DEFAULT_MODEL]
    assert env["CLAUDE_CONFIG_DIR"] == str(kimi.config_dir)
    assert "MAX_THINKING_TOKENS" not in env
