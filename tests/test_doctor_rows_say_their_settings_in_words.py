"""PL2 (#6481 N2, R13): the Doctor's ``fleet capacity`` and ``anthropic routing`` rows say
their settings in words.

Two ok rows the app's Doctor shows named a config key or a variable: "admission auto,
busy_burst 2 per 5 min: …" and "no ANTHROPIC_BASE_URL set anywhere an agent here reads". A
held burst said "above busy_floor = 3 … (busy_burst = 2)", and your own gateway was found
"in [team.profiles.coder].env" or "(tmux -L asq)". Each state of each row is read here as the
app's Doctor reads it (``doctor --json`` under :data:`~aisquare.core.program.IN_APP_ENV`). It
must name no setting, variable, config table or command, and still say what the check found.

Driven as ``tests/test_fleet_auto_admission.py`` and ``tests/test_explainability_routing.py``
drive those rows: the fleet with its in-memory tmux and faked probes, and the routing scan over
a scratch home, with a fake fleet server.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from aisquare.cli.ui.views.doctor import NO_MANAGER_WAY, ui_way
from aisquare.core import paths
from aisquare.core import program as prog
from aisquare.core.config import AppConfig, load_config, save_config
from aisquare.models import CheckStatus, ProjectInfo
from aisquare.services import diagnostics
from aisquare.services import explainability_ops as ops
from aisquare.services import project as project_service
from tests import test_fleet_auto_admission as admission
from tests import test_fleet_service as fleet_suite
from tests.test_explainability_routing import (
    FOREIGN,
    PROXY,
    FakeServer,
    _configure,
    _profile,
    _slot_settings,
)
from tests.test_fleet_auto_admission import Machine
from tests.test_fleet_service import FakeTmux, _coder, _settings

tmux = fleet_suite.tmux
clock = fleet_suite.clock
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project
machine = admission.machine
now = admission.now
nudges = admission.nudges

UNITS = {"CPU", "MB", "URL"}
"""The all-caps words a row may say: units, and a URL as a word ("not a usable URL"), never a
variable."""


def _says_no_setting(detail: str, *places: str) -> None:
    """``detail``, less ``places`` (paths and a URL, said as they are), names no setting or
    variable (each has a ``_``), no config table or dotted key, no command's flag, and no
    all-caps word but a unit."""
    words = detail
    for place in sorted(places, key=len, reverse=True):
        words = words.replace(place, "<place>")
    assert "_" not in words, words
    assert re.search(r"\[[^\]]*\]", words) is None, words
    assert re.search(r"[A-Za-z]\w*\.[A-Za-z]", words) is None, words
    assert re.search(r"(?:^|\s)--?[A-Za-z]", words) is None, words
    assert set(re.findall(r"\b[A-Z]{2,}\w*", words)) <= UNITS, words


@pytest.fixture
def in_the_app(monkeypatch: pytest.MonkeyPatch) -> None:
    """The row as the app's Doctor gets it: its ``doctor --json`` runs under ``IN_APP_ENV``."""
    monkeypatch.setenv(prog.IN_APP_ENV, "1")


# --- fleet capacity ---------------------------------------------------------------------------

CAPACITY = [
    "calm",
    "burst-off",
    "busy",
    "busy-held",
    "burst-held",
    "numeric",
    "memory-unread",
    "at-the-limit",
]


def _capacity(
    state: str, project: ProjectInfo, machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> tuple[CheckStatus, list[str]]:
    """Make ``state`` and say what its row must say: its status and phrases."""
    name = project_service.display_name(project)
    # the shipped busy_hold_minutes, 0.25: a window under a minute reads in seconds (RP3c)
    auto = "admission auto, at most 2 new agents per 15 s in a project running 3 or more: "
    busy = "the machine is busy (cpu load 3.86 per CPU (load5 54.0 / 14), busy at >= 1 per CPU)"
    if state == "calm":
        return CheckStatus.ok, ["0 agents live — a spawn would be admitted; ", auto]
    if state == "burst-off":
        _settings(monkeypatch, busy_burst=0)
        return CheckStatus.ok, [
            "admission auto, no limit on new agents in a project while the machine is calm: "
        ]
    if state == "busy":
        machine.busy()
        return CheckStatus.ok, [f"{busy} — a spawn would be admitted: no project runs 3 agents"]
    if state == "busy-held":
        for _ in range(3):
            _coder(project)
        machine.busy()
        return CheckStatus.ok, [
            f"{busy} — a spawn would be admitted into a project running fewer than 3 agents, "
            f"held in {name}; {auto}"
        ]
    if state == "burst-held":
        for _ in range(5):
            _coder(project)
        return CheckStatus.ok, [
            f"5 agents live — a spawn would be admitted, held in {name}: 2 agents started in the "
            "last 15 s with 3 or more running, the most a project may start in that time; "
            f"{auto}"
        ]
    if state == "numeric":
        _settings(monkeypatch, max_agents_per_project=6)
        return CheckStatus.ok, ["admission max 6 per project: "]
    if state == "memory-unread":
        machine.available_mb, machine.pressure = None, "unknown"  # type: ignore[assignment]
        return CheckStatus.ok, [
            "memory unread, pressure unknown",
            "a spawn would be admitted: this machine's memory cannot be read; ",
            auto,
        ]
    assert state == "at-the-limit"
    _coder(project)
    _settings(monkeypatch, max_agents_total=1)
    return CheckStatus.warn, ["1 of 1 agents live — the fleet is at its limit of 1 agent; "]


@pytest.mark.usefixtures("in_the_app", "now")
@pytest.mark.parametrize("state", CAPACITY)
def test_the_fleet_capacity_row_says_each_state_in_words(
    state: str,
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths.ensure_home()
    status, said = _capacity(state, project, machine, monkeypatch)

    row = diagnostics._check_fleet_capacity()

    assert row.status is status, row
    for phrase in said:
        assert phrase in row.detail, (phrase, row.detail)
    _says_no_setting(row.detail)


# --- anthropic routing ------------------------------------------------------------------------

ROUTING = ["nothing", "tracing", "process", "settings", "binding", "env-file", "tmux", "headers"]


@pytest.mark.usefixtures("in_the_app")
@pytest.mark.parametrize("state", ROUTING)
def test_the_anthropic_routing_row_says_each_state_in_words(
    state: str, fake_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every ok state: nothing set; the tracing proxy, while on; your own gateway (or headers
    alone) in each place the scan reads. A path and the gateway's URL are said as they are."""
    for variable in ops.ROUTING_VARS:
        monkeypatch.delenv(variable, raising=False)
    _configure(enabled=state == "tracing")
    server = FakeServer(running=False)
    config = load_config()
    places = [FOREIGN]
    if state == "tracing":
        _slot_settings({"ANTHROPIC_BASE_URL": PROXY})
        said = "the tracing proxy, set in 1 place(s) while on"
    elif state == "process":
        monkeypatch.setenv("ANTHROPIC_BASE_URL", FOREIGN)
        said = f"your own gateway, left as it is: {FOREIGN} in this process's environment"
    elif state == "settings":
        path = _slot_settings({"ANTHROPIC_BASE_URL": FOREIGN})
        places += [str(path), str(path.resolve())]
        said = f"your own gateway, left as it is: {FOREIGN} in {path.resolve()}"
    elif state in ("binding", "headers"):
        config.team.profiles["coder"] = _profile()
        if state == "binding":
            config.team.profiles["coder"].env["ANTHROPIC_BASE_URL"] = FOREIGN
            said = f"your own gateway, left as it is: {FOREIGN} in the coder role's environment"
        else:
            config.team.profiles["coder"].env["ANTHROPIC_CUSTOM_HEADERS"] = "X-Corp-Team: one"
            said = "your own gateway, left as it is: headers only in the coder role's environment"
    elif state == "env-file":
        holder = tmp_path / "gateway-url"
        holder.write_text(FOREIGN + "\n", encoding="utf-8")
        config.team.profiles["reviewer"] = _profile()
        config.team.profiles["reviewer"].env_files["ANTHROPIC_BASE_URL"] = str(holder)
        places += [str(holder)]
        said = (
            f"your own gateway, left as it is: {FOREIGN} in the reviewer role's environment "
            f"file {holder}"
        )
    elif state == "tmux":
        server = FakeServer({"ANTHROPIC_BASE_URL": FOREIGN})
        said = f"your own gateway, left as it is: {FOREIGN} in the fleet tmux server's environment"
    else:
        assert state == "nothing"
        said = (
            "no gateway address or extra headers for Anthropic set anywhere an agent here reads, "
            "so they reach Anthropic directly"
        )
    save_config(config)

    row = diagnostics._check_anthropic_routing(server=server)

    assert row.status is CheckStatus.ok, row
    assert row.detail == said, row.detail
    _says_no_setting(row.detail, *places)


ROUTING_WARN = ["process", "settings", "binding", "env-file", "tmux"]

UNPARSABLE = "stg-proxy.example:9443"
"""An address an agent cannot use: no scheme (``test_an_unparsable_url_warns``)."""

WHY = {PROXY: "a proxy of ours tracing is not using", UNPARSABLE: "not a usable URL"}


def _stale_in(
    state: str, url: str, config: AppConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, list[str], FakeServer | None]:
    """``url`` set as Anthropic's address in the place ``state`` names, for a warn row: that
    place in words, the paths it may say as they are, and the fleet server that holds it
    (tmux's), else ``None``."""
    if state == "process":
        monkeypatch.setenv("ANTHROPIC_BASE_URL", url)
        return "this process's environment", [], None
    if state == "settings":
        path = _slot_settings({"ANTHROPIC_BASE_URL": url})
        return str(path.resolve()), [str(path), str(path.resolve())], None
    if state == "binding":
        config.team.profiles["coder"] = _profile()
        config.team.profiles["coder"].env["ANTHROPIC_BASE_URL"] = url
        return "the coder role's environment", [], None
    if state == "env-file":
        holder = tmp_path / "proxy-url"
        holder.write_text(url + "\n", encoding="utf-8")
        config.team.profiles["reviewer"] = _profile()
        config.team.profiles["reviewer"].env_files["ANTHROPIC_BASE_URL"] = str(holder)
        return f"the reviewer role's environment file {holder}", [str(holder)], None
    assert state == "tmux"
    return "the fleet tmux server's environment", [], FakeServer({"ANTHROPIC_BASE_URL": url})


@pytest.mark.usefixtures("in_the_app")
@pytest.mark.parametrize("url", [PROXY, UNPARSABLE], ids=["ours-stale", "unparsable"])
@pytest.mark.parametrize("state", ROUTING_WARN)
def test_a_stale_anthropic_routing_row_says_each_place_in_words(
    state: str, url: str, fake_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every warn state (#7988 m1): a proxy of ours that tracing no longer uses, and an address
    that is no URL, in each place the scan reads. The row says each place as its ok row does,
    and so does the way the app's Doctor shows under it: the reset's button or a manager for a
    proxy of ours, and for an address that is no URL, which the reset leaves, the row's words
    (#8074 m1: a binding's and tmux's too, whose config table and socket the shell's fix
    names)."""
    for variable in ops.ROUTING_VARS:
        monkeypatch.delenv(variable, raising=False)
    _configure(enabled=False)
    config = load_config()
    place, paths_said, held = _stale_in(state, url, config, tmp_path, monkeypatch)
    save_config(config)
    places = [url, *paths_said]

    row = diagnostics._check_anthropic_routing(server=held or FakeServer(running=False))
    way = ui_way(row, {})

    assert row.status is CheckStatus.warn, row
    assert row.detail == (
        f"{place}: {url} ({WHY[url]}) — agents launched with it fail at their first model call "
        "once that proxy is gone"
    ), row.detail
    _says_no_setting(row.detail, *places)
    if url == UNPARSABLE:
        assert way == f"correct or remove the gateway address in {place}", way
    else:
        assert way == NO_MANAGER_WAY, way
    assert way is not None
    _says_no_setting(way, *places)


@pytest.mark.usefixtures("in_the_app")
def test_an_address_that_is_no_url_in_two_places_names_both(
    fake_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#8074 n1: the app's way for addresses that are no URL names every place that holds one,
    each in words and once, in the order the row says them."""
    for variable in ops.ROUTING_VARS:
        monkeypatch.delenv(variable, raising=False)
    _configure(enabled=False)
    config = load_config()
    binding, _, _ = _stale_in("binding", UNPARSABLE, config, tmp_path, monkeypatch)
    tmux, _, held = _stale_in("tmux", UNPARSABLE, config, tmp_path, monkeypatch)
    save_config(config)

    row = diagnostics._check_anthropic_routing(server=held)
    way = ui_way(row, {})

    assert row.status is CheckStatus.warn, row
    assert row.detail.startswith(
        f"{binding}: {UNPARSABLE} (not a usable URL); {tmux}: {UNPARSABLE} (not a usable URL) — "
    ), row.detail
    assert way == f"correct or remove the gateway address in {binding}; {tmux}", way
    _says_no_setting(way, UNPARSABLE)
