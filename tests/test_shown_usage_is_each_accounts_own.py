"""The usage figures rlx SHOWS are each account's own, by agent and number (AC2).

AC1 (#749) keyed every reading, pick, hold and limit mark by the account's agent and number
(``claude_accounts.AccountKey``). One ladder numbers every agent's accounts, so a Claude Code
account and a Codex account share a number only after a rollback to 0.9.2. The figures SHOWN
still went through maps by number (#6762, its MISLABEL ONLY paths), so where the two shared one,
a row could show the other agent's figure:

- the Accounts page's rows, its trends and its fleet line;
- ``accounts list --usage``;
- ``accounts usage``, its ``all`` row, its fleet line and the status line's ``fleet.json``;
- the sidebar's ``#N·NN%`` and the agent info line, one map over every agent's summaries
  (``limit_by_slot``).

Part one is the DIFFERENTIAL test: with Claude Code's accounts alone (the owner's setup), every
one of those shows what rc c21edfec showed, over usage levels, plans, signed-out slots, a disabled
account and live agents (AC1's scenarios, ``tests/test_a_shared_account_number_mixes_no_usage``).
The same harness ran on rc's code, and what it showed is
``fixtures/shown_usage/claude_code_only_rc_c21edfec.json``: each command's output, the page's rows
and lines, the sidebar's rows, and the requests each cost.

#106 redrew three of those surfaces for every agent: the page's rows (each reset under its
bar, ``↻ 2h``), its fleet line and ``accounts usage``'s (named for what they count, where they
said ``Fleet:``), and ``accounts usage``'s table (the page's plan column). What they show on
those machines is ``fixtures/shown_usage/claude_code_only_106.json``, recorded by the same
harness. :func:`test_what_106_redrew_is_rcs_once_its_layout_is_undone` holds them to rc's
recording byte for byte once those three layout changes are undone, and nothing else
(:func:`laid_out_as_rc`; the count in the opening words is rc's own JSON's): every word, figure
and request, as on every other surface (#118, the #106 tester's S1). A word changed on one of
them fails (:data:`WORD_CHANGES`), and so does each layout change left in place.
:func:`test_what_106_redrew_shows_rcs_figures` holds their figures to rc's too, row by row.

One word was added to them since, on purpose: a disabled account's row says ``disabled`` under
its name (K2b's addendum 3, #80; K1T, board seq 8711), where rc said so with a visible *Enable*
the page's narrow layout folds away. #106's recording has it on that row, and the comparison
with rc takes it out of a disabled account's row alone (:func:`_without_the_disabled_word`).

Part two shares numbers between the agents: one test per path, each failing on rc c21edfec.
"""

from __future__ import annotations

import json
import os
import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePath, PureWindowsPath
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widgets import Static
from typer.testing import CliRunner

from aisquare.cli.app import app as cli_app
from aisquare.cli.ui.sidebar import AgentRow
from aisquare.cli.ui.views.agent import info_line
from aisquare.core.store import store_session
from aisquare.models import (
    SESSION_WINDOW,
    WEEK_WINDOW,
    ClaudeAccount,
    ClaudeUsage,
    FleetAgent,
    FleetAgentStatus,
    ProjectInfo,
    UsageSample,
    UsageWindow,
)
from aisquare.services import claude_accounts as service
from aisquare.statusline import FLEET_FILE
from tests.ic1_marks import as_drawn_now
from tests.test_a_removed_slots_place_goes_with_it import ticking  # noqa: F401 - fixture
from tests.test_a_shared_account_number_mixes_no_usage import (  # noqa: F401 - fixtures, by name
    CLAUDE,
    CODEX,
    SCENARIOS,
    _codex,
    _machine,
    _no_read_mixes_a_number,
    _shared_with,
    _words,
    installed,
    machine,
    work,
)
from tests.test_codex_account_switch import codex_on_path  # noqa: F401 - fixture, by name
from tests.test_fleet_service import claude_on_path  # noqa: F401 - fixture, by name
from tests.test_ui_accounts import cells, line, open_accounts, row
from tests.test_ui_shell import (
    PRIVATE_SOCKET,
    Script,
    card_for,
    drive,
    fleet_app,
    on_screen,
    settle,
    shown,
)
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script
from tests.test_usage_aware_accounts import _Usage

#: Re-exported so pytest collects them here (the guard is autouse there, and here).
no_real_tmux = _no_real_tmux
script = _script

RC_SHOWN = Path(__file__).parent / "fixtures" / "shown_usage" / "claude_code_only_rc_c21edfec.json"
SHOWN_106 = RC_SHOWN.with_name("claude_code_only_106.json")
"""What the surfaces #106 redrew show (:data:`REDRAWN`), by the same harness as rc's."""

REDRAWN: tuple[str, ...] = ("accounts usage", "ui fleet line", "ui rows")
"""The surfaces #106 redrew: compared with :data:`SHOWN_106`, and with rc's recording once their
layout is rc's (:func:`rcs_words_missed`)."""

#: The commands whose output is compared, as a person types them (``--json`` before the group).
COMMANDS: tuple[tuple[str, ...], ...] = (
    ("accounts", "list", "--usage"),
    ("--json", "accounts", "list", "--usage"),
    ("accounts", "usage"),
    ("--json", "accounts", "usage", "--summary"),
)


# --------------------------------------------------------------------------- part one: the table


def _masked(text: str, tmp: PurePath, real: str | None = None) -> str:
    """``text`` with the test's own directory as ``<tmp>``: the scratch home and the stand-in
    binaries live there, and its name is the test's, not rlx's. Each spelling of it is masked:
    as the OS spells it, its real path (``real``, read here when not given), and each of those
    inside a JSON string, where Windows's ``\\`` is written ``\\\\``."""
    plain = {str(tmp), os.path.realpath(tmp) if real is None else real}
    spellings = plain | {json.dumps(spelling)[1:-1] for spelling in plain}
    for spelling in sorted(spellings, key=len, reverse=True):
        text = text.replace(spelling, "<tmp>")
    return text


#: A path under the test's directory or the home, as shown: ``<tmp>`` or ``~`` where a word starts
#: (``backup~\\x`` is no path of the home's), a separator (``/``, Windows's ``\\``, or that inside
#: a JSON string), and the rest of the path, up to a space, a quote, a comma or a bracket.
_SHOWN_PATH = re.compile(r"(?<![^\s\"'(\[])(?:<tmp>|~)(?:\\\\|\\|/)[^\s\"',()\[\]]*")

#: The suffix Windows finds a program by (``PATHEXT``): the stand-in ``claude`` on ``PATH`` is
#: ``claude.CMD`` there, so ``shutil.which`` answers with it.
_WINDOWS_PROGRAM = re.compile(r"\.(?:COM|EXE|BAT|CMD)$", re.IGNORECASE)


def _posix_spelt(shown: Any) -> Any:
    """``shown`` (an answer, or rc's recording of it) with each path under ``<tmp>`` or ``~``
    spelt as on POSIX, where rc was recorded: ``/`` between its parts, and, for one spelt with
    Windows's ``\\``, no program suffix on its last part (``claude.CMD`` is ``claude``).

    Spelling only: every other character is compared as it is. A figure, a word, a path
    anywhere else, a part of a path, or a suffix on a path spelt with ``/`` still differs
    (``test_the_spelling_hides_no_other_difference`` checks each)."""
    if isinstance(shown, dict):
        return {key: _posix_spelt(value) for key, value in shown.items()}
    if isinstance(shown, list):
        return [_posix_spelt(value) for value in shown]
    if not isinstance(shown, str):
        return shown

    def posix(path: re.Match[str]) -> str:
        spelt = path.group(0)
        if "\\" not in spelt:
            return spelt
        head, _, last = re.sub(r"\\\\|\\", "/", spelt).rpartition("/")
        return f"{head}/{_WINDOWS_PROGRAM.sub('', last)}"

    return _SHOWN_PATH.sub(posix, shown)


def _as_compared(shown: Any, sep: str = os.sep) -> Any:
    """``shown`` as the differential compares it with rc's recording, on a platform whose paths
    are spelt with ``sep``: with Windows's ``\\``, :func:`_posix_spelt`; on POSIX, where rc was
    recorded, as it is, so a ``\\`` in a path there (``~\\.claude``) is a regression and reads as
    one (``test_on_posix_a_windows_spelling_is_a_difference``)."""
    return _posix_spelt(shown) if sep == "\\" else shown


#: A run of spaces: a table pads its columns to their widest cell, and a path's length is the
#: test's.
_PADDING = re.compile(r" {2,}")


#: What changed on purpose since Kimi Code is there without a switch (KM1), on a machine with Claude
#: Code accounts alone too, and no figure among it. ``accounts add`` takes that agent, so the hint
#: ``accounts list --usage`` ends with names it: as rc said it, and as it is.
ADD_HINT = (
    "add one: rlx accounts add [--agent codex] · open one: rlx accounts run <slot> · "
    "the Accounts page in rlx does both",
    "add one: rlx accounts add [--agent codex | kimi] · open one: rlx accounts run <slot> · "
    "the Accounts page in rlx does both",
)
#: And its JSON says of that agent, as of every other one, whether it is installed: not here.
NO_KIMI_CODE = {"kimi": {"installed": False, "binary": None, "version": None}}


def with_kimi_code_offered(recorded: dict[str, Any]) -> dict[str, Any]:
    """``recorded`` (one machine's answers) with :data:`ADD_HINT`'s one line as it is now, and
    :data:`NO_KIMI_CODE` last among the JSON's installs, and nothing else."""

    def said(surface: str, change: Callable[[list[str]], list[str]]) -> dict[str, Any]:
        was = recorded[surface]
        return {surface: {**was, "answer": {**was["answer"], "out": change(was["answer"]["out"])}}}

    def hint(out: list[str]) -> list[str]:
        was, now = ADD_HINT
        assert out.count(was) == 1, "the recording holds rc's line once"
        return [now if line == was else line for line in out]

    def installs(out: list[str]) -> list[str]:
        (line,) = out
        told = json.loads(line)
        assert json.dumps(told) == line and "kimi" not in told["installs"]
        told["installs"].update(NO_KIMI_CODE)
        return [json.dumps(told)]

    return {
        **recorded,
        **said("accounts list --usage", hint),
        **said("--json accounts list --usage", installs),
    }


def _lines(text: str, tmp: PurePath, real: str | None = None) -> list[str]:
    """``text``'s lines as compared: masked, each column gap two spaces, no trailing space."""
    masked = _masked(text, tmp, real)
    return _words(_PADDING.sub("  ", line).rstrip() for line in masked.splitlines())


def _fleet_record() -> dict[str, Any] | None:
    """The status line's ``fleet.json`` as ``accounts usage`` wrote it, its moment left out, and
    its labels by what they say (their keys are the scratch home's directories)."""
    path = service.statusline_dir() / FLEET_FILE
    if not path.is_file():
        return None
    record: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    record.pop("updated_at", None)
    record["labels"] = sorted(record.get("labels", {}).values())
    path.unlink()
    return record


def _live_rows() -> list[FleetAgentStatus]:
    """The store's live fleet rows as the sidebar lists them, working."""
    with store_session() as store:
        rows = store.live_fleet_agents()
    return [FleetAgentStatus(agent=row, state="working") for row in rows]


def _shown(of: ProjectInfo, endpoint: _Usage, script: Script, tmp: Path) -> dict[str, Any]:
    """Every figure the paths #6762 names show on this machine, and the requests each cost.

    The commands run in a terminal wide enough that no path is folded across lines."""
    out: dict[str, Any] = {}

    def asked(key: str, answer: Any) -> None:
        out[key] = {"answer": answer, "requests": len(endpoint.calls)}
        endpoint.calls.clear()

    service.statusline_dir().mkdir(parents=True, exist_ok=True)  # so `accounts usage` writes one
    runner = CliRunner()
    for args in COMMANDS:
        result = runner.invoke(cli_app, list(args), env={"COLUMNS": "1000"})
        asked(" ".join(args), {"exit": result.exit_code, "out": _lines(result.stdout, tmp)})
        if args[-1] == "usage":
            asked("fleet.json", _fleet_record())
    script[of.id] = _live_rows()

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        await settle(app)  # the headroom read follows the first accounts frame
        sidebar = [on_screen(row).strip() for row in card_for(app, of.id).query(AgentRow)]
        view = await open_accounts(pilot)
        await settle(app)
        return {
            "sidebar": sidebar,
            "rows": {row.key: _words([line(view, row.key)])[0] for row in view.rows()},  # type: ignore[arg-type]
            "fleet line": _words([shown(view.query_one("#fleet-summary", Static))]),
            "age": _words([shown(view.query_one("#usage-age", Static))]),
        }

    for key, answer in drive(go).items():
        asked(f"ui {key}", answer)
    return out


def _recorded(path: Path = RC_SHOWN) -> dict[str, Any]:
    recorded: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return recorded


def test_the_table_is_rcs_table() -> None:
    """Every scenario has rc's figures recorded, and nothing recorded is left untested; #106's
    recording has each scenario's redrawn surfaces, and those alone."""
    assert sorted(_recorded()) == sorted(SCENARIOS)
    redrawn = _recorded(SHOWN_106)
    assert sorted(redrawn) == sorted(SCENARIOS)
    assert all(sorted(shown) == sorted(REDRAWN) for shown in redrawn.values())


_FIGURES = re.compile(
    r"\b\d+(?:\.\d+)?%"  # a percent
    r"|\b\d+(?:\.\d+)? of \d+ accounts?\b"  # the week's count
    r"|\b\d+ usable\b"
    r"|\b\d+d(?: \d+h)?\b|\b\d+h(?: \d+m)?\b|\b\d+m\b"  # a reset's distance, a reading's age
    r"|\bmax \d+x\b|\bpro\b"  # a plan
)
"""What a surface shows that is a figure: what #106 had to show as rc did, however laid out."""


def _figures(answer: Any) -> list[str]:
    """Every figure in a recorded answer, sorted: one surface's, whatever its layout."""
    return sorted(_FIGURES.findall(json.dumps(answer, ensure_ascii=False)))


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_what_106_redrew_shows_rcs_figures(name: str) -> None:
    """The surfaces #106 redrew show rc's figures (:func:`rcs_figures_missed`)."""
    assert rcs_figures_missed(_recorded()[name], _recorded(SHOWN_106)[name]) == []


def test_two_accounts_figures_swapped_on_the_page_are_missed() -> None:
    """The control: the page's rows compared one by one (the tester's note on #106), so a
    recording whose two accounts show each other's figures fails, though the page as a whole
    shows the same figures as many times."""
    name = next(name for name in sorted(SCENARIOS) if _two_differing(_page_rows(name)))
    rc, redrawn = _recorded()[name], _recorded(SHOWN_106)[name]
    rows = redrawn["ui rows"]["answer"]
    differing = _two_differing(rows)
    assert differing is not None
    first, second = differing
    swapped = {**rows, first: rows[second], second: rows[first]}
    shown = {**redrawn, "ui rows": {**redrawn["ui rows"], "answer": swapped}}
    assert rcs_figures_missed(rc, redrawn) == [], name
    assert rcs_figures_missed(rc, shown) == [f"ui rows: {first}", f"ui rows: {second}"], name


def _page_rows(name: str) -> dict[str, str]:
    rows: dict[str, str] = _recorded(SHOWN_106)[name]["ui rows"]["answer"]
    return rows


def _two_differing(rows: dict[str, str]) -> tuple[str, str] | None:
    """Two accounts on the page whose rows show different figures, the first of them the
    page's first; ``None`` where every row shows the same."""
    if not rows:
        return None
    first = next(iter(rows))
    second = next(
        (account for account, text in rows.items() if _figures(text) != _figures(rows[first])),
        None,
    )
    return (first, second) if second is not None else None


def rcs_figures_missed(rc: dict[str, Any], redrawn: dict[str, Any]) -> list[str]:
    """What the surfaces #106 redrew (``redrawn``, its recording of one machine) do not show as
    ``rc`` did; ``[]`` when they show rc's figures, each as many times: the page's rows and its
    fleet line every one, row by row (no two accounts' figures swapped); ``accounts usage``
    every one and, in its new plan column, each account's plan as the page's row shows it (so
    the CLI's table and the page agree); the same requests. Also the keychain differential's
    (tests/test_keychain_on_events_shows_what_rc_showed.py)."""
    missed = [
        key for key in ("ui fleet line", "ui rows") if _figures(redrawn[key]) != _figures(rc[key])
    ]
    rows = redrawn["ui rows"]["answer"]
    rc_rows = rc["ui rows"]["answer"]
    if sorted(rows) != sorted(rc_rows):
        missed.append("ui rows: the accounts")
    missed += [
        f"ui rows: {account}"
        for account, text in rows.items()
        if account in rc_rows and _figures(text) != _figures(rc_rows[account])
    ]
    plans = Counter(
        plan for text in rows.values() for plan in re.findall(r"\bmax \d+x$|\bpro$", text)
    )
    out = redrawn["accounts usage"]["answer"]["out"]
    added = Counter(
        plan for text in out for plan in re.findall(r"\bmax \d+x(?=$|  )|\bpro(?=$|  )", text)
    )
    if added != plans:
        missed.append("accounts usage: its plan column says each row's plan")
    if (Counter(_figures(redrawn["accounts usage"])) - added) != Counter(
        _figures(rc["accounts usage"])
    ):
        missed.append("accounts usage: its figures")
    if redrawn["accounts usage"]["answer"]["exit"] != rc["accounts usage"]["answer"]["exit"]:
        missed.append("accounts usage: its exit")
    missed += [
        f"{key}: its requests" for key in REDRAWN if redrawn[key]["requests"] != rc[key]["requests"]
    ]
    return missed


LAYOUT_CHANGES: tuple[str, ...] = (
    "resets under the bars",
    "the fleet line's opening",
    "the plan column",
)
"""#106's three layout changes on the surfaces it redrew (:data:`REDRAWN`): what
:func:`laid_out_as_rc` undoes, and all it undoes."""

#: A bar on the page's row, as rc and #106 draw it: ``▮▮▯▯▯ 45%``.
_BAR = re.compile(r"^[▮▯]+ \d+%$")


def rcs_opening(rc: dict[str, Any]) -> str:
    """The words #106's fleet line opens with where rc said ``Fleet`` (``counted_words``), as
    rc's own ``--json accounts usage --summary`` counts the machine: its signed-in accounts,
    the enabled among them, and how many of those it read (``usable``). Tied to rc, so a count
    in them that is not rc's reads as a difference (the #106 tester's S1, "also unanchored")."""
    told = json.loads("\n".join(rc["--json accounts usage --summary"]["answer"]["out"]))
    signed = [shown for shown in told["accounts"] if shown["signed_in"]]
    enabled = [shown for shown in signed if not shown["account"]["disabled"]]
    agents = {shown["account"]["agent"] for shown in enabled}
    kind = "Claude Code " if agents == {"claude-code"} else ""
    many, read = len(enabled), told["summary"]["usable"]
    if many == 1:
        words = f"1 {kind}account"
    elif many < len(signed):
        words = f"{many} enabled {kind}accounts"
    else:
        words = f"All {many} {kind}accounts"
    return words if read >= many else f"{words}, {read} read"


def _resets_after_the_bars(row: str) -> str:
    """A page row with each reset under its bar (``▮▮▯▯▯ 45%  ↻ 4d 3h``) back in rc's reset
    columns after the last bar (``in 4d 3h``). A ``↻`` anywhere but right after a bar stays."""
    kept: list[str] = []
    resets: list[str] = []
    for cell in row.split("  "):
        if cell.startswith("↻ ") and kept and _BAR.match(kept[-1]):
            resets.append(f"in {cell.removeprefix('↻ ')}")
        else:
            kept.append(cell)
    if not resets:
        return row
    after = max(at for at, cell in enumerate(kept) if _BAR.match(cell)) + 1
    return "  ".join([*kept[:after], *resets, *kept[after:]])


DISABLED_WORD = "disabled"
"""What a disabled account's row says under its name, read after the name as its own cell
(``tests.test_ui_accounts.line``): K2b's addendum 3, not rc's."""


def _disabled_slots(rc: dict[str, Any]) -> set[str]:
    """The page rows (by slot) of the accounts rc's own ``--json accounts usage --summary``
    says are disabled."""
    told = json.loads("\n".join(rc["--json accounts usage --summary"]["answer"]["out"]))
    return {
        str(shown["account"]["slot"]) for shown in told["accounts"] if shown["account"]["disabled"]
    }


def _without_the_disabled_word(row: str) -> str:
    """A disabled account's page row as rc showed it: :data:`DISABLED_WORD` out where it is the
    cell right after the name. Anywhere else it stays, and reads as a difference."""
    cells = row.split("  ")
    if cells[2:3] == [DISABLED_WORD]:
        del cells[2]
    return "  ".join(cells)


def _as_fleet(line: str, opening: str) -> str:
    """``line`` opening with rc's ``Fleet`` where it opens with ``opening``; else as it is."""
    said = f"{opening}: "
    return f"Fleet: {line.removeprefix(said)}" if line.startswith(said) else line


def _without_the_plan_column(out: list[str]) -> list[str]:
    """``accounts usage``'s lines with no plan column: its header's ``plan``, and on each
    account's row the cell at that place counted from the row's end (a problem's words span
    the row's window columns, so its cells are fewer from the left)."""
    header = out[0].split("  ") if out else []
    if "plan" not in header:
        return out
    back = header.index("plan") - len(header)
    lines = []
    for at, text in enumerate(out):
        cells = text.split("  ")
        if at == 0 or cells[0].isdigit():
            del cells[back]
        lines.append("  ".join(cells))
    return lines


def laid_out_as_rc(
    redrawn: dict[str, Any], rc: dict[str, Any], *, undone: Iterable[str] = LAYOUT_CHANGES
) -> dict[str, Any]:
    """``redrawn`` (one machine's :data:`REDRAWN`) laid out as rc laid it out: the layout
    changes in ``undone`` (:data:`LAYOUT_CHANGES`) undone, each only where it is exactly what
    #106 changed, and nothing else. Its words, figures and requests stay as they are, so
    anything else #106 changed reads as a difference from rc:

    - the page's rows: each reset under its bar goes back to rc's columns after the bars;
    - the opening words of the page's fleet line and ``accounts usage``'s go back to ``Fleet``
      where they are rc's count (:func:`rcs_opening`);
    - ``accounts usage``'s plan column comes out (:func:`_without_the_plan_column`).

    And, whatever ``undone`` says, the word K2b's addendum 3 put under a disabled account's name
    comes out of that account's row alone, as rc's JSON names it
    (:func:`_without_the_disabled_word`): a word added since #106, not one of its layout changes."""
    laid: dict[str, Any] = json.loads(json.dumps(redrawn))
    disabled = _disabled_slots(rc)
    laid["ui rows"]["answer"] = {
        key: _without_the_disabled_word(text) if key in disabled else text
        for key, text in laid["ui rows"]["answer"].items()
    }
    resets, opening, plan = LAYOUT_CHANGES
    undo = set(undone)
    if resets in undo:
        rows = laid["ui rows"]["answer"]
        laid["ui rows"]["answer"] = {
            key: _resets_after_the_bars(text) for key, text in rows.items()
        }
    usage = laid["accounts usage"]["answer"]
    if opening in undo:
        counted = rcs_opening(rc)
        fleet = laid["ui fleet line"]["answer"]
        laid["ui fleet line"]["answer"] = [_as_fleet(text, counted) for text in fleet]
        usage["out"] = [_as_fleet(text, counted) for text in usage["out"]]
    if plan in undo:
        usage["out"] = _without_the_plan_column(usage["out"])
    return laid


def rcs_words_missed(
    rc: dict[str, Any], redrawn: dict[str, Any], *, undone: Iterable[str] = LAYOUT_CHANGES
) -> list[str]:
    """The surfaces #106 redrew (``redrawn``, of one machine) that are not ``rc``'s byte for
    byte once laid out as rc laid them out (:func:`laid_out_as_rc`): ``[]`` when every word,
    figure and request on them is rc's, as on every other surface (the #106 tester's S1, #118).
    ``undone`` leaves a layout change in place, for the knock-out. Also the keychain
    differential's (tests/test_keychain_on_events_shows_what_rc_showed.py)."""
    laid = laid_out_as_rc(redrawn, rc, undone=undone)
    return [key for key in REDRAWN if laid[key] != rc[key]]


@dataclass(frozen=True)
class WordChange:
    """One word changed on a redrawn surface of a recording, its figures kept: the #106
    tester's W1-W9, which held to #106's own recording alone (S1), and the opening's count.
    ``old`` is a pattern whose first match becomes ``new``; a swap trades the two."""

    says: str
    scenario: str
    surface: str
    old: str
    new: str
    swap: bool = False

    def made(self, recorded: dict[str, Any]) -> dict[str, Any]:
        """``recorded`` (one machine's :data:`REDRAWN`) with this change made, once."""
        text = json.dumps(recorded[self.surface], ensure_ascii=False)
        if self.swap:
            assert self.old in text and self.new in text, self.says
            changed = text.replace(self.old, "\0").replace(self.new, self.old)
            changed = changed.replace("\0", self.new)
        else:
            changed, made = re.subn(self.old, self.new, text, count=1)
            assert made == 1, self.says
        return {**recorded, self.surface: json.loads(changed)}


WORD_CHANGES: tuple[WordChange, ...] = (
    WordChange("W1 a row's email", "a disabled account", "ui rows", "slot1@", "slot9@"),
    WordChange(
        "W2 two rows' emails swapped, figures kept",
        "a disabled account",
        "ui rows",
        "slot1@",
        "slot3@",
        swap=True,
    ),
    WordChange(
        "W3 the account the page's fleet line names",
        "a disabled account",
        "ui fleet line",
        r"\(slot4@",
        "(slot3@",
    ),
    WordChange(
        "W4 (disabled) dropped", "a disabled account", "accounts usage", r" \(disabled\)", ""
    ),
    WordChange(
        "W5 the cause cut",
        "only one signed in",
        "accounts usage",
        r"no (?:login in the Keychain or a )?credentials file",
        "no file",
    ),
    WordChange(
        "W6 a fix's button",
        "only one signed in",
        "accounts usage",
        "press Log in",
        "press Replace key",
    ),
    WordChange(
        "W7 the account accounts usage's fleet line names",
        "a disabled account",
        "accounts usage",
        r"\(account 4\)",
        "(account 3)",
    ),
    WordChange("W8 percent USED", "a disabled account", "accounts usage", "USED", "LEFT"),
    WordChange(
        "W9 the headers' used",
        "a disabled account",
        "accounts usage",
        "session used  week used",
        "session left  week left",
    ),
    WordChange(
        "the opening's count",
        "a disabled account",
        "ui fleet line",
        "3 enabled Claude Code accounts:",
        "4 enabled Claude Code accounts:",
    ),
)
"""The word changes :func:`rcs_words_missed` must miss, each on one machine of a recording."""


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_what_106_redrew_is_rcs_once_its_layout_is_undone(name: str) -> None:
    """The surfaces #106 redrew are rc's, every word, figure and request, once its three
    layout changes are undone (:func:`rcs_words_missed`): held to rc as every other surface."""
    assert rcs_words_missed(_recorded()[name], _recorded(SHOWN_106)[name]) == []


@pytest.mark.parametrize("change", WORD_CHANGES, ids=lambda change: change.says)
def test_a_word_changed_on_a_redrawn_surface_is_not_rcs(change: WordChange) -> None:
    """The control (#118's acceptance): each of the #106 tester's word changes, made in #106's
    recording, figures kept, reads as a difference from rc on its own surface alone."""
    rc, redrawn = _recorded()[change.scenario], _recorded(SHOWN_106)[change.scenario]
    assert rcs_words_missed(rc, redrawn) == [], "unchanged, it is rc's"
    assert rcs_words_missed(rc, change.made(redrawn)) == [change.surface], change.says


def test_the_disabled_word_comes_out_of_a_disabled_accounts_row_alone() -> None:
    """The control for K2b's addendum 3: #106's recording says :data:`DISABLED_WORD` on the
    disabled account's row alone, which is rc's row once it is out; left on it, or put on an
    enabled account's row, it is no rc's."""
    name = "a disabled account"
    rc, redrawn = _recorded()[name], _recorded(SHOWN_106)[name]
    rows: dict[str, str] = redrawn["ui rows"]["answer"]
    rc_rows: dict[str, str] = rc["ui rows"]["answer"]
    said = sorted(key for key, text in rows.items() if DISABLED_WORD in text.split("  "))
    assert said == sorted(_disabled_slots(rc)) == ["2"], rows
    assert rcs_words_missed(rc, redrawn) == []
    for key in said:
        assert _resets_after_the_bars(rows[key]) != rc_rows[key]  # left on it
        assert _resets_after_the_bars(_without_the_disabled_word(rows[key])) == rc_rows[key]
    enabled = next(key for key in sorted(rows) if key not in said)
    cells = rows[enabled].split("  ")
    added = "  ".join([*cells[:2], DISABLED_WORD, *cells[2:]])
    shown = {**redrawn, "ui rows": {**redrawn["ui rows"], "answer": {**rows, enabled: added}}}
    assert rcs_words_missed(rc, shown) == ["ui rows"]


#: The surfaces each layout change, left in place, leaves unlike rc's on every machine.
LEFT_IN_PLACE: dict[str, list[str]] = {
    "resets under the bars": ["ui rows"],
    "the fleet line's opening": ["accounts usage", "ui fleet line"],
    "the plan column": ["accounts usage"],
}


@pytest.mark.parametrize("change", LAYOUT_CHANGES)
def test_a_layout_change_left_in_place_is_not_rcs(change: str) -> None:
    """The knock-out: each of the three undoes is needed, on every machine; with none of them
    every redrawn surface differs from rc."""
    assert sorted(LEFT_IN_PLACE) == sorted(LAYOUT_CHANGES)
    others = [other for other in LAYOUT_CHANGES if other != change]
    for name in sorted(SCENARIOS):
        rc, redrawn = _recorded()[name], _recorded(SHOWN_106)[name]
        assert rcs_words_missed(rc, redrawn, undone=others) == LEFT_IN_PLACE[change], name
        assert rcs_words_missed(rc, redrawn, undone=()) == list(REDRAWN), name


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_with_claude_code_accounts_alone_every_figure_shown_is_rcs(
    name: str,
    machine: Path,  # noqa: F811
    work: ProjectInfo,  # noqa: F811
    script: Script,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """THE DIFFERENTIAL TEST (AC2's acceptance 1): rc c21edfec's figures, every one; on the
    surfaces #106 redrew, its recording, and rc's words once its layout is undone (#118)."""
    endpoint = _machine(SCENARIOS[name], work, monkeypatch)

    shown_now = _shown(work, endpoint, script, tmp_path)

    # rc's sidebar rows with the marks IC1 drew since (``tests.ic1_marks``): its figures and
    # words are compared, and its emoji were redrawn on purpose.
    # Kimi Code is offered since (:func:`with_kimi_code_offered`).
    recorded = as_drawn_now({**_recorded()[name], **_recorded(SHOWN_106)[name]})
    recorded = with_kimi_code_offered(recorded)
    assert sorted(shown_now) == sorted(recorded)
    for key, answer in shown_now.items():
        assert _as_compared(answer) == _as_compared(recorded[key]), key
    redrawn = {key: _as_compared(shown_now[key]) for key in REDRAWN}
    assert rcs_words_missed(as_drawn_now(_recorded()[name]), redrawn) == []


#: Where a Windows runner's test directory is (windows-py3.12, run 47182580166).
WINDOWS_TMP = PureWindowsPath(
    r"C:\rlx-tests\pytest-of-runneradmin\pytest-0\popen-gw2\test_with_claude_code_accounts0"
)


def _as_on_windows(line: str, *, in_json: bool) -> str:
    """``line`` of rc's recording as a Windows runner prints it, before it is masked: the test's
    directory as ``WINDOWS_TMP``, ``\\`` between a path's parts (``\\\\`` in a JSON string), and
    each stand-in program found with the suffix Windows gives it (``bin\\claude.CMD``)."""
    sep = "\\\\" if in_json else "\\"
    root = json.dumps(str(WINDOWS_TMP))[1:-1] if in_json else str(WINDOWS_TMP)

    def windows(path: re.Match[str]) -> str:
        start, _, rest = path.group(0).partition("/")
        parts = rest.split("/")
        if len(parts) == 2 and parts[0].endswith("bin"):  # bin/claude, codex-bin/codex
            parts[-1] += ".CMD"
        return (root if start == "<tmp>" else start) + sep + sep.join(parts)

    return _SHOWN_PATH.sub(windows, line)


def _windows_answers(recorded: dict[str, Any]) -> dict[str, Any]:
    """Each command's lines in ``recorded`` as Windows prints them, through the test's own
    ``_lines`` (masking, padding, clocks), as a run there gives them."""
    spelt = {}
    for key, answer in recorded.items():
        if isinstance(answer.get("answer"), dict) and "out" in answer["answer"]:
            text = "\n".join(
                _as_on_windows(line, in_json=key.startswith("--json"))
                for line in answer["answer"]["out"]
            )
            out = _lines(text, WINDOWS_TMP, real=str(WINDOWS_TMP))
            answer = {**answer, "answer": {**answer["answer"], "out": out}}
        spelt[key] = answer
    return spelt


def test_a_windows_runners_spelling_of_every_recorded_answer_is_rcs() -> None:
    """Windows prints rc's answers with its own path spelling (windows-py3.12, run 47182580166:
    ``<tmp>\\bin\\claude.CMD``, ``~\\.claude``, and the directory unmasked inside ``--json``):
    emulated here on every scenario's every command, each reads as rc's once spelt. The
    control: the emulation changed the three commands that print a path, in every scenario, so
    the spelling is what matched."""
    changed: dict[str, int] = {}
    for name, recorded in _recorded().items():
        on_windows = _windows_answers(recorded)
        for key, answer in recorded.items():
            if on_windows[key] != answer:
                changed[key] = changed.get(key, 0) + 1
            assert _as_compared(on_windows[key], "\\") == _as_compared(answer, "\\"), (name, key)
    assert changed == {
        "accounts list --usage": len(SCENARIOS),
        "--json accounts list --usage": len(SCENARIOS),
        "--json accounts usage --summary": len(SCENARIOS),
    }


@pytest.mark.parametrize(
    ("recorded", "shown"),
    [  # windows-py3.12's lines in run 47182580166, as its log prints them, beside rc's
        ("✓ Claude Code · <tmp>/bin/claude", "✓ Claude Code · <tmp>\\bin\\claude.CMD"),
        ("✓ Codex · <tmp>/codex-bin/codex", "✓ Codex · <tmp>\\codex-bin\\codex.CMD"),
        (
            "(<clock>)  15% · resets in 6d 1h (<clock> <clock>)  ~/.claude",
            "(<clock>)  15% · resets in 6d 1h (<clock> <clock>)  ~\\.claude",
        ),
        ("<tmp>/aisquare-home/accounts/claude/2", "<tmp>\\aisquare-home\\accounts\\claude\\2"),
    ],
)
def test_a_windows_runners_lines_read_as_rcs(recorded: str, shown: str) -> None:
    assert _as_compared(shown, "\\") == _as_compared(recorded, "\\")


@pytest.mark.parametrize(
    ("recorded", "shown"),
    [
        # A figure.
        ("~/.claude  15% · resets", "~\\.claude  16% · resets"),
        # A part of a path.
        ("<tmp>/aisquare-home/accounts/claude/2", "<tmp>\\aisquare-home\\accounts\\claude\\3"),
        # A path outside the test's directory and the home is compared as it is.
        ("C:/elsewhere/bin/claude", "C:\\elsewhere\\bin\\claude.CMD"),
        # A program suffix on a path spelt with ``/`` is not Windows's.
        ("<tmp>/bin/claude", "<tmp>/bin/claude.CMD"),
        # A suffix only Windows's program lookup adds: any other stays.
        ("<tmp>/bin/claude", "<tmp>\\bin\\claude.ps1"),
        # Only on the program, the last part: on a directory it is the directory's name.
        ("<tmp>/bin/claude", "<tmp>\\bin.CMD\\claude"),
        # Only at the end of the program's name: one inside it is the name's.
        ("<tmp>/notes.txt", "<tmp>\\notes.exe.txt"),
        # A backslash that is not between a path's parts.
        ("refreshed at most every 5 min", "refreshed at most every 5\\ min"),
        # Nor one after a ``~`` that ends a word: no path of the home's.
        ("backup~/x", "backup~\\x"),
    ],
)
def test_the_spelling_hides_no_other_difference(recorded: str, shown: str) -> None:
    assert _as_compared(shown, "\\") != _as_compared(recorded, "\\")


@pytest.mark.parametrize(
    ("recorded", "shown"),
    [  # tester-bell-core's product mutants of #778 at dd0334a6 (#7967), one line of each
        # S1: the directory column with Windows's separator after the home.
        ("(<clock>)  15% · resets  ~/.claude", "(<clock>)  15% · resets  ~\\.claude"),
        # S2: one stray backslash in a managed account's directory.
        ("<tmp>/aisquare-home/accounts/claude/2", "<tmp>/aisquare-home\\accounts/claude/2"),
        # S3: the program as Windows's lookup finds it.
        ("✓ Claude Code · <tmp>/bin/claude", "✓ Claude Code · <tmp>\\bin\\claude.CMD"),
    ],
)
def test_on_posix_a_windows_spelling_is_a_difference(recorded: str, shown: str) -> None:
    """Where rc was recorded, a path is compared as it is: one spelt with ``\\`` on macOS or
    Linux is a regression, and the differential fails on it. From a Windows runner the same
    line is its own spelling, and reads as rc's."""
    assert _as_compared(shown, "/") != _as_compared(recorded, "/")
    assert _as_compared(shown, "\\") == _as_compared(recorded, "\\")


# --------------------------------------------------------------------------- part two: shared


#: Number 2's two accounts, a Codex account and the Claude Code account 0.9.2 added in its number
#: after a rollback (#100's repro): each one's five hours and week, percent USED, and when its
#: week resets (half an hour past the hour, so a few seconds' run never turns "in 1d 2h" into
#: "in 1d 1h"). Codex's is the fuller account and its week resets first.
SESSION_USED = {CLAUDE: 50.0, CODEX: 80.0}
WEEK_USED = {CLAUDE: 30.0, CODEX: 60.0}
WEEK_RESETS = {
    CLAUDE: timedelta(days=3, hours=4, minutes=30),
    CODEX: timedelta(days=1, hours=2, minutes=30),
}
SESSION_RESETS = timedelta(hours=3, minutes=30)

#: The live agents on number 2: one Claude Code agent on Claude Code's account, two Codex agents
#: on Codex's.
AGENTS = (("coder-claude", CLAUDE), ("coder-codex", CODEX), ("tester-codex", CODEX))


@dataclass(frozen=True)
class Shared:
    claude: ClaudeAccount
    codex: ClaudeAccount
    now: datetime
    reads: list[list[tuple[str, int]]]
    """The accounts of each usage read, by agent and number."""


def _reading(agent: str, now: datetime) -> ClaudeUsage:
    return ClaudeUsage(
        available=True,
        fetched_at=now,
        windows=(
            UsageWindow(
                name=SESSION_WINDOW,
                minutes=300,
                used_percent=SESSION_USED[agent],
                resets_at=now + SESSION_RESETS,
            ),
            UsageWindow(
                name=WEEK_WINDOW,
                minutes=7 * 24 * 60,
                used_percent=WEEK_USED[agent],
                resets_at=now + WEEK_RESETS[agent],
            ),
        ),
    )


@pytest.fixture
def shared(
    machine: Path,  # noqa: F811
    work: ProjectInfo,  # noqa: F811
    ticking: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> Shared:
    """Codex's account 2 and Claude Code's account 2, each read as its own: a read answers one
    reading per NUMBER, the last account's in it, as ``cached_usage`` and ``read_usage`` do
    (AC1's ``_scripted``). And the live agents of :data:`AGENTS` on them."""
    codex = _codex()
    claude = _shared_with(codex)
    assert (codex.slot, claude.slot) == (2, 2)
    now = service._now()
    readings = {(agent, 2): _reading(agent, now) for agent in (CLAUDE, CODEX)}
    reads: list[list[tuple[str, int]]] = []

    def read(accounts: Iterable[ClaudeAccount], **_: Any) -> dict[int, ClaudeUsage]:
        listed = list(accounts)
        reads.append([(a.agent, a.slot) for a in listed])
        return {a.slot: readings[a.agent, a.slot] for a in listed if (a.agent, a.slot) in readings}

    monkeypatch.setattr(service, "cached_usage", read)
    monkeypatch.setattr(service, "read_usage", read)
    with store_session() as store:
        for n, (label, agent) in enumerate(AGENTS, 1):
            store.upsert_fleet_agent(
                FleetAgent(
                    id=f"agt_{n}",
                    project_id=work.id,
                    label=label,
                    role=label.split("-")[0],
                    pane_id=f"%{n}",
                    tmux_socket=PRIVATE_SOCKET,  # its pane may be on a Manager tab (NM1)
                    cwd=work.root,
                    account_slot=2,
                    agent=agent,
                    created_at=datetime.now(tz=UTC),
                )
            )
    return Shared(claude, codex, now, reads)


def _cli(*args: str) -> str:
    """What the command prints, in a terminal wide enough that no row folds."""
    result = CliRunner().invoke(cli_app, list(args), env={"COLUMNS": "1000"})
    assert result.exit_code == 0, result.output
    return result.stdout


def _cells(out: str, email: str) -> list[str]:
    """The cells of the one row signed in as ``email``."""
    (found,) = [each for each in out.splitlines() if email in each]
    return _PADDING.split(found.strip())


CLAUDE_EMAIL = "slot2@example.com"
CODEX_EMAIL = "codex2@example.com"


def _own(listed: Iterable[dict[str, Any]]) -> dict[tuple[str, int], tuple[float, float]]:
    """Each read account's five hours and week, percent USED, from a ``--json`` listing."""
    return {
        (each["account"]["agent"], each["account"]["slot"]): (
            each["usage"]["session_percent"],
            each["usage"]["week_percent"],
        )
        for each in listed
        if each["usage"] is not None and each["usage"]["session_percent"] is not None
    }


EACH_OWN = {(CLAUDE, 2): (50.0, 30.0), (CODEX, 2): (80.0, 60.0)}


def test_accounts_list_usage_shows_each_account_in_a_shared_number_its_own_reading(
    shared: Shared,
) -> None:
    """``accounts list --usage``: on rc c21edfec, number 2's one reading was every account 2's,
    and Claude Code's row read Codex's 80 % and 60 % (measured)."""
    out = _cli("accounts", "list", "--usage")
    claude, codex = " ".join(_cells(out, CLAUDE_EMAIL)), " ".join(_cells(out, CODEX_EMAIL))
    assert "50% · resets in 3h 30m" in claude and "30% · resets in 3d 4h" in claude, claude
    assert "80% · resets in 3h 30m" in codex and "60% · resets in 1d 2h" in codex, codex
    listed = json.loads(_cli("--json", "accounts", "list", "--usage"))["accounts"]
    assert _own(listed) == EACH_OWN
    assert _no_read_mixes_a_number(shared.reads), shared.reads


def test_accounts_usage_counts_and_names_each_account_in_a_shared_number_as_its_own(
    shared: Shared,
) -> None:
    """``accounts usage``: each row, the ``all`` row, the line under it, ``--summary`` and the
    status line's ``fleet.json``. On rc c21edfec every account 2 showed number 2's one reading
    (Claude Code's row read Codex's 80 % and 60 %, measured) and one agent count, the last
    agent's (Codex's 2), and the fleet counted one usable account 2."""
    service.statusline_dir().mkdir(parents=True, exist_ok=True)  # so `accounts usage` writes one
    out = _cli("accounts", "usage")

    claude, codex = _cells(out, CLAUDE_EMAIL), _cells(out, CODEX_EMAIL)
    # Each row's five hours, week, plan (#106: the page's column), live agents and fair share.
    assert (claude[-5].split(" · ")[0], claude[-4].split(" · ")[0], claude[-2:]) == (
        "50%",
        "30%",
        ["1", "1.0"],
    ), claude
    assert (codex[-5].split(" · ")[0], codex[-4].split(" · ")[0], codex[-2:]) == (
        "80%",
        "60%",
        ["2", "2.0"],
    ), codex
    (fleet,) = [each.strip() for each in out.splitlines() if each.startswith("all")]
    # The mean of the two five hours (50 and 80) and of the two weeks (30 and 60), and the
    # three agents.
    assert _PADDING.split(fleet) == ["all", "2 usable", "65%", "45%", "3"], fleet
    (said,) = [each for each in out.splitlines() if each.startswith("All 2 accounts:")]
    # Left: 50 % of Claude Code's and 20 % of Codex's; the weeks 0.7 and 0.4; Codex's resets first.
    # Two agents' accounts: named for neither (#106), where it said "Fleet:".
    assert said.startswith(
        "All 2 accounts: 35% left now · week: 1.1 of 2 accounts left · next weekly reset in 1d 2h ("
    ), said
    record = _fleet_record()
    assert record is not None
    assert (record["percent_left"], record["week_percent_left"], record["accounts"]) == (
        35.0,
        55.0,
        2,
    ), record

    summary = json.loads(_cli("--json", "accounts", "usage", "--summary"))
    assert _own(summary["accounts"]) == EACH_OWN
    assert (summary["summary"]["usable"], summary["summary"]["percent_left"]) == (2, 35.0)
    assert summary["summary"]["weeks_left"] == pytest.approx(1.1)
    assert _no_read_mixes_a_number(shared.reads), shared.reads


def test_the_accounts_page_shows_each_account_in_a_shared_number_its_own_figures_and_pace(
    shared: Shared,
    work: ProjectInfo,  # noqa: F811
    script: Script,
) -> None:
    """The page: each row 2 its own bars and its own pace, and the fleet line under them. Number
    2's history is Claude Code's (a Codex reading is never kept as a sample), 20 % half an hour
    ago: Claude Code's account is "≈ 50 min to the limit" and Codex's has no pace. On rc c21edfec
    both rows showed number 2's one reading and one pace (Claude Code's row read Codex's 80 %,
    measured), and the line counted one account."""
    with store_session() as store:
        store.add_usage_sample(
            UsageSample(
                slot=2,
                fetched_at=shared.now - timedelta(minutes=30),
                session_percent=20.0,
                session_resets_at=shared.now + SESSION_RESETS,
            )
        )
    script[work.id] = _live_rows()  # the fleet's rows as listed, never a tmux server

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        await settle(app)
        view = await open_accounts(pilot)
        await settle(app)
        keys = {each.status.account.agent: each.key for each in view.rows() if each.slot == 2}
        return {
            agent: (
                cells(view, key)["session"],  # type: ignore[arg-type]
                cells(view, key)["week"],  # type: ignore[arg-type]
                str(row(view, key).cell("session").tooltip or ""),  # type: ignore[arg-type]
            )
            for agent, key in keys.items()
        } | {"fleet": shown(view.query_one("#fleet-summary", Static))}

    seen = drive(go)

    claude_session, claude_week, claude_hover = seen[CLAUDE]
    codex_session, codex_week, codex_hover = seen[CODEX]
    assert "50%" in claude_session and "30%" in claude_week, seen
    assert "80%" in codex_session and "60%" in codex_week, seen
    assert "≈ 50 min to the limit" in claude_hover, claude_hover
    assert "to the limit" not in codex_hover, codex_hover
    assert seen["fleet"].startswith(
        "All 2 accounts: 35% left now · week: 1.1 of 2 accounts left · next weekly reset in 1d 2h ("
    ), seen["fleet"]
    assert seen["fleet"].endswith(f"({CODEX_EMAIL})"), seen["fleet"]  # named as its row is
    assert _no_read_mixes_a_number(shared.reads), shared.reads


def test_the_sidebar_and_the_info_line_show_each_agent_its_own_accounts_use_in_a_shared_number(
    shared: Shared,
    work: ProjectInfo,  # noqa: F811
    script: Script,
) -> None:
    """The sidebar's ``#2·NN%`` and the agent info line: one map over every agent's summaries.
    By number, on rc, Codex's summary (read after Claude Code's) wrote its 80 % over Claude Code's
    50 % in number 2, and the Claude Code agent read 80 %."""
    script[work.id] = _live_rows()

    async def go(pilot: Pilot[None]) -> tuple[dict[str, str], dict[str, str]]:
        app = fleet_app(pilot)
        await settle(app)  # the headroom read follows the first accounts frame
        rows = {
            each.status.agent.label: on_screen(each).strip()
            for each in card_for(app, work.id).query(AgentRow)
        }
        lines = {
            status.agent.label: info_line(status, None, app.shown_usage).plain
            for status in script[work.id]
        }
        return rows, lines

    rows, lines = drive(go)

    assert {label: shown_row.split()[-1] for label, shown_row in rows.items()} == {
        "coder-claude": "#2·50%",
        "coder-codex": "#2·80%",
        "tester-codex": "#2·80%",
    }, rows
    assert "· 50%" in lines["coder-claude"] and "80%" not in lines["coder-claude"], lines
    assert "· 80%" in lines["coder-codex"] and "· 80%" in lines["tester-codex"], lines
