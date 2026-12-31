"""What a release's CHANGELOG section says is said once, when it ships (review r23 of #113).

The merge of 0.9.0 kept the PR's rewording of eleven lines that were released as main wrote
them, so the 0.9.0 section said 0.9.0 had ``--agent codex``. A release's section is the
release's: what a later version changes about it goes in that version's own entry.

[Unreleased]'s own rules hold for the newest release's section too (CI15). A release commit
renames [Unreleased] to the release's heading and opens an empty [Unreleased] above it, so
from that commit on, the rules read only the empty one.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from pathlib import Path

import pytest

CHANGELOG = Path(__file__).resolve().parents[1] / "CHANGELOG.md"

#: Each release's section as its tag has it: from its ``## [x.y.z] - <date>`` heading up to the
#: line before the next ``## [`` heading (:func:`_section`), as sha256. A section only changes
#: with a release's tag; changing it here is a decision, and this digest is where it is made.
#: A release adds its own line, its section's digest as its tag has it (sed's dots escaped):
#:
#:     git show v0.10.3:CHANGELOG.md | sed -n '/^## \[0\.10\.3\]/,/^## \[/p' |
#:         sed '$d' | shasum -a 256
RELEASED = {
    "0.9.0": "51902fe659bf77d93bc25b67220e65f6193041de04214a4d8020f260a984563e",
    "0.10.0": "98408cbbb2685017aafe74a189c4a50cd821f3c6144bda99e5df0c27c75fa8ce",
    "0.10.1": "3202aa8c60cff0d81af8f0be46482ee313b0d827b65d4814b394eed38e7424e2",
    "0.10.2": "2576b202a5718b56b5f4b2a7a0ac66363717edca94479d38645985b0aa16819b",
    "0.10.2.1": "883e98293eab9656ace95ef8e041642164987e29b94bc0f021c15b127e42ef3a",
    "0.10.3": "50737ffb7fcaa6f0cbd832aa1f4c04b0ec83ba0003e6052521d9f511d2130769",
    "0.10.4": "09ee74ba748dbdd1d294b1fa2537cdd6356d7b50a34bd1d9c01f6c262cf4e0d4",
    "0.10.5": "8db78473cf45959ecdcb2a95dd6f43a8bce60d20233f90bfa3cc9b002d9ab139",
    "0.10.6": "274523639c8c8ac7b5467ada4ae0a50156deb458c6998c0ffae9efd24cdf17ab",
    "0.10.7": "4545b9d5267bf96f669a321a392ee7c41372790d6c77092688a691527e3246f1",
}


def _section(text: str, version: str) -> str:
    found = re.search(rf"^## \[{re.escape(version)}\].*?(?=^## \[)", text, re.DOTALL | re.MULTILINE)
    assert found is not None, f"no ## [{version}] section"
    return found.group(0)


def _not_as_released(text: str) -> list[str]:
    """The pinned versions whose section in ``text`` is not the one their tag has."""
    return [
        version
        for version, digest in RELEASED.items()
        if hashlib.sha256(_section(text, version).encode("utf-8")).hexdigest() != digest
    ]


def _newest_release(text: str) -> str:
    """The version of the first release's heading: the section the last release commit made
    of [Unreleased]."""
    found = re.search(r"^## \[(\d[^\]]*)\]", text, re.MULTILINE)
    assert found is not None, "no released section"
    return found.group(1)


def _blank_lines_too_many(entry: str) -> list[str]:
    """Two blank lines in a row, as the merge left at the top of [Unreleased] and before the
    first release: one too many (main has one)."""
    return re.findall(r"\n{3,}", entry)


def _asq_for_the_app(entry: str) -> list[str]:
    """The app is rlx (review of #503, m9): "asq" is only ever the command, in backticks."""
    return re.findall(r"(?<![`\w-])asq(?![`\w-])", entry)


def _kimi_without_its_stage(entry: str) -> list[str]:
    """Two Kimis, two stages: Claude Code on a Kimi key is beta (0.10.5), and Kimi Code CLI,
    rlx's native Kimi Code agent, is experimental, behind ``[experimental] kimi`` (KM1). A bold
    lead that names Kimi says one of the two, and an experimental one says it is the native
    agent, so no reader takes the one for the other (the review of KM1's CHANGELOG)."""
    leads = re.findall(r"^- \*\*(.+?)\*\*", re.sub(r"\n  ", " ", entry), re.MULTILINE)
    return [
        lead
        for lead in leads
        if "Kimi" in lead
        and (
            ("beta" in lead) == ("experiment" in lead)
            or ("experiment" in lead and not re.search(r"(?i)native|Kimi Code CLI", lead))
        )
    ]


RULES: dict[str, Callable[[str], list[str]]] = {
    "one-blank-line": _blank_lines_too_many,
    "rlx-never-asq": _asq_for_the_app,
    "kimi-says-its-stage": _kimi_without_its_stage,
}

#: Each rule's violation, as an entry would carry it.
PLANTED = {
    "one-blank-line": "\n- **A line after two blank lines.**\n\n\n",
    "rlx-never-asq": "- **asq starts its agents on their own.**\n\n",
    "kimi-says-its-stage": "- **Kimi Code agents run in rlx.**\n\n",
}


def _entry(text: str, which: str) -> str:
    return _section(text, "Unreleased" if which == "Unreleased" else _newest_release(text))


def test_a_released_section_is_the_one_that_was_released() -> None:
    edited = _not_as_released(CHANGELOG.read_text(encoding="utf-8"))
    assert edited == [], "; ".join(
        f"the ## [{version}] section is not what v{version} shipped: restore it with "
        f"`git show v{version}:CHANGELOG.md`, and put the new wording in [Unreleased]"
        for version in edited
    )


@pytest.mark.parametrize("where", ["heading", "last-line"])
@pytest.mark.parametrize("version", list(RELEASED))
def test_an_edit_to_a_released_section_breaks_its_own_pin_alone(version: str, where: str) -> None:
    """The pin holds the whole section, its heading to its last line, and only its own:
    an edit planted at either end of one section breaks that section's pin and no other.
    Against the file as it is, so a real edit fails the test above, and not these."""
    text = CHANGELOG.read_text(encoding="utf-8")
    section = _section(text, version)
    lines = section.split("\n")
    at = 0 if where == "heading" else max(i for i, line in enumerate(lines) if line.strip())
    lines[at] += " (edited)"

    before = set(_not_as_released(text))
    after = set(_not_as_released(text.replace(section, "\n".join(lines), 1)))
    assert version in after and after - {version} == before - {version}


@pytest.mark.parametrize("which", ["Unreleased", "newest-release"])
@pytest.mark.parametrize("rule", list(RULES))
def test_an_entry_keeps_the_unreleased_rules(rule: str, which: str) -> None:
    """[Unreleased], and the newest release's section, which was [Unreleased] until its
    release commit: an empty [Unreleased] above it reads nothing it says (CI15)."""
    assert RULES[rule](_entry(CHANGELOG.read_text(encoding="utf-8"), which)) == []


@pytest.mark.parametrize("rule", list(RULES))
def test_a_release_commit_leaves_the_rules_reading_what_it_released(rule: str) -> None:
    """A violation planted in [Unreleased] is found there, and found again once a release
    commit has made [Unreleased] its section and opened an empty one above: before CI15,
    the rules read only the empty one, and passed."""
    text = CHANGELOG.read_text(encoding="utf-8")
    planted = text.replace("## [Unreleased]\n\n", f"## [Unreleased]\n\n{PLANTED[rule]}", 1)
    released = planted.replace(
        "## [Unreleased]\n", "## [Unreleased]\n\n## [0.99.0] - 2099-01-01\n", 1
    )

    assert RULES[rule](_entry(planted, "Unreleased")) != []
    assert _newest_release(released) == "0.99.0"
    assert RULES[rule](_entry(released, "Unreleased")) == [], "the rule's blind spot"
    assert RULES[rule](_entry(released, "newest-release")) != []


# --- 0.10.5: its day, and Amazon Ergo and Kimi Code in beta -------------------------------------

#: The day 0.10.5 ships, its heading's date (the owner, 2026-12-15: the date is the release
#: day). A slip moves it, and this with it.
RELEASE_DAY = "2026-12-15"

#: What beta is for a person (RP3c), as the Ergo entry says it and the release notes copy it.
BETA_MEANS = "Beta means it works, it is new, and it may change."


def _entries(section: str) -> dict[str, str]:
    """Each entry of ``section`` by its bold lead, its wraps joined: ``- **<lead>** <rest>``."""
    joined = re.sub(r"\n  ", " ", section)
    return dict(re.findall(r"^- \*\*(.+?)\*\*(.*)$", joined, re.MULTILINE))


def test_0105s_heading_is_its_release_day() -> None:
    text = CHANGELOG.read_text(encoding="utf-8")
    found = re.search(r"^## \[0\.10\.5\] - (\S+)$", text, re.MULTILINE)
    assert found is not None and found.group(1) == RELEASE_DAY, found


def test_0105_says_amazon_ergo_and_kimi_code_are_beta_and_what_that_means() -> None:
    """The owner, 2026-12-15: "ergo and kimi both you can ship as beta". Every [0.10.5] entry
    whose bold lead names Amazon Ergo or Kimi Code says beta there, the day-one lead says it
    of Ergo, and Ergo's entry says what beta is for a person."""
    section = _section(CHANGELOG.read_text(encoding="utf-8"), "0.10.5")
    entries = _entries(section)
    named = {lead: rest for lead, rest in entries.items() if re.search(r"Amazon Ergo|Kimi", lead)}
    ergo = next(lead for lead in named if lead.startswith("A new kind of account, Amazon Ergo,"))
    assert ergo.endswith("through Amazon Bedrock, in beta,"), ergo
    assert BETA_MEANS in named[ergo], named[ergo]
    assert len(named) >= 3, list(named)  # Ergo's, the marks', Kimi's (and #958's while kept)
    assert [lead for lead in named if "beta" not in lead] == []
    lead = " ".join(section.split("### ")[0].split())
    assert "Claude Code can run on Amazon Ergo, in beta," in lead, lead
