"""DO1 (#41): ``docs/relax-principle.md`` names every kind of need the code has, as the code has it.

The page is how a contributor learns what may ring the bell or take a row in the needs-you lane.
Its table of kinds has one row per kind, and two of its columns are facts the code decides: who
raises it (``needs.AGENT_KINDS``, ``needs.PROJECT_KINDS``) and whether it rings (``needs.RINGS``).
A kind added to ``services/needs.py`` with no row, or a row that says other than the code, fails
here, so the page cannot drift from the code unseen.

One direction only: the page may name a kind the code on this branch does not have yet. It was
written from the branches that add them (RA4 and RA5's ``lost``, ``crashed``, ``manager_down``
and ``fleet_down``), and is checked against each as it lands.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable
from pathlib import Path

from aisquare.cli.ui import icons
from aisquare.services import needs
from tests.ic1_marks import BEFORE_IC1

PAGE = Path(__file__).resolve().parents[1] / "docs" / "relax-principle.md"

_ROW = re.compile(r"^\| `(?P<kind>[a-z_]+)` \| (?P<by>[^|]+?) \| [^|]+ \| (?P<rings>yes|no) \|")
"""A row of the page's table of kinds: its kind, who raises it, when it shows, and whether it
rings. The header row names no kind in backticks, so it is no row here."""

_MARK = re.compile(r"([^\s(]+) \(`icons\.([A-Z_]+)`\)")
"""A mark the page draws beside its name in ``cli.ui.icons``: ``◌ (`icons.EXITED_ICON`)``."""

AGENT = "an agent"
PROJECT = "the project"
BOARD = "the board"


def _project_kinds() -> frozenset[str]:
    """``needs.PROJECT_KINDS``, which RA5 adds; none before it lands."""
    kinds: frozenset[str] = getattr(needs, "PROJECT_KINDS", frozenset())
    return kinds


def rows(page: str) -> dict[str, tuple[str, bool]]:
    """Each kind the page's table names: who raises it, and whether it rings."""
    found: dict[str, tuple[str, bool]] = {}
    for line in page.splitlines():
        if (row := _ROW.match(line)) is not None:
            found[row["kind"]] = (row["by"].strip(), row["rings"] == "yes")
    return found


def disagreements(
    page: str,
    kinds: Iterable[str],
    *,
    agent_kinds: Collection[str],
    project_kinds: Collection[str],
    rings: Collection[str],
) -> list[str]:
    """Where the page says other than the code: a kind with no row, a row whose "Raised by" is
    not the code's, or whose "Rings" is not."""
    named = rows(page)
    found: list[str] = []
    for kind in kinds:
        if kind not in named:
            found.append(f"{kind}: no row")
            continue
        by, rang = named[kind]
        raised = AGENT if kind in agent_kinds else PROJECT if kind in project_kinds else BOARD
        if by != raised:
            found.append(f"{kind}: raised by {by!r} on the page, {raised!r} in the code")
        if rang != (kind in rings):
            found.append(f"{kind}: rings {rang} on the page, {kind in rings} in the code")
    return found


def _against_the_code(
    page: str,
    *,
    kinds: Iterable[str] | None = None,
    agent_kinds: Collection[str] | None = None,
    rings: Collection[str] | None = None,
) -> list[str]:
    """:func:`disagreements` with the code's facts, or with one of them changed (a mutant)."""
    return disagreements(
        page,
        needs.KINDS if kinds is None else kinds,
        agent_kinds=needs.AGENT_KINDS if agent_kinds is None else agent_kinds,
        project_kinds=_project_kinds(),
        rings=needs.RINGS if rings is None else rings,
    )


def test_the_page_names_every_kind_as_the_code_has_it() -> None:
    page = PAGE.read_text(encoding="utf-8")
    assert needs.KINDS, "the code has kinds to check"
    assert _against_the_code(page) == []


def test_the_page_cites_the_code_names_it_is_checked_against() -> None:
    page = PAGE.read_text(encoding="utf-8")
    for name in ("needs.KINDS", "needs.AGENT_KINDS", "needs.PROJECT_KINDS", "needs.RINGS"):
        assert f"`{name}`" in page, name
    assert "tests/test_relax_principle_doc.py" in page, "the checklist says what keeps it honest"


def test_a_new_kind_with_no_row_or_a_row_that_disagrees_fails() -> None:
    """The mutants, run against the page as it is: a kind the code gains with no row; a kind
    the code makes ring, or stops ringing; a kind the code raises from another place."""
    page = PAGE.read_text(encoding="utf-8")
    assert _against_the_code(page, kinds=(*needs.KINDS, "brand_new")) == ["brand_new: no row"]
    assert _against_the_code(page, rings=needs.RINGS | {needs.HANDOVER}) == [
        "handover: rings False on the page, True in the code"
    ]
    assert _against_the_code(page, rings=needs.RINGS - {needs.WAITING}) == [
        "waiting: rings True on the page, False in the code"
    ]
    assert _against_the_code(page, agent_kinds=needs.AGENT_KINDS | {needs.MANAGER_DOWN}) == [
        "manager_down: raised by 'the project' on the page, 'an agent' in the code"
    ]
    without = "\n".join(line for line in page.splitlines() if not line.startswith("| `failed`"))
    assert _against_the_code(without) == ["failed: no row"]


def test_each_row_is_read_whole() -> None:
    """Every kind the page names is read with its two facts: a row the pattern cannot read would
    leave its kind "no row" while the page shows it."""
    page = PAGE.read_text(encoding="utf-8")
    named = rows(page)
    in_the_table = re.findall(r"^\| `([a-z_]+)` \|", page, flags=re.MULTILINE)
    assert sorted(named) == sorted(in_the_table)
    assert {by for by, _ in named.values()} <= {AGENT, PROJECT, BOARD}


def test_each_mark_the_page_draws_is_the_apps() -> None:
    """IC1: a mark the page draws beside its name in ``cli.ui.icons`` is that mark of the active
    set, so a pick of another set that changes one fails here until the page says it; and no
    emoji the app drew before IC1 is left on the page."""
    page = PAGE.read_text(encoding="utf-8")
    drawn = _MARK.findall(page)
    assert {name for _, name in drawn} >= {
        "EXITED_ICON",
        "NOT_MOVED_ICON",
        "LIMITED_ICON",
        "SOUND_ON_ICON",
        "SOUND_OFF_ICON",
    }, drawn
    assert [(mark, name) for mark, name in drawn if mark != getattr(icons, name)] == []
    assert [emoji for emoji in BEFORE_IC1 if emoji in page] == []
