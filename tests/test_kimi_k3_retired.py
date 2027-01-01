"""Kimi retired K3 and K3 256K on 2026-12-18; whatever still names one runs K3.1 Pro (KM2).

Kimi's notice (https://www.kimi.com/code/docs/en/kimi-code/models.html, read 2026-12-17): "K3 and
K3 256K (``k3``, ``k3-256k``) will be retired from the Kimi Code Plan on 2026-12-18 at 20:00
(UTC+8). Please switch your sessions or configuration to K3.1 Pro (``k3.1-pro``) or another
available model before then." rlx 0.10.5 still offered both ids: every launch on a Kimi
account sent them to Kimi as asked, and every refusal listed them as ids to use. So:

- no picker, refusal or help lists them, and the add refuses one saying why;
- a launch, a slot's record, its settings.json, the last Spawn pick and config.toml that name
  one run ``k3.1-pro`` (read so), and each one's next save writes it;
- the launch says so, and the Doctor names every setting that still holds one until then;
- a turn Kimi ends by refusing one names the fix on the board, read in what Claude Code
  shows ("There's an issue with the selected model (k3). It may not exist…"), and in the
  API's own words ("does not exist", "not found").

Each test failed on rc/0.10.5 (16b8a481e). Every key is a fake, and no request leaves the
machine.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.cli.ui import kimi_dialog
from aisquare.core import claude_accounts as core
from aisquare.core import claude_sharing, paths
from aisquare.core import config as config_core
from aisquare.core.agent_adapters import claude_kimi, claude_provider
from aisquare.core.orchestrator import team_project
from aisquare.core.store import store_session
from aisquare.models import ProjectInfo
from aisquare.services import account_provider, diagnostics, kimi_slots, model_memory
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from tests.test_kimi_accounts_usage import _kimi_slot, _provider
from tests.test_usage_aware_accounts import _events, _session

RETIRED_NOTE = "k3 was retired by Kimi on 2026-12-18: k3.1-pro runs in its place"


def claude_code_says(model: str) -> str:
    """What Claude Code itself shows, and hands ``StopFailure`` as ``last_assistant_message``,
    when Kimi answers ``model`` with its 404: never Kimi's words. Measured with Claude Code
    2.1.352 against a loopback stand-in answering Kimi's documented 404 (tester-k3, board seq
    12896); the same template is in 2.1.347's and 2.1.352's binaries."""
    return (
        f"There's an issue with the selected model ({model}). It may not exist or you may not "
        "have access to it. Run /model to pick a different model."
    )


CLAUDE_CODE_K3 = claude_code_says("k3")
CLAUDE_CODE_K3_256K = claude_code_says("k3-256k")

# The API's own words, which Claude Code relays for a 400 (``API Error: <status> <text>``):
# Kimi's error reference (https://www.kimi.com/code/docs/en/kimi-code/error-reference.html,
# read 2026-12-18), its 404 and 400 for a model id it does not serve. The 400 ends "Please set
# model id as `k3`" whatever was asked: that k3 is Kimi's suggestion, not the turn's model.
RAW_404_K3 = (
    'API Error: 404 {"error":{"message":"Not found the model k3 or Permission denied",'
    '"type":"resource_not_found_error"}}'
)


def kimi_400(model: str) -> str:
    return (
        f"API Error: 400 Your model id does not exist, recognized as {model}. Please set model "
        "id as `k3`."
    )


RAW_400_K3_256K = kimi_400("k3-256k")

FIX_K3 = (
    "k3 was retired by Kimi on 2026-12-18: pick k3.1-pro (/model k3.1-pro in the session); a "
    "restart runs k3.1-pro already"
)
FIX_K3_256K = FIX_K3.replace("k3 was", "k3-256k was", 1)


# --------------------------------------------------------------------------- the notice


def test_every_provider_row_loads_on_python_3_11() -> None:
    """Python 3.11, pyproject's minimum, refuses a dataclass default whose class it cannot
    hash: ``MappingProxyType({})`` as ``Provider.retired``'s stopped rlx from importing there
    (tester-k3, board seq 13012; CI's 3.11 leg died in setup). 3.12 and later take it, so this
    asks what 3.11 asks, on every Python: each default hashes."""
    from dataclasses import MISSING, fields, is_dataclass

    for module in (claude_provider, claude_kimi):
        for value in vars(module).values():
            if not (isinstance(value, type) and is_dataclass(value)):
                continue
            for item in fields(value):
                if item.default is not MISSING:
                    hash(item.default)  # TypeError where 3.11 refuses the class
    assert claude_provider.ERGO_ROW.retired == {}  # the default, made per row
    assert claude_provider.Provider.__dataclass_fields__["retired"].default is MISSING


def test_kimi_retired_k3_and_k3_256k_on_2026_12_18_for_k3_1_pro() -> None:
    assert dict(claude_kimi.RETIRED) == {"k3": "k3.1-pro", "k3-256k": "k3.1-pro"}
    assert claude_kimi.RETIRED_ON == "2026-12-18"
    assert claude_kimi.RETIRED_SOURCE == "https://www.kimi.com/code/docs/en/kimi-code/models.html"
    assert claude_provider.KIMI_ROW.retired is claude_provider.RETIRED_MODELS
    assert not claude_provider.ERGO_ROW.retired  # the control: no other provider retired any


# --------------------------------------------------------------------------- never offered


def test_no_picker_refusal_or_help_offers_a_retired_id() -> None:
    offered = [
        *claude_kimi.KIMI_IDS,
        *claude_provider.KIMI_MODELS,
        *(value for _label, value in kimi_dialog.MODEL_CHOICES),
    ]
    assert offered  # the control: the pickers offer ids
    for retired in ("k3", "k3-256k"):
        assert retired not in offered, retired
    with pytest.raises(claude_kimi.ModelRefused) as refused:
        claude_kimi.model_for("claude-opus-5-5", _provider(), slot=8)
    said = str(refused.value)
    assert "k3.1-pro" in said
    assert "k3," not in said and "k3-256k" not in said


@pytest.mark.parametrize("model", ["k3", "k3-256k"])
def test_the_add_refuses_a_retired_id_saying_why_before_asking_kimi(model: str) -> None:
    asked: list[str] = []

    def fetch(url: str, headers: Any, timeout: float) -> tuple[int, bytes, dict[str, str]]:
        asked.append(url)
        return 200, b"{}", {}

    with pytest.raises(kimi_slots.KimiError) as refused:
        kimi_slots.add("sk-kimi-test-km2-fake-key-0000", model=model, fetch=fetch)
    assert str(refused.value) == (
        f"{model} was retired by Kimi on 2026-12-18: use k3.1-pro or k3.1-pro[1m]"
    )
    assert asked == []  # refused before the key went anywhere


def test_the_command_refuses_a_retired_id_before_it_says_it_checks_the_key(
    tmp_path: Path,
) -> None:
    key = tmp_path / "key"
    key.write_text("sk-kimi-test-km2-fake-key-0000\n", encoding="utf-8")
    key.chmod(0o600)
    refused = CliRunner().invoke(
        app, ["accounts", "add", "--kimi", "--slot", "3", "--model", "k3", "--key-file", str(key)]
    )
    said = " ".join(refused.output.split())
    assert refused.exit_code != 0
    assert "k3 was retired by Kimi on 2026-12-18: use k3.1-pro or k3.1-pro[1m]" in said, said
    assert "Checking the key" not in said  # it was not: nothing was sent


# --------------------------------------------------------------------------- a launch


@pytest.mark.parametrize(
    ("named", "on_256k", "on_1m"),
    [
        ("k3", "k3.1-pro", "k3.1-pro"),
        ("K3", "k3.1-pro", "k3.1-pro"),
        ("k3-256k", "k3.1-pro", "k3.1-pro"),
        ("kimi-code/k3", "k3.1-pro", "k3.1-pro"),
        # Claude Code's 1M spelling of K3 is K3.1 Pro's at 1M: the slot's, as that maps.
        ("k3[1m]", "k3.1-pro", "k3.1-pro[1m]"),
    ],
)
def test_each_retired_id_runs_its_replacement_however_it_is_spelled(
    named: str, on_256k: str, on_1m: str
) -> None:
    assert claude_kimi.model_for(named, _provider()) == on_256k
    assert claude_kimi.model_for(named, _provider("k3.1-pro[1m]")) == on_1m
    assert claude_kimi.is_kimi_model(named)  # a session that ran on one still prices as Kimi's


def test_a_launch_naming_a_retired_id_runs_the_replacement_and_says_so_once() -> None:
    args = ["--model", "k3", "--fallback-model", "k3-256k,kimi-for-coding", "-p", "hi"]
    out, notes = claude_kimi.launch_argv(_provider(), args, {}, slot=8)
    assert out == [
        "--model",
        "k3.1-pro",
        "--fallback-model",
        "k3.1-pro,kimi-for-coding",
        "-p",
        "hi",
    ]
    assert notes == (
        RETIRED_NOTE,
        "k3-256k was retired by Kimi on 2026-12-18: k3.1-pro runs in its place",
    )
    # The pre-spawn check lets it through: it maps, it is not refused.
    assert claude_kimi.refusal(_kimi_slot("km2-launch"), ["k3", "k3-256k"]) is None
    # The control: a current id runs as itself, and says nothing.
    same, quiet = claude_kimi.launch_argv(_provider(), ["--model", "kimi-for-coding"], {}, slot=8)
    assert same == ["--model", "kimi-for-coding"] and quiet == ()


# --------------------------------------------------------------------------- a slot


def _settings_of(account: Any) -> Path:
    return claude_sharing.settings_path(account)


def _marker_model(account: Any) -> str:
    data = json.loads((account.config_dir / core.MARKER).read_text(encoding="utf-8"))
    return str(data[claude_provider.MARKER_FIELD]["model"])


def test_a_slot_recorded_on_a_retired_id_keeps_working_and_its_next_write_records_it() -> None:
    account = _kimi_slot("km2-slot", model="k3")
    found = claude_provider.provider_of(account)
    # Before: a marker naming no model of the table was no Kimi slot at all, read as Anthropic's.
    assert found is not None and found.model == "k3.1-pro"
    assert claude_provider.retired_pin(account) == "k3"
    row = claude_kimi.doctor_row(account, fetch=None)
    assert row is not None and RETIRED_NOTE in row.detail
    assert claude_kimi.set_auto(account, True)  # any write of the marker
    assert _marker_model(account) == "k3.1-pro"
    assert claude_provider.retired_pin(account) is None
    row = claude_kimi.doctor_row(account, fetch=None)
    assert row is not None and "retired" not in row.detail


def test_a_launch_on_such_a_slot_records_the_replacement_and_says_so_once() -> None:
    account = _kimi_slot("km2-pins", model="k3-256k")
    model_vars = dict.fromkeys(claude_provider.MODEL_VARS, "k3-256k")
    _settings_of(account).write_text(
        json.dumps({"env": {**model_vars, "OTHER": "kept"}, "theme": "dark"}), encoding="utf-8"
    )
    found = claude_provider.provider_of(account)
    assert found is not None
    routed = account_provider.Routed(account=account, provider=found)

    said = account_provider.keep_current_model(routed)

    assert said == [
        f"{routed.name}: k3-256k was retired by Kimi on 2026-12-18: k3.1-pro runs in its "
        "place; the slot records it now"
    ]
    settings = json.loads(_settings_of(account).read_text(encoding="utf-8"))
    assert {name: settings["env"][name] for name in claude_provider.MODEL_VARS} == dict.fromkeys(
        claude_provider.MODEL_VARS, "k3.1-pro"
    )
    assert settings["env"]["OTHER"] == "kept" and settings["theme"] == "dark"
    assert _marker_model(account) == "k3.1-pro"
    assert account_provider.keep_current_model(routed) == []  # said once


@pytest.mark.parametrize(
    ("text", "why"),
    [('{"env": {"ANTHROPIC_MODEL": "k3",}', "is not valid JSON"), ("[]", "is not a JSON object")],
)
def test_a_slot_whose_settings_json_does_not_read_says_it_was_not_rewritten(
    text: str, why: str
) -> None:
    """KM2's NIT: the marker named a retired id and the slot's settings.json is no JSON
    object, which rlx neither reads nor rewrites; the launch says so, never that the slot
    records the replacement."""
    account = _kimi_slot("km2-bad-json", model="k3")
    settings = _settings_of(account)
    settings.write_text(text, encoding="utf-8")
    found = claude_provider.provider_of(account)
    assert found is not None
    routed = account_provider.Routed(account=account, provider=found)

    said = account_provider.keep_current_model(routed)

    assert said == [
        f"{routed.name}: {RETIRED_NOTE}; the slot's marker records it now, but its "
        f"settings.json ({settings}) {why}, so it was not rewritten"
    ]
    assert settings.read_text(encoding="utf-8") == text
    assert _marker_model(account) == "k3.1-pro"
    assert account_provider.keep_current_model(routed) == []  # said once


def test_every_launch_seam_records_the_replacement_on_such_a_slot() -> None:
    """Through ``on_provider``, which ``rlx launch``, ``accounts run`` and a spawn all call,
    to ``allow_board`` and ``keep_current_model``: no ``--model`` asked, the slot's own pins."""
    account = _kimi_slot("km2-seam", model="k3-256k")
    _settings_of(account).write_text(
        json.dumps({"env": dict.fromkeys(claude_provider.MODEL_VARS, "k3-256k")}), encoding="utf-8"
    )
    env = {"CLAUDE_CONFIG_DIR": str(account.config_dir)}
    routed = account_provider.in_env(env, "claude-code")
    assert routed is not None

    done = account_provider.on_provider(["claude"], env, routed, agent="claude-code")

    assert [note for note in done.notes if "was retired" in note] == [
        f"{routed.name}: k3-256k was retired by Kimi on 2026-12-18: k3.1-pro runs in its place; "
        "the slot records it now"
    ]
    assert _marker_model(account) == "k3.1-pro"
    env_pins = json.loads(_settings_of(account).read_text(encoding="utf-8"))["env"]
    assert {env_pins[name] for name in claude_provider.MODEL_VARS} == {"k3.1-pro"}
    again = account_provider.on_provider(["claude"], env, routed, agent="claude-code")
    assert not any("retired" in note for note in again.notes)  # once


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="a folder's mode does not stop its owner writing on Windows, nor root anywhere",
)
def test_a_slot_that_cannot_be_written_says_so_and_still_runs_the_replacement() -> None:
    """The reviewer's probe on 997 (board seq 13028): the slot's folder read-only."""
    account = _kimi_slot("km2-ro", model="k3")
    env = {"CLAUDE_CONFIG_DIR": str(account.config_dir)}
    routed = account_provider.in_env(env, "claude-code")
    assert routed is not None and routed.provider.model == "k3.1-pro"
    account.config_dir.chmod(0o500)
    try:
        done = account_provider.on_provider(
            ["claude", "--model", "opus"], env, routed, agent="claude-code"
        )
    finally:
        account.config_dir.chmod(0o700)
    said = [note for note in done.notes if "retired" in note]
    assert len(said) == 1, done.notes
    assert said[0].startswith(f"{routed.name} still names a model Kimi retired, not rewritten (")
    assert said[0].endswith(
        "): the session runs k3.1-pro, and a subagent pinned to the old id may fail"
    )
    assert done.argv[-2:] == ["--model", "k3.1-pro"]  # the launch goes on, on the replacement
    assert claude_provider.retired_pin(account) == "k3"  # nothing was written
    again = claude_provider.provider_of(account)
    assert again is not None and again.model == "k3.1-pro"
    row = claude_kimi.doctor_row(account, fetch=None)
    assert row is not None and RETIRED_NOTE in row.detail  # the Doctor still names it


def test_a_launch_on_such_a_slot_with_model_k3_says_it_once() -> None:
    account = _kimi_slot("km2-twice", model="k3")
    env = {"CLAUDE_CONFIG_DIR": str(account.config_dir)}
    routed = account_provider.in_env(env, "claude-code")
    assert routed is not None
    done = account_provider.on_provider(
        ["claude", "--model", "k3"], env, routed, agent="claude-code"
    )
    assert done.argv[-2:] == ["--model", "k3.1-pro"] and "k3" not in done.argv
    assert [note for note in done.notes if "was retired" in note] == [
        f"{routed.name}: {RETIRED_NOTE}; the slot records it now"
    ]
    # The slot records it now: the next launch with --model k3 says the launch's line alone.
    again = account_provider.on_provider(
        ["claude", "--model", "k3"], env, routed, agent="claude-code"
    )
    assert [note for note in again.notes if "was retired" in note] == [RETIRED_NOTE]


def _linked_settings(account: Any, tmp_path: Path, model: str) -> Path:
    """The slot's settings.json made a link to a file elsewhere, which pins ``model``."""
    held = tmp_path / "elsewhere" / "settings.json"
    held.parent.mkdir()
    held.write_text(
        json.dumps({"env": dict.fromkeys(claude_provider.MODEL_VARS, model)}), encoding="utf-8"
    )
    own = _settings_of(account)
    own.unlink(missing_ok=True)
    try:
        own.symlink_to(held)
    except OSError as exc:  # Windows without the privilege to make one
        pytest.skip(f"no symlink here: {exc}")
    return held


def test_a_slot_whose_settings_json_is_a_link_is_told_where_to_change_it(tmp_path: Path) -> None:
    account = _kimi_slot("km2-link", model="k3-256k")
    held = _linked_settings(account, tmp_path, "k3-256k")
    before = held.read_bytes()
    found = claude_provider.provider_of(account)
    assert found is not None
    routed = account_provider.Routed(account=account, provider=found)
    where = Path(os.path.realpath(held))
    told = (
        f"{routed.name}'s settings.json is a link to {where}, which still names k3-256k "
        f"({', '.join(claude_provider.MODEL_VARS)}), and rlx does not write what a link points "
        "to: its sessions can still ask Kimi for k3-256k. Change each to k3.1-pro in that file"
    )

    said = account_provider.keep_current_model(routed)

    assert said == [
        f"{routed.name}: k3-256k was retired by Kimi on 2026-12-18: k3.1-pro runs in its place; "
        "the slot's own record says so now",
        told,
    ]
    assert not any("the slot records it now" in line for line in said)
    assert held.read_bytes() == before and _settings_of(account).is_symlink()
    assert _marker_model(account) == "k3.1-pro"
    # Every launch says it until it is changed, and the Doctor's row fails naming the file.
    assert account_provider.keep_current_model(routed) == [told]
    row = claude_kimi.doctor_row(account, fetch=None)
    assert row is not None and not row.ok
    assert f"its settings.json is a link to {where}, which still names k3-256k" in row.detail
    assert row.fix == f"change {', '.join(claude_provider.MODEL_VARS)} to k3.1-pro in {where}"
    # Changed there, nothing is said, and the row passes.
    held.write_text(
        json.dumps({"env": dict.fromkeys(claude_provider.MODEL_VARS, "k3.1-pro")}),
        encoding="utf-8",
    )
    assert account_provider.keep_current_model(routed) == []
    row = claude_kimi.doctor_row(account, fetch=None)
    assert row is not None and row.ok and "retired" not in row.detail


# --------------------------------------------------------------------------- the Spawn pick


def test_the_spawn_pick_reads_a_retired_id_as_its_replacement_until_its_next_save() -> None:
    with store_session() as store:
        store.set_ui_state("fleet-model", "k3")
    assert model_memory.remembered().model == "k3.1-pro"  # what Spawn shows and a spawn runs
    assert model_memory.retired_picks() == [("k3", "k3.1-pro")]
    model_memory.remember(effort="high")  # a save that keeps the model
    with store_session() as store:
        assert store.ui_state("fleet-model") == "k3.1-pro"
    assert model_memory.retired_picks() == []
    model_memory.remember(model="k3-256k")  # a retired id chosen is kept as the one that runs
    with store_session() as store:
        assert store.ui_state("fleet-model") == "k3.1-pro"


# --------------------------------------------------------------------------- config.toml

CONFIG = """\
[fleet.roles.coder]
extra_args = ["--model", "k3", "--verbose"]

[team.profiles.reviewer]
args = ["--model=k3-256k"]

[agents.models.claude-code]
model = "k3"

[agents.models.claude-code.roles.tester]
model = "kimi-code/k3"
"""


def test_a_config_naming_a_retired_id_reads_the_replacement_and_its_next_save_writes_it() -> None:
    target = paths.config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(CONFIG, encoding="utf-8")

    config = config_core.load_config()
    assert config.fleet.roles["coder"].extra_args == ["--model", "k3.1-pro", "--verbose"]
    assert config.team.profiles["reviewer"].args == ["--model=k3.1-pro"]
    assert config.agents.models["claude-code"].model == "k3.1-pro"
    assert config.agents.models["claude-code"].roles["tester"].model == "kimi-code/k3.1-pro"
    assert fleet_service.role_pin("coder").model == "k3.1-pro"  # what Spawn shows for it
    assert config_core.retired_models() == [
        ("fleet.roles.coder.extra_args", "k3"),
        ("team.profiles.reviewer.args", "k3-256k"),
        ("agents.models.claude-code.model", "k3"),
        ("agents.models.claude-code.roles.tester.model", "kimi-code/k3"),
    ]

    config_core.save_config(config)

    written = target.read_text(encoding="utf-8")
    assert "k3.1-pro" in written
    assert config_core.retired_models() == []
    assert config_core.load_config().fleet.roles["coder"].extra_args == [
        "--model",
        "k3.1-pro",
        "--verbose",
    ]


# --------------------------------------------------------------------------- the Doctor


def _retired_row() -> Any:
    """The Doctor's "retired models" row, as ``rlx doctor`` and asq's Doctor ask for every row
    (``diagnostics.doctor``), or ``None``."""
    return next((row for row in diagnostics.doctor() if row.name == "retired models"), None)


def test_the_doctor_says_where_a_retired_id_is_still_named_until_each_is_written() -> None:
    assert _retired_row() is None  # the control: nothing names one
    target = paths.config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text('[fleet.roles.coder]\nextra_args = ["--model", "k3"]\n', encoding="utf-8")
    with store_session() as store:
        store.set_ui_state("fleet-model", "k3")

    row = _retired_row()

    assert row is not None and row.notice and row.status.value == "ok"
    assert row.detail == (
        f"{RETIRED_NOTE}. Still named by config.toml's fleet.roles.coder.extra_args (k3), "
        "the last Spawn pick (k3)"
    )
    config_core.save_config(config_core.load_config())
    model_memory.remember(effort="high")
    assert _retired_row() is None


# --------------------------------------------------------------------------- Kimi's refusal


@pytest.mark.parametrize(
    ("text", "fix"),
    [
        # What a session actually shows: Claude Code's own words for Kimi's 404.
        (CLAUDE_CODE_K3, FIX_K3),
        (CLAUDE_CODE_K3_256K, FIX_K3_256K),
        (claude_code_says("kimi-code/k3"), FIX_K3),
        # The API's own words, kept: a 400 Claude Code relays, the raw 404, a retirement's.
        # The 400's own "set model id as `k3`" is Kimi's suggestion: only the id asked is named.
        (RAW_400_K3_256K, FIX_K3_256K),
        (kimi_400("k3"), FIX_K3),
        (RAW_404_K3, FIX_K3),
        ("Model kimi-code/k3 has been retired", FIX_K3),
        # The controls: Claude Code's words for a current id and for an Anthropic one, the
        # Open Platform's id, another error naming k3, a quota.
        (claude_code_says("k3.1-pro"), None),
        (claude_code_says("claude-opus-5-5"), None),
        (kimi_400("k3.1-pro"), None),
        # A typo is no retired id, however Kimi's hint after it is worded (reviewer, 13028).
        (kimi_400("k3.1-prro"), None),
        (
            "API Error: 400 Your model id does not exist, recognized as k3.1-prro. Please use "
            "`k3`.",
            None,
        ),
        ("API Error: 400 Your model id does not exist, recognized as `k3-256k`.", FIX_K3_256K),
        ("Not found the model k3.1-pro or Permission denied", None),
        ("Not found the model kimi-k3 or Permission denied", None),
        ("Your current subscription does not have access to k3", None),
        ("You've reached your 5-hour usage limit.", None),
    ],
)
def test_kimis_refusal_of_a_retired_id_names_the_fix(text: str, fix: str | None) -> None:
    assert claude_kimi.retired_fix(text) == fix


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProjectInfo:
    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.chdir(root)
    project = team_project(root)
    with store_session() as store:
        store.onboard_project(project)
    return project


@pytest.mark.parametrize(
    ("said", "fix"),
    [(CLAUDE_CODE_K3, FIX_K3), (CLAUDE_CODE_K3_256K, FIX_K3_256K), (RAW_400_K3_256K, FIX_K3_256K)],
)
def test_the_board_line_of_a_turn_kimi_ended_on_a_retired_id_names_the_fix(
    work: ProjectInfo, said: str, fix: str
) -> None:
    """Through ``rlx hook stop-failure``, as Claude Code calls it, with what it shows."""
    _session(work, "sess-k3")
    payload = json.dumps(
        {
            "hook_event_name": "StopFailure",
            "session_id": "sess-k3",
            "cwd": str(work.root),
            "error": "invalid_request",
            "last_assistant_message": said,
        }
    )
    assert CliRunner().invoke(app, ["hook", "stop-failure"], input=payload).exit_code == 0
    lines = [text for kind, text in _events(work) if kind == "turn_failed"]
    assert lines == [f"invalid_request: {said} — {fix}"]
    # The control: any other error's line is as it was.
    _session(work, "sess-other")
    team_service.hook_stop_failure(
        "sess-other", error="overloaded", message="API Error: 529 Overloaded", details=None
    )
    assert ("turn_failed", "overloaded: API Error: 529 Overloaded") in _events(work)
