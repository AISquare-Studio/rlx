"""VR1: one place sets rlx's version; everything that shows it reads that one.

The owner, 2026-12-03, after upgrading to 0.10.2.1: "rlx --version does the right thing but
doctor page shows 0.10.3 - thats a bug ... lets just make a single point of setting title of
version number and everywhere else we use the same variable so this mistake does not happen".
The 0.10.3 on the Doctor page was no version: its header said "checks for <the project's
name>", and the project was named "rlx 0.10.3".

- ``pyproject.toml``'s version is the source. ``core.version`` is the one reader of it, from
  this install's metadata (``__version__``), and ``core.version.release_name`` is how rlx
  names a release of itself ("rlx 0.10.2.1") wherever it shows one.
- The scans below hold that over ``src/``. They read code, never prose: a docstring and a
  comment may name any release.
  - No second read of our distribution's version.
  - No literal of the current release in a code-level string, save a past release a note
    names ("laid out before 0.10.2") or a named past-release constant (``FIRST_RELEASE``).
  - No "rlx {version}" written by hand.
  - ``uv.lock``'s own entry names the release ``pyproject.toml`` does (the plugins' pins
    are ``tests/test_claude_plugin.py``'s).
- The Doctor page's header names rlx's version from that helper, then the project AS a
  project: "rlx 0.10.2.1 · checks for the project rlx 0.10.3". One row: a long name is cut
  at its end with "…", so the version, first, never is.
"""

from __future__ import annotations

import ast
import asyncio
import re
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from textual.color import Color
from textual.geometry import Region
from textual.widgets import Static
from typer.testing import CliRunner

from aisquare.cli.app import app as cli
from aisquare.cli.ui.app import FleetApp
from aisquare.core import version as version_mod
from aisquare.core.store import store_session
from aisquare.core.version import __version__
from aisquare.models import DoctorCheck, ProjectInfo
from tests.conftest import _DEVELOPERS_HOME
from tests.test_ui_settings_hub import GOOD, PASSING, _open_doctor
from tests.ui_workers import settle_page

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "aisquare"
THE_ONE_READER = SRC / "core" / "version.py"
"""``core.version``: the one module that reads rlx's version, and the one place a literal of
it could stand (it holds none: the version comes from the metadata)."""
RLX = f"rlx {__version__}"
"""rlx's version as a person reads it: ``rlx --version``'s line, and the Doctor header's start."""
RELEASE: str = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
    "version"
]
"""The current release, as its one source, ``pyproject.toml``, sets it."""


def _sources() -> Iterator[tuple[str, ast.Module]]:
    for path in sorted(SRC.rglob("*.py")):
        yield path.relative_to(SRC).as_posix(), ast.parse(path.read_text(encoding="utf-8"))


def _called(call: ast.Call) -> str | None:
    """The name a call calls: ``version`` for ``version(…)`` and ``metadata.version(…)``."""
    func = call.func
    return func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)


def _ours(call: ast.Call) -> bool:
    """Whether a call's first argument names our distribution: ``DISTRIBUTION``, or its name
    spelt any way ``importlib.metadata`` reads it (``aisquare_cli``, ``AISquare-CLI``)."""
    if not call.args:
        return False
    first = call.args[0]
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        return re.sub(r"[-_.]+", "-", first.value).lower() == "aisquare-cli"
    named = first.id if isinstance(first, ast.Name) else getattr(first, "attr", None)
    return named == "DISTRIBUTION"


READS = frozenset({"version", "metadata"})
"""``importlib.metadata``'s calls that read a distribution's version, or the metadata that
holds it."""
HOLDS = frozenset({"distribution", "get_distribution", "require"})
"""The calls that hand back a distribution, whose ``.version`` or ``.metadata`` reads it.
``core.agents`` takes ours for its RECORD (where this install's binary is), never its version:
that is no read of the version, and is allowed."""


def _holds_ours(node: ast.expr | None) -> bool:
    """Whether ``node`` hands back our distribution: ``distribution(DISTRIBUTION)``."""
    return isinstance(node, ast.Call) and _called(node) in HOLDS and _ours(node)


def version_reads(tree: ast.Module) -> list[int]:
    """The lines that read our distribution's version: ``version(…)`` or ``metadata(…)`` of it,
    or ``.version`` or ``.metadata`` of a distribution of it, taken there or through a name it
    was assigned to."""
    held: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign | ast.AnnAssign) and _holds_ours(node.value):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            held.update(target.id for target in targets if isinstance(target, ast.Name))
    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _called(node) in READS and _ours(node):
            lines.append(node.lineno)
        elif isinstance(node, ast.Attribute) and node.attr in READS:
            base = node.value
            if _holds_ours(base) or (isinstance(base, ast.Name) and base.id in held):
                lines.append(node.lineno)
    return sorted(lines)


def _prose(tree: ast.Module) -> set[int]:
    """A docstring, or any string that stands alone as a statement (an attribute's docstring):
    prose, which the scans never read."""
    return {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }


NAMED_RELEASE = re.compile(r"(?:FIRST|LAST)_[A-Z0-9_]+")
"""A module's constant that names a past release by what it brought: ``FIRST_RELEASE`` (the
first that reads the new home), ``lifecycle.FIRST_SERVICE``. Its whole value may be a release,
even the current one: on rc ``home_migration.FIRST_RELEASE`` is "0.10.2", as is rc's own."""
HISTORY = re.compile(r"\b(?:before|since|after|until)\s+(?:rlx\s+)?$", re.IGNORECASE)
"""A note of a past release: the release right after "before", "since", "after" or "until"
("laid out before 0.10.2", "since rlx 0.10.1")."""


def _named_releases(tree: ast.Module) -> set[int]:
    return {
        id(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and NAMED_RELEASE.fullmatch(node.targets[0].id)
        and isinstance(node.value, ast.Constant)
    }


def release_literals(tree: ast.Module, release: str = RELEASE) -> list[tuple[int, str]]:
    """``(line, string)`` for each string in the code (an f-string's parts too) that holds
    ``release`` whole, not as a part of a longer one (``0.10.2`` in ``0.10.2.1`` or
    ``0.10.2.dev0``), save in a note of a past release (:data:`HISTORY`) or as a named past
    release (:data:`NAMED_RELEASE`). Docstrings and comments are prose and never read."""
    token = re.compile(rf"(?<![\d.]){re.escape(release)}(?![\w]|\.\w)")
    skip = _prose(tree) | _named_releases(tree)
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
            text = node.value
            if any(not HISTORY.search(text[: hit.start()]) for hit in token.finditer(text)):
                found.append((node.lineno, text))
    return sorted(found)


NOT_A_RELEASE = {
    ("cli/common.py", "verb"): "the home that was made or moved: ✓ rlx moved at ~/.rlx",
    ("services/first_run.py", "' '.join(argv)"): "a command line: rlx doctor --fix",
}
"""The f-strings that write "rlx " and then a value that is no release, with what they say."""


def hand_named_releases(tree: ast.Module, path: str = "") -> list[tuple[int, str]]:
    """``(line, the value)`` for each f-string that writes "rlx " (or "rlx v") and then a value
    of its own, but those :data:`NOT_A_RELEASE` names: a release is named by
    ``release_name``, never by hand."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.JoinedStr):
            continue
        for before, value in zip(node.values, node.values[1:], strict=False):
            if (
                isinstance(before, ast.Constant)
                and isinstance(before.value, str)
                and re.search(r"(?:^|\W)rlx v?$", before.value)
                and isinstance(value, ast.FormattedValue)
                and (path, ast.unparse(value.value)) not in NOT_A_RELEASE
            ):
                found.append((node.lineno, ast.unparse(value.value)))
    return sorted(found)


# --- the one source -----------------------------------------------------------------------------


def test_only_core_version_reads_rlx_s_version() -> None:
    """No module but ``core.version`` reads our distribution's version: a second read is a
    second place the version could come from (VR1)."""
    reads = {
        f"{path}:{line}"
        for path, tree in _sources()
        if SRC / path != THE_ONE_READER
        for line in version_reads(tree)
    }
    assert not reads, f"read rlx's version from core.version.__version__ instead: {reads}"
    assert version_reads(ast.parse(THE_ONE_READER.read_text(encoding="utf-8"))), "the one read"


def test_no_code_holds_a_literal_of_the_current_release() -> None:
    """``pyproject.toml``'s release, written in no string of the code: a literal of it is a
    second place the version is set, and the next release leaves it behind (tidy said "in
    0.10.2" in 0.10.2.1). A note of a past release and a named past release are allowed."""
    found = {
        f"{path}:{line}: {text!r}"
        for path, tree in _sources()
        if SRC / path != THE_ONE_READER
        for line, text in release_literals(tree)
    }
    assert not found, f"name it with core.version.release_name(): {sorted(found)}"


def test_rlx_names_its_releases_through_one_helper() -> None:
    """Every "rlx <release>" a person reads is ``core.version.release_name``'s: rlx --version,
    the Doctor page, the update row and its dialogs, the instances, the install and upgrade
    words, the service's status."""
    found = {
        f"{path}:{line}: rlx {{{value}}}"
        for path, tree in _sources()
        for line, value in hand_named_releases(tree, path)
    }
    assert not found, f"say it with core.version.release_name(…): {sorted(found)}"


def test_the_helper_names_this_release_and_any_other() -> None:
    """``release_name``: this install's release by default, another's when given."""
    assert version_mod.release_name() == RLX
    assert version_mod.release_name("0.9.2") == "rlx 0.9.2"


def test_the_lock_names_the_release_pyproject_sets() -> None:
    """``uv.lock``'s own entry, aisquare-cli's, names ``pyproject.toml``'s release: a bump
    without a relock leaves the lock naming the release before."""
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    (ours,) = [package for package in lock["package"] if package["name"] == "aisquare-cli"]
    assert ours["version"] == RELEASE, f"uv.lock says {ours['version']}; run uv lock"


def test_the_scans_see_what_they_rule_out() -> None:
    """Each scan, on the mutants it was written against, and on what it allows."""
    second_reads = """
from importlib.metadata import version, distribution
import importlib.metadata
from aisquare.core.version import DISTRIBUTION
a = version("aisquare-cli")
b = importlib.metadata.version(DISTRIBUTION)
c = importlib.metadata.metadata("aisquare_cli")["Version"]
d = distribution(DISTRIBUTION).version
held = importlib.metadata.distribution(DISTRIBUTION)
e = held.version
"""
    assert version_reads(ast.parse(second_reads)) == [5, 6, 7, 8, 10]
    allowed = """
import importlib.metadata
mcp = importlib.metadata.version("mcp")
distribution = importlib.metadata.distribution(DISTRIBUTION)
listed = [file for file in distribution.files or ()]
"""
    assert version_reads(ast.parse(allowed)) == []

    planted = '''
"""rlx 9.9.9, a docstring: prose."""
BANNER = "rlx 9.9.9"
SAID = f"tidy only reports here in 9.9.9: {x}"
JUST = "9.9.9"
'''
    assert [line for line, _ in release_literals(ast.parse(planted), "9.9.9")] == [3, 4, 5]
    notes = """
FIRST_SERVICE = "9.9.9"
GAP = f"rlx before {FIRST_SERVICE} keeps its home elsewhere"
MOVED = "laid out before 9.9.9 (it cannot be moved)"
SINCE = "personas are yours since rlx 9.9.9"
LONGER = ("9.9.9.1", "9.9.9.dev0", "19.9.9", "v9.9.91")
"""
    assert release_literals(ast.parse(notes), "9.9.9") == []

    by_hand = """
a = f"rlx {__version__}"
b = f"✓ rlx {report.version} (was {plan.current})"
c = f"asking rlx v{other.version} to quit"
d = f"{release_name(plan.current)} is up to date"
e = f"the {SERVICE} runs: {release_name(found.version)}"
"""
    assert hand_named_releases(ast.parse(by_hand)) == [
        (2, "__version__"),
        (3, "report.version"),
        (4, "other.version"),
    ]
    allowed_values = "a = f'✓ rlx {verb} at {home}'\nb = f\"rlx {' '.join(argv)}\""
    assert hand_named_releases(ast.parse(allowed_values), "cli/common.py") == [
        (2, "' '.join(argv)")
    ], "allowed where it is, not anywhere"


# --- the Doctor page ----------------------------------------------------------------------------

LIKE_A_RELEASE = "rlx 9.9.9"
"""A project's name that reads like a release of rlx (the owner's was "rlx 0.10.3")."""
LONG = "Payments, the whole of the billing and the ledgers, every region and every currency"
"""A project's name longer than the header's row has room for, at 80 columns and at 120."""


def _scratch() -> None:
    """Every test here runs in a scratch home of its own: never the developer's."""
    home = Path.home().resolve()
    assert home != _DEVELOPERS_HOME.resolve(), home
    assert _DEVELOPERS_HOME.resolve() not in home.parents, home


def _seed(tmp_path: Path, nickname: str) -> None:
    _scratch()
    root = tmp_path / "app"
    root.mkdir()
    with store_session() as store:
        store.onboard_project(ProjectInfo(id="prj_v", root=root))
        store.set_project_nickname("prj_v", nickname)
        store.set_ui_state("fleet.last_project", "prj_v")


def _doctor() -> list[DoctorCheck]:
    return [PASSING]


@dataclass(frozen=True)
class Header:
    """The Doctor page's header, read while the app runs."""

    text: str
    """What it was handed: the whole line."""
    row: str
    """Its row as drawn: cut where the row ends."""
    width: int
    height: int
    ink: Color
    """The colour its text is drawn in."""
    foreground: Color
    """The theme's own foreground (``$foreground``)."""


def _header(size: tuple[int, int] = (140, 40), theme: str = "textual-dark") -> Header:
    """The Doctor page for the selected project, its header as drawn."""

    async def run() -> Header:
        app = FleetApp(
            refresh_seconds=3600,
            doctor=_doctor,
            accounts=None,
            headroom=lambda accounts: GOOD,
            headroom_seconds=3600,
        )
        async with app.run_test(size=size) as pilot:
            app.theme = theme
            await settle_page(app)
            app.doctor_scope = "prj_v"
            await _open_doctor(pilot)
            header = app.query_one("#doctor-scope", Static)
            text = str(getattr(header.visual, "plain", ""))
            rows = header.render_lines(Region(0, 0, header.size.width, header.size.height))
            (row,) = rows
            inks = {
                segment.style.color.triplet
                for segment in row
                if segment.text.strip() and segment.style and segment.style.color
            }
            (ink,) = inks
            assert ink is not None, "a colour of its own, not the terminal's default"
            foreground = Color.parse(app.get_css_variables()["foreground"])
            width, height = header.size
            return Header(text, row.text, width, height, Color(*ink), foreground)

    return asyncio.run(run())


def test_the_doctor_header_names_rlx_s_version_and_the_project_as_a_project(
    tmp_path: Path,
) -> None:
    """VR1, the owner's report: a project named like a release of rlx ("rlx 9.9.9", the
    owner's "rlx 0.10.3") read, alone after "checks for", as rlx's version. The header now
    names rlx's version first, from ``core.version``, and the project as a project."""
    _seed(tmp_path, LIKE_A_RELEASE)

    text = _header().text

    assert text == f"{RLX} · checks for the project {LIKE_A_RELEASE}"


def test_rlx_version_and_the_doctor_header_say_one_version(tmp_path: Path) -> None:
    """What ``rlx --version`` prints is what the Doctor's header says rlx is."""
    _seed(tmp_path, LIKE_A_RELEASE)

    printed = CliRunner().invoke(cli, ["--version"])
    text = _header().text

    assert printed.exit_code == 0, printed.output
    assert printed.output == f"{RLX}\n"
    assert text.split(" · ")[0] == printed.output.strip()


def test_the_machine_s_checks_name_rlx_s_version_and_this_machine(tmp_path: Path) -> None:
    """No project: the header names rlx's version and "this machine"."""
    _scratch()

    assert _header().text == f"{RLX} · checks for this machine"


@pytest.mark.parametrize("theme", ["textual-dark", "textual-light"])
@pytest.mark.parametrize("columns", [80, 120])
@pytest.mark.parametrize("name", [LIKE_A_RELEASE, LONG], ids=["like-a-release", "long"])
def test_the_header_is_one_row_in_the_theme_s_ink_and_a_long_name_is_cut_at_its_end(
    tmp_path: Path, theme: str, columns: int, name: str
) -> None:
    """Acceptance 2, a headless ``FleetApp`` at 80 and 120 columns, dark and light: the
    header is one row, drawn in the theme's own foreground; a name too long for the row is cut
    at its end with "…", and rlx's version, first, is whole."""
    _seed(tmp_path, name)

    header = _header((columns, 40), theme)

    assert header.height == 1, "one row"
    shown = header.row.rstrip()
    assert shown.startswith(f"{RLX} · checks for the project ")
    whole = f"{RLX} · checks for the project {name}"
    if len(whole) <= header.width:
        assert shown == whole
    else:
        assert shown.endswith("…") and len(shown) == header.width, shown
        assert whole.startswith(shown[:-1]), "cut at its end, nowhere else"
    assert header.text == whole, "the header holds the whole name; the row cuts it as drawn"
    assert header.ink == header.foreground, f"{theme}: {header.ink.hex}, not the foreground"
