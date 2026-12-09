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
  at its end with "…", so the version, first, never is; where the long form would leave the
  name too few cells (asq at 70 to 84 columns), the short form, "rlx 0.10.2.1 · project rlx
  0.10.3", so some of the name always shows.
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
from aisquare.cli.ui.sidebar import DoctorSelected
from aisquare.cli.ui.views.doctor import NAME_CELLS, scope_line
from aisquare.core import version as version_mod
from aisquare.core.store import store_session
from aisquare.core.version import __version__
from aisquare.models import DoctorCheck, ProjectInfo
from tests.conftest import _DEVELOPERS_HOME
from tests.test_ui_settings_hub import GOOD, PASSING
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


def _called(call: ast.Call, aliases: dict[str, str] | None = None) -> str | None:
    """The name a call calls: ``version`` for ``version(…)`` and ``metadata.version(…)``, and
    for ``v(…)`` after ``from importlib.metadata import version as v`` (``aliases``)."""
    func = call.func
    if isinstance(func, ast.Name):
        return (aliases or {}).get(func.id, func.id)
    return getattr(func, "attr", None)


METADATA_MODULES = frozenset({"importlib.metadata", "importlib_metadata"})
"""The modules a distribution's version is read from."""


def _aliases(tree: ast.Module) -> dict[str, str]:
    """``{alias: name}`` for each of :data:`METADATA_MODULES`' functions imported under another
    name: ``from importlib.metadata import version as v`` is ``{"v": "version"}``. A module
    imported under another name (``import importlib.metadata as md``) needs none: its
    ``md.version(…)`` is read by the attribute's name."""
    return {
        alias.asname: alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module in METADATA_MODULES
        for alias in node.names
        if alias.asname
    }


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


def _holds_ours(node: ast.expr | None, aliases: dict[str, str] | None = None) -> bool:
    """Whether ``node`` hands back our distribution: ``distribution(DISTRIBUTION)``."""
    return isinstance(node, ast.Call) and _called(node, aliases) in HOLDS and _ours(node)


def version_reads(tree: ast.Module) -> list[int]:
    """The lines that read our distribution's version: ``version(…)`` or ``metadata(…)`` of it,
    or ``.version`` or ``.metadata`` of a distribution of it, taken there or through a name it
    was assigned to; any of those functions imported under another name too. Our distribution's
    name passed through a variable (``name = "aisquare-cli"``; ``version(name)``) is not
    followed: the scan reads each call, not where its values came from."""
    aliases = _aliases(tree)
    held: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign | ast.AnnAssign) and _holds_ours(node.value, aliases):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            held.update(target.id for target in targets if isinstance(target, ast.Name))
    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _called(node, aliases) in READS and _ours(node):
            lines.append(node.lineno)
        elif isinstance(node, ast.Attribute) and node.attr in READS:
            base = node.value
            if _holds_ours(base, aliases) or (isinstance(base, ast.Name) and base.id in held):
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
    ("core/registry.py", "self.name"): "a registry's kind (0.11.0): not an rlx daemons id",
}
"""The f-strings that write "rlx " and then a value that is no release, with what they say."""


PRODUCT = "PRODUCT_NAME"
"""``core.version.PRODUCT_NAME``, "rlx": a string that puts it together with a value names rlx
as the literal does."""
RLX_BEFORE = re.compile(r"(?:^|\W)rlx v?$")
"""A string's text that ends where a release would follow "rlx": ``rlx ``, ``rlx v``."""
RLX_PLACEHOLDER = re.compile(
    r"(?:^|\W)rlx v?(?:%(?:\([^)]*\))?[-#0 +]*\d*(?:\.\d+)?[sdr]|\{[^}]*\})"
)
""""rlx " and then a placeholder: ``rlx %s``, ``rlx v%(version)s``, ``rlx {}``, ``rlx {0}``."""


def _product_names(tree: ast.Module) -> frozenset[str]:
    """The names rlx's name goes by in a module: ``PRODUCT_NAME``, and what it is imported as
    (``from aisquare.core.version import PRODUCT_NAME as name``)."""
    return frozenset(
        {PRODUCT}
        | {
            alias.asname
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
            for alias in node.names
            if alias.name == PRODUCT and alias.asname
        }
    )


def _product(node: ast.expr, names: frozenset[str] = frozenset({PRODUCT})) -> bool:
    """Whether ``node`` is rlx's name by its constant: ``PRODUCT_NAME``,
    ``version.PRODUCT_NAME``, or a name it was imported as (``names``)."""
    if isinstance(node, ast.Name):
        return node.id in names
    return getattr(node, "attr", None) == PRODUCT


def _pieces(
    node: ast.expr, names: frozenset[str] = frozenset({PRODUCT})
) -> list[str | ast.expr] | None:
    """A string's pieces, in order, as an f-string or a ``+`` chain puts it together: each
    piece's text, rlx's name by its constant read as "rlx", or the value it puts in; adjacent
    texts joined. ``None`` for an expression that puts no string together."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if _product(node, names):
        return ["rlx"]
    parts: list[str | ast.expr] = []
    if isinstance(node, ast.JoinedStr):
        for part in node.values:
            if isinstance(part, ast.Constant) and isinstance(part.value, str):
                parts.append(part.value)
            elif isinstance(part, ast.FormattedValue):
                parts.append("rlx" if _product(part.value, names) else part.value)
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _pieces(node.left, names), _pieces(node.right, names)
        if left is None and right is None:
            return None
        parts = [
            *(left if left is not None else [node.left]),
            *(right if right is not None else [node.right]),
        ]
    else:
        return None
    pieces: list[str | ast.expr] = []
    for piece in parts:
        if isinstance(piece, str) and pieces and isinstance(pieces[-1], str):
            pieces[-1] += piece
        else:
            pieces.append(piece)
    return pieces


def _template(node: ast.expr) -> tuple[str, list[ast.expr]] | None:
    """A ``%`` format's or a ``str.format`` call's template and the values it puts in."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        if isinstance(node.left, ast.Constant) and isinstance(node.left.value, str):
            return node.left.value, [node.right]
    elif (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "format"
        and isinstance(node.func.value, ast.Constant)
        and isinstance(node.func.value.value, str)
    ):
        return node.func.value.value, [*node.args, *(kw.value for kw in node.keywords)]
    return None


def hand_named_releases(tree: ast.Module, path: str = "") -> list[tuple[int, str]]:
    """``(line, the value)`` for each string that writes "rlx " (or "rlx v") and then a value
    of its own, however it is put together: an f-string (``f"rlx {v}"``,
    ``f"{PRODUCT_NAME} {v}"``), a ``+`` chain (``"rlx " + v``), a ``%`` format
    (``"rlx %s" % v``) or ``str.format`` (``"rlx {}".format(v)``); but those
    :data:`NOT_A_RELEASE` names: a release is named by ``release_name``, never by hand. Text
    passed through a variable first (``said = "rlx "``; ``said + v``) is not followed: the scan
    reads each expression, not where its values came from."""
    names = _product_names(tree)
    found: set[tuple[int, str]] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.expr):
            continue
        template = _template(node)
        if template is not None:
            text, values = template
            if RLX_PLACEHOLDER.search(text):
                found.add((node.lineno, ", ".join(ast.unparse(value) for value in values)))
            continue
        if not isinstance(node, ast.JoinedStr | ast.BinOp):
            continue
        pieces = _pieces(node, names)
        for before, value in zip(pieces or [], (pieces or [])[1:], strict=False):
            if (
                isinstance(before, str)
                and RLX_BEFORE.search(before)
                and isinstance(value, ast.expr)
                and (path, ast.unparse(value)) not in NOT_A_RELEASE
            ):
                found.add((node.lineno, ast.unparse(value)))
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
        if SRC / path != THE_ONE_READER
        for line, value in hand_named_releases(tree, path)
    }
    assert not found, f"say it with core.version.release_name(…): {sorted(found)}"
    helper = ast.parse(THE_ONE_READER.read_text(encoding="utf-8"))
    assert hand_named_releases(helper), 'the helper\'s own f"{PRODUCT_NAME} {…}": the one'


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
    aliased = """
from importlib.metadata import version as v, distribution as dist
from importlib_metadata import metadata as meta
a = v("aisquare-cli")
b = dist(DISTRIBUTION).version
c = meta("AISquare_CLI")["Version"]
"""
    assert version_reads(ast.parse(aliased)) == [4, 5, 6], "a function imported as another name"
    by_a_variable = """
from importlib.metadata import version
name = "aisquare-cli"
a = version(name)
"""
    assert version_reads(ast.parse(by_a_variable)) == [], (
        "the name passed through a variable is not followed: the scan reads each call alone"
    )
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
    put_together = """
a = f"{PRODUCT_NAME} {__version__}"
from aisquare.core.version import PRODUCT_NAME as product
b = f"{product} {found.version}"
c = f"{version.PRODUCT_NAME} v{found.version} is running"
d = "rlx " + other.version
e = "asking " + PRODUCT_NAME + " " + found.version + " to quit"
f = "rlx %s" % __version__
g = "rlx v%(v)s is up to date" % {"v": found.version}
h = "rlx {}".format(plan.latest)
"""
    assert hand_named_releases(ast.parse(put_together)) == [
        (2, "__version__"),
        (4, "found.version"),
        (5, "found.version"),
        (6, "other.version"),
        (7, "found.version"),
        (8, "__version__"),
        (9, "{'v': found.version}"),
        (10, "plan.latest"),
    ], "PRODUCT_NAME (imported as another name too) in an f-string, a + chain, % and .format"
    not_a_release = """
a = "rlx " + "doctor"
b = f"{PRODUCT_NAME} doctor --fix"
c = "%s, then rlx" % step
d = "rlx: {}".format(error)
e = release_name(found.version) + " is up to date"
said = "rlx "
f = said + found.version
"""
    assert hand_named_releases(ast.parse(not_a_release)) == [], (
        "no value after rlx, or none put in by hand; a text passed through a variable first "
        "(said + …) is not followed"
    )
    allowed_values = "a = f'✓ rlx {verb} at {home}'\nb = f\"rlx {' '.join(argv)}\""
    assert hand_named_releases(ast.parse(allowed_values), "cli/common.py") == [
        (2, "' '.join(argv)")
    ], "allowed where it is, not anywhere"


# --- the Doctor page ----------------------------------------------------------------------------

LIKE_A_RELEASE = "rlx 9.9.9"
"""A project's name that reads like a release of rlx (the owner's was "rlx 0.10.3")."""
LONG = "Payments, the whole of the billing and the ledgers, every region and every currency"
"""A project's name longer than the header's row has room for, at 80 columns and at 120."""

MEASURED_AT = "0.10.2.1"
"""The release the header's widths below were measured with. Where the long form fits moves
with the release's length: "rlx 0.10.3" is two cells shorter, so its long form fits at 70
columns for this machine and at 80 for a short name (RP1). The tests that draw the header at
a width show this release, so they hold whatever the next one is; the real one's header is
:func:`test_the_doctor_header_names_rlx_s_version_and_the_project_as_a_project`'s."""


def _measured_release(monkeypatch: pytest.MonkeyPatch) -> str:
    """rlx's name for itself while the app shows :data:`MEASURED_AT` as its version."""
    monkeypatch.setattr(version_mod, "__version__", MEASURED_AT)
    return version_mod.release_name()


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
    """The Doctor page for the selected project, its header as drawn. Opened by the message the
    settings hub's Doctor link posts (``tests/test_ui_settings_hub.py`` clicks it), which a
    narrow terminal's layout has no room to click, and the page focused, as the click leaves
    it: an unfocused side is faded (``Panes``)."""

    async def run() -> Header:
        app = FleetApp(
            refresh_seconds=3600,
            doctor=_doctor,
            accounts=None,
            headroom=lambda accounts: GOOD,
            headroom_seconds=3600,
        )
        async with app.run_test(size=size):
            app.theme = theme
            await settle_page(app)
            app.doctor_scope = "prj_v"
            app.post_message(DoctorSelected(None))
            await settle_page(app)
            app.query_one("#doctor-rerun").focus()  # the page in use, as the click leaves it
            await settle_page(app)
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


def test_the_machine_s_checks_name_rlx_s_version_and_this_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No project: the header names rlx's version and "this machine"; at 70 columns, where the
    long form does not fit (with :data:`MEASURED_AT`'s length), the short form, whole."""
    _scratch()

    assert _header().text == f"{RLX} · checks for this machine"
    measured = _measured_release(monkeypatch)
    assert _header((70, 40)).row.rstrip() == f"{measured} · this machine"


@pytest.mark.parametrize(
    ("room", "form"),
    [(NAME_CELLS + 5, "long"), (NAME_CELLS, "long"), (NAME_CELLS - 1, "short"), (0, "short")],
)
def test_the_long_form_holds_while_it_leaves_the_name_its_fewest_cells(
    room: int, form: str
) -> None:
    """``scope_line``'s rule: the long form while it leaves the project's name at least
    ``NAME_CELLS`` cells (or the whole line fits), else the short form, the project still named
    as a project. The version is first in both."""
    about = f"the project {LONG}"
    width = len(f"{RLX} · checks for the project ") + room

    said = scope_line(RLX, about, width)

    assert said == (
        f"{RLX} · checks for {about}" if form == "long" else f"{RLX} · project {LONG}"
    ), said
    assert (
        scope_line(RLX, "the project rlx 9.9.9", 10_000)
        == f"{RLX} · checks for the project rlx 9.9.9"
    )


@pytest.mark.parametrize("theme", ["textual-dark", "textual-light"])
@pytest.mark.parametrize("columns", [70, 74, 80, 120])
@pytest.mark.parametrize("name", [LIKE_A_RELEASE, LONG], ids=["like-a-release", "long"])
def test_the_header_is_one_row_in_the_theme_s_ink_and_always_shows_some_of_the_name(
    tmp_path: Path, theme: str, columns: int, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Acceptance 2, a headless ``FleetApp`` at 70, 74, 80 and 120 columns, dark and light: the
    header is one row, drawn in the theme's own foreground, rlx's version first and whole. At
    120 the long form; narrower, where it would leave the name too few cells (at 70 to 73 it
    showed none, for every project: m1 of the review), the short form. A name too long for
    the row is cut at its end with "…", and at least ``NAME_CELLS`` cells of it show. Drawn
    with :data:`MEASURED_AT`'s length, which these widths were measured with."""
    _seed(tmp_path, name)
    measured = _measured_release(monkeypatch)

    header = _header((columns, 40), theme)

    assert header.height == 1, "one row"
    shown = header.row.rstrip()
    prefix = f"{measured} · checks for the project " if columns >= 120 else f"{measured} · project "
    assert shown.startswith(prefix), shown
    part = shown.removeprefix(prefix)
    if part.endswith("…"):
        assert len(shown) == header.width and name.startswith(part[:-1]), "cut at its end"
        assert len(part) >= NAME_CELLS, f"some of the name shows: {shown!r}"
    else:
        assert part == name, shown
    whole = f"{measured} · checks for the project {name}"
    assert header.text == whole, "the header holds the whole line; the row says what fits"
    assert header.ink == header.foreground, f"{theme}: {header.ink.hex}, not the foreground"
