"""opencode's screen, read: its empty prompt, a turn running, its panels and its lists.

Seen on 2.7.0 under tmux at 120x40, 80x24 and 200x50, every screen in ``tests/fixtures/
agent_screens/opencode.json`` (``tests/capture_opencode.py`` records them). rlx types nothing into
an opencode window: a message goes through its door (:mod:`opencode_door`). The screen says what
no event does, and whether ``/exit`` lands as one.

- **Its input box** is a run of rows behind one ``┃``, closed by ``╹▀▀▀`` as wide as the box: a
  blank row, the draft, a blank row and the agent with its model (``Build · …``). Empty it is
  blank, on the home screen ``Ask anything… "…"``. After ``!`` its last row is ``Shell``: a line
  there runs as a command. A ``/`` or ``@`` draft has its list right above, closed by a second
  ``┃``. From 121 columns or so a sidebar stands right of all this, on the same rows.
- **A turn running** keeps the box, and the row under it says ``⬝⬝■■■■⬝⬝ esc interrupt``.
- **A panel** takes the box's place: a permission (``△ Permission required``, what for, ``Allow
  once   Always allow   Reject``) and a question (its words, ``1. …``), its keys on its last row.
- **A list** (its commands, models, sessions, agents) floats over the middle, its title and
  ``esc`` on one row, the box still drawn below. The person opens these, but for ``Connect an
  integration``, which opencode puts up at a prompt with no provider signed in.

No question before its start has been seen, so none has a mark.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import NamedTuple

from aisquare.core.agent_adapters.types import AgentScreen

CONNECT = "Connect an integration"
SHELL_MODE = "its shell mode, where a line runs as a command"

_BOX_END = re.compile(r"^( *)╹(▀{8,})(?: |$)")
_PLACEHOLDER = "Ask anything…"
_NO_PROVIDER = "No provider selected"
_BUSY = re.compile(r"^ *[⬝■]{4,} esc (?:again to )?interrupt\b")
_KEYS = re.compile(r"\b(?:enter|esc) [a-z]{3,}")
_CHOICES = re.compile(r"^(?:1\. |Allow once\b|Confirm\b)")
_GAP = re.compile(r" {8,}")
"""What parts a panel's own text from the sidebar's, or from its keys."""
_CLOSES = re.compile(r" {4,}esc(?= {3}|$)")


class _Box(NamedTuple):
    draft: str
    runs: str
    """Its last row: the agent and its model, or ``Shell``."""
    under: str


def _lines(rows: Sequence[str]) -> list[str]:
    lines = [row.rstrip() for row in rows]
    while lines and not lines[-1]:
        lines.pop()
    return lines


def _panel(lines: Sequence[str]) -> list[str] | None:
    """The text rows of the panel at the bottom of the screen, its keys left out; ``None`` with
    none there."""
    rows: list[str] = []
    keys = False
    for line in reversed(lines):
        if not line.lstrip().startswith("┃"):
            break
        text = line.lstrip()[1:]
        said = _GAP.split(text, maxsplit=1)[0].strip()
        if not said:
            continue
        if not rows and not keys:
            if not _KEYS.search(text):
                return None
            keys = True
            if _KEYS.search(said):
                continue  # nothing on that row but its keys
        rows.insert(0, said)
    return rows if keys else None


def _box(lines: Sequence[str]) -> _Box | None:
    """Its input box, ``None`` where a panel has its place or a list covers its edge."""
    if _panel(lines) is not None:
        return None
    ends = ((at, _BOX_END.match(lines[at])) for at in range(len(lines) - 1, -1, -1))
    last, edge = next(((at, found) for at, found in ends if found), (0, None))
    if edge is None:
        return None
    left, right = len(edge.group(1)), edge.span(2)[1]
    inside: list[str] = []
    for line in reversed(lines[:last]):
        text = line[left:right].rstrip()
        if not text.startswith("┃") or (len(text) > 1 and text.endswith("┃")):
            break  # above it, or the list of a / or @ draft
        inside.insert(0, text[1:].strip())
    if not inside:
        return None
    draft = " ".join(row for row in inside[:-1] if row)
    under = lines[last + 1] if last + 1 < len(lines) else ""
    return _Box("" if draft.startswith(_PLACEHOLDER) else draft, inside[-1], under)


def _list_title(lines: Sequence[str]) -> str | None:
    """The title of the list drawn over the screen: on a row with ``esc`` at its end, inside the
    window's edges, with nothing right above or below it."""
    for at, line in enumerate(lines):
        for close in _CLOSES.finditer(line):
            title = re.split(r" {3,}|┃", line[: close.start()])[-1].strip()
            start = close.start() - len(title)
            around = [lines[near] for near in (at - 1, at + 1) if 0 <= near < len(lines)]
            if (
                title
                and start >= 10
                and not any(row[start : close.span()[1]].strip() for row in around)
            ):
                return title
    return None


def dialog_on_screen(rows: Sequence[str]) -> str | None:
    lines = _lines(rows)
    said = _panel(lines)
    if said is None:
        return CONNECT if _list_title(lines) == CONNECT else None
    choices = next((at for at, row in enumerate(said) if _CHOICES.match(row)), len(said))
    words = said[:choices]
    if len(words) > 1 and words[0] == "Questions":
        words = words[1:]
    return " ".join(" ".join(words).removeprefix("△ ").split())


def idle_on_screen(rows: Sequence[str]) -> bool:
    """Its empty prompt, a turn running at it or not. Without a provider a prompt goes nowhere."""
    lines = _lines(rows)
    box = _box(lines)
    if box is None or box.draft or box.runs == "Shell" or _NO_PROVIDER in box.runs:
        return False
    return _list_title(lines) is None


def working_on_screen(rows: Sequence[str]) -> bool:
    box = _box(_lines(rows))
    return box is not None and _BUSY.match(box.under) is not None


def prompt_on_screen(rows: Sequence[str]) -> bool:
    lines = _lines(rows)
    return _box(lines) is not None and _list_title(lines) is None


def composer_on_screen(rows: Sequence[str]) -> str | None:
    box = _box(_lines(rows))
    return box.draft if box is not None else None


def picker_on_screen(rows: Sequence[str]) -> bool:
    return _list_title(_lines(rows)) not in (None, CONNECT)


def unhooked_dialog(rows: Sequence[str]) -> str | None:
    """opencode wants a provider signed in: no event says so, and the agent waits there."""
    return CONNECT if _list_title(_lines(rows)) == CONNECT else None


def modal_on_screen(rows: Sequence[str]) -> str | None:
    lines = _lines(rows)
    asked = dialog_on_screen(lines)
    if asked is not None:
        return asked or "a dialog of its own"
    title = _list_title(lines)
    if title is not None:
        return f"a list of its own ({title})"
    box = _box(lines)
    return SHELL_MODE if box is not None and box.runs == "Shell" else None


SCREEN: AgentScreen | None = AgentScreen(
    idle_on_screen=idle_on_screen,
    working_on_screen=working_on_screen,
    dialog_on_screen=dialog_on_screen,
    prompt_on_screen=prompt_on_screen,
    modal_on_screen=modal_on_screen,
    unhooked_dialog=unhooked_dialog,
    picker_on_screen=picker_on_screen,
    composer_on_screen=composer_on_screen,
)
