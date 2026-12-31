"""opencode's screen reader beyond the shared contract (``tests/test_adapter_contract.py`` holds it
to every recorded screen): drafts, its lists, its shell mode, the model's words that look like its
own marks, and a box named for rlx's own agent."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.agent_adapters import opencode_screen as screen

RECORDED = json.loads(
    (Path(__file__).parent / "fixtures" / "agent_screens" / "opencode.json").read_text("utf-8")
)
SCREENS: dict[str, dict[str, Any]] = {
    shown["what"]: shown for shown in [*RECORDED["dialogs"], *RECORDED["not_dialogs"]]
}
SIZES = ["", "80x24: ", "200x50: "]


def rows(what: str) -> list[str]:
    return list(SCREENS[what]["rows"])


@pytest.mark.parametrize(
    ("what", "draft"),
    [
        ("a draft on the home screen", "a draft not sent"),
        ("a draft in a session", "a draft in a session"),
        ("a draft typed while a turn runs", "a draft while it works"),
        ("twelve lines pasted: a chip", "[Pasted ~12 lines]"),
        ("its command menu under a draft of /mo", "/mo"),
        ("its file menu under a draft of @", "@"),
        ("its empty prompt, fresh: the home screen and its hint", ""),
        ("both turns done", ""),
        ("asks for a command, Allow once chosen", None),
    ],
)
def test_the_draft_is_the_boxs_own_and_a_hint_is_none(what: str, draft: str | None) -> None:
    assert screen.composer_on_screen(rows(what)) == draft
    assert screen.idle_on_screen(rows(what)) is (draft == "")


@pytest.mark.parametrize("size", SIZES)
def test_each_size_reads_the_same(size: str) -> None:
    working = "a turn waiting for the model" + ("" if size else "'s first word")
    assert screen.working_on_screen(rows(size + working))
    question = "the model asks a question"
    words = screen.dialog_on_screen(rows(size + question))
    assert words == ("Which one?" if size else "Which colour should the button be?")
    picker = "its model picker" + ("" if size else " (/models)")
    assert screen.picker_on_screen(rows(size + picker))
    assert not screen.idle_on_screen(rows(size + picker)), "the box is drawn under its list"


def test_every_list_of_its_own_is_named_and_none_other_is_one() -> None:
    named = {what: screen.modal_on_screen(shown["rows"]) for what, shown in SCREENS.items()}
    lists = {what: said for what, said in named.items() if said and said.startswith("a list")}
    assert {said.removeprefix("a list of its own ") for said in lists.values()} == {
        "(Search commands)",
        "(Open)",
        "(Search models)",
        "(Search agents)",
        "(Search sessions in w)",
    }
    for what, shown in SCREENS.items():
        assert screen.picker_on_screen(shown["rows"]) is (what in lists), what


def test_a_line_would_run_as_a_command_in_its_shell_mode() -> None:
    shown = rows("its shell mode, empty")
    assert screen.modal_on_screen(shown) == screen.SHELL_MODE
    assert not screen.idle_on_screen(shown)
    assert screen.idle_on_screen(rows("after a command of the person's own"))


def test_a_missing_provider_is_the_one_dialog_no_event_reports() -> None:
    said = {what: screen.unhooked_dialog(shown["rows"]) for what, shown in SCREENS.items()}
    assert {what for what, words in said.items() if words} == {
        "no provider at all: after a prompt, it wants one"
    }
    assert not screen.idle_on_screen(rows("no provider at all: its first screen"))


def test_words_in_the_conversation_are_not_its_marks() -> None:
    """The model and the person can write anything; only the bottom of the screen is opencode's."""
    shown = rows("both turns done")
    spoken = [
        "     △ Permission required",
        "  ┃  △ Permission required",
        "  ┃   Allow once   Always allow   Reject      enter confirm",
        "     ⬝⬝■■■■⬝⬝ esc interrupt",
        "     Press                                             esc",
        "     right below",
    ]
    talked = [shown[0], *spoken, *shown[len(spoken) + 1 :]]
    assert screen.dialog_on_screen(talked) is None
    assert not screen.working_on_screen(talked)
    assert screen.modal_on_screen(talked) is None
    assert screen.idle_on_screen(talked)


@pytest.mark.parametrize("size", SIZES)
def test_the_box_reads_the_same_under_rlxs_own_agent(size: str) -> None:
    """An agent of rlx's runs as ``rlx``, not ``Build``."""
    done = size + ("the turn done" if size else "both turns done")
    for what, idle in ((done, True), (size + "a turn waiting for the model", True)):
        if what not in SCREENS:
            what += "'s first word"
        ours = [row.replace("Build ·", "rlx ·") for row in rows(what)]
        assert ours != rows(what)
        assert screen.idle_on_screen(ours) is idle
        assert screen.working_on_screen(ours) is screen.working_on_screen(rows(what))


@pytest.mark.parametrize("shown", [[], [""], ["$ "], ["┃"], ["  ╹▀▀▀▀▀▀▀▀▀▀"], ["  ┃  hello"]])
def test_a_screen_of_something_else_is_nothing_of_opencodes(shown: list[str]) -> None:
    assert not screen.idle_on_screen(shown)
    assert not screen.working_on_screen(shown)
    assert not screen.prompt_on_screen(shown)
    assert screen.dialog_on_screen(shown) is None
    assert screen.modal_on_screen(shown) is None
    assert screen.composer_on_screen(shown) is None
