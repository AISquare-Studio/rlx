"""SF1: App settings' number fields are read only inside their settings' ranges.

*max agents per project* and *wait if reset within (min)* took a 400-digit paste and wrote it
to ``config.toml``, whose integers are 64-bit (TOML's own rule; Python's reader alone took it).
Each number field now reads a whole number only from its range (``settings_kit.whole_number``),
refuses anything else in calm words in the line under it, never echoing what was pasted, and
writes nothing. The sweep: every number field of the page, the duration and the size included,
is given the same pastes, and the file reads after each, every integer 64-bit.
"""

from __future__ import annotations

import tomllib
from typing import Any

import pytest
from textual import events
from textual.pilot import Pilot
from textual.widgets import Collapsible, Input

from aisquare.cli.ui import settings_kit
from aisquare.cli.ui.save_model import CommitInput
from aisquare.cli.ui.views import app_settings as settings_mod
from aisquare.cli.ui.views.app_settings import AGENT_ADVANCED, AppSettingsView
from aisquare.core import paths
from aisquare.core.config import load_config
from tests.test_ui_app_settings import AppHost, drive, settle

PASTED = "9" * 400
"""What the paste held: a number of 400 digits."""
INT64 = range(-(2**63), 2**63)
"""What a TOML integer holds."""

FIELDS = {
    "max-agents": ("fleet", "max_agents_per_project"),
    "accounts-switch-at": ("accounts", "switch_at"),
    "accounts-wait-minutes": ("accounts", "wait_if_reset_within_minutes"),
    settings_mod.AUTO_STOP_IDLE: ("fleet", "auto_stop_idle_minutes"),
    settings_mod.TIDY_LIMIT_GB: ("tidy", "limit_gb"),
}
"""Every number field App settings has, by id, with the key it writes."""

PASTES = (
    PASTED,
    "-" + PASTED,
    "9" * 5000,  # past what Python's int reads at all
    "1e400",
    "nan",
    "inf",
    "-1",
    "0" * 30 + "5000000000000000000000",
)
"""What a paste may hold: each off every field's range, or no number."""


def _file_reads_strictly() -> dict[str, Any]:
    """``config.toml`` as a TOML reader that keeps the spec reads it (every integer 64-bit),
    and as rlx reads it; nothing when nothing was written."""
    path = paths.config_path()
    data = tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    wide: list[object] = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
        elif isinstance(node, int) and not isinstance(node, bool) and node not in INT64:
            wide.append(node)

    walk(data)
    assert wide == [], "an integer no 64-bit TOML reader takes"
    load_config()
    return data


def _held(data: dict[str, Any], key: tuple[str, str]) -> object:
    section, name = key
    return data.get(section, {}).get(name)


def test_the_kits_whole_number_reads_inside_its_range_and_refuses_in_its_own_words() -> None:
    read = settings_kit.whole_number
    assert read(" 42 ", 1, 100, "no") == 42
    assert read("+7", 1, 100, "no") == 7
    assert read("0007", 1, 100, "no") == 7, "leading zeros are no digits of the number"
    assert read("0", 0, 10, "no") == 0
    for words in ("", "x", "4.5", "1e3", "1_000", "١٢", "101", "0", PASTED, "9" * 5000):
        with pytest.raises(ValueError) as refused:
            read(words, 1, 100, "the words")
        assert str(refused.value) == "the words", words


@pytest.mark.parametrize("wid", ["max-agents", "accounts-wait-minutes"])
def test_a_400_digit_paste_is_refused_under_its_field_and_the_file_still_reads(wid: str) -> None:
    """The two fields found taking it: the paste lands in the field, as a person's does
    (Textual's ``Paste``), Enter refuses it in a line under the field, in the field's words,
    not the paste's, and nothing is written. A number in range then saves."""

    async def scenario(pilot: Pilot[None], host: AppHost) -> dict[str, Any]:
        await settle(pilot)
        host.query_one(f"#{AGENT_ADVANCED}", Collapsible).collapsed = False
        await settle(pilot)
        view = host.query_one(AppSettingsView)
        field = host.query_one(f"#{wid}", Input)
        field.scroll_visible(animate=False, immediate=True)
        field.focus()
        await settle(pilot)
        field.value = ""
        field.post_message(events.Paste(PASTED))
        await settle(pilot)
        seen: dict[str, Any] = {"pasted": field.value}
        await pilot.press("enter")
        await settle(pilot)
        seen["said"] = view.problem(field)
        seen["written"] = paths.config_path().exists()
        field.value = "7"
        await pilot.press("enter")
        await settle(pilot)
        seen["then"] = (view.problem(field), _held(_file_reads_strictly(), FIELDS[wid]))
        return seen

    seen = drive(scenario)
    assert seen["pasted"] == PASTED, "the paste reached the field"
    assert seen["said"].startswith("not saved: "), seen["said"]
    assert "9999" not in seen["said"] and len(seen["said"]) < 120, "the field's words, not it"
    assert seen["written"] is False, "a refused value never reaches the writer"
    assert seen["then"] == ("", 7), "a number in range saves, and the line goes"


@pytest.mark.parametrize("wid", sorted(FIELDS))
def test_every_number_field_refuses_each_paste_and_the_file_reads_after_each(wid: str) -> None:
    """The sweep (SF1): each of App settings' number fields, given each paste and left, as a
    person leaves it, refuses it under the field and keeps the file's value; the file reads
    after each, every integer 64-bit."""
    key = FIELDS[wid]

    async def scenario(pilot: Pilot[None], host: AppHost) -> list[tuple[str, str, object]]:
        await settle(pilot)
        view = host.query_one(AppSettingsView)
        field = host.query_one(f"#{wid}", CommitInput)
        before = _held(_file_reads_strictly(), key)
        seen: list[tuple[str, str, object]] = []
        for pasted in PASTES:
            field.value = pasted
            field.commit()
            await settle(pilot)
            held = _held(_file_reads_strictly(), key)
            seen.append((pasted[:12], view.problem(field), held == before))
        return seen

    for pasted, said, kept in drive(scenario):
        assert said.startswith("not saved: ") and "9999" not in said, (wid, pasted, said)
        assert kept, (wid, pasted)


def test_each_range_says_its_own_numbers() -> None:
    """The words name the range the field reads, so a person knows what to type."""
    low, high = settings_mod.MAX_AGENTS_RANGE
    assert f"at least {low} and at most {high}" in settings_mod.MAX_AGENTS_REFUSED
    assert "auto" in settings_mod.MAX_AGENTS_REFUSED
    low, high = settings_mod.WAIT_MINUTES_RANGE
    assert f"from {low} to {high} (a week)" in settings_mod.WAIT_MINUTES_REFUSED
    assert high == 7 * 24 * 60
    assert str(settings_mod.LIMIT_GB_HIGH) in settings_mod.LIMIT_GB_REFUSED
