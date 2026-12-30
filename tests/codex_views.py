"""Codex's own views as its layout code draws them, at any pane size: its approval views, its
pickers (``Switch to …?``, ``Implement this plan?``) and its question view.

The recorded screens (``fixtures/agent_screens/codex.json``) and Codex's snapshots are a few
sizes each. What a narrow or short pane does to a view (its options' rows and its key hint
wrapped, its header clipped, its options scrolled) is arithmetic in Codex's source, ported here
so that a test can sweep every size. From ``codex-rs/tui/src/bottom_pane`` at
``rust-v0.177.4`` (0.162.1's lays the same out the same way): ``list_selection_view.rs``
(``render``), ``selection_picker_layout.rs`` (``picker_areas``), ``selection_popup_common.rs``
(``compute_desc_col``, ``adjust_start_for_wrapped_selection_visibility``),
``selection_row_links.rs`` (``wrap_row_lines``), ``request_user_input/layout.rs`` and
``request_user_input/render.rs``. ``tests/test_codex_views.py`` holds the port to Codex's own
snapshots.
"""

from __future__ import annotations

import textwrap
from collections.abc import Sequence
from dataclasses import dataclass

CHEVRON = "\u203a"
ELLIPSIS = "\u2026"
APPROVAL_HINT = "Press enter to confirm or esc to cancel"
PICKER_HINT = "enter select \u00b7 esc back"


@dataclass(frozen=True)
class Option:
    """One option of a view: its label, the key it draws after it, its description."""

    label: str
    key: str | None = None
    description: str | None = None


def wrap(text: str, width: int, *, rest: int = 0) -> list[str]:
    """``text`` wrapped at ``width``, the rows after the first indented ``rest``."""
    return textwrap.wrap(
        text,
        max(width, 1),
        subsequent_indent=" " * min(rest, max(width - 1, 0)),
        break_on_hyphens=False,
    ) or [""]


def _indented(text: str, width: int) -> list[str]:
    """A header row wrapped at ``width`` with its own leading spaces kept (Codex wraps a header
    untrimmed)."""
    body = text.lstrip(" ")
    lead = " " * min(len(text) - len(body), max(width - 1, 0))
    if not body:
        return [""]
    return textwrap.wrap(body, width, initial_indent=lead, break_on_hyphens=False) or [""]


# --- the list every approval view and picker is (list_selection_view.rs) -----------------------


def _desc_col(options: Sequence[Option], width: int, *, hide_under: int | None) -> int:
    """Where the descriptions start (``compute_desc_col``): two past the widest label, at most
    70% across; ``0`` for none, where the picker hides a column narrower than
    ``hide_under``."""
    if width <= 1 or not any(option.description for option in options):
        return 0
    widest = max(len(f"{CHEVRON} {n}. {o.label}") for n, o in enumerate(options, 1))
    column = min(widest + 2, min(width - 1, max(width * 70 // 100, 1)))
    if hide_under is not None and width - column < hide_under:
        return 0
    return column


def _option_rows(option: Option, number: int, chosen: bool, width: int, column: int) -> list[str]:
    """An option's rows in the list (``wrap_standard_row``): its label cut to its column where a
    description follows, wrapped under itself, or under its description."""
    prefix = f"{CHEVRON if chosen else ' '} {number}. "
    label = option.label
    described = column > 0 and option.description is not None
    if described:
        room = max(column - 2 - len(prefix), 0)
        label = label if len(label) <= room else label[:room] + ELLIPSIS
    line = prefix + label + (f" ({option.key})" if option.key else "")
    if described:
        line = line.ljust(column) + (option.description or "")
    rows = textwrap.wrap(
        line[2:],
        max(width, 1),
        initial_indent=line[:2],
        subsequent_indent=" " * min(column if described else len(prefix), max(width - 1, 0)),
        break_on_hyphens=False,
        drop_whitespace=True,
    )
    return rows or [line[:width]]


def _window(heights: Sequence[int], chosen: int, height: int) -> int:
    """The first option shown (``adjust_start_for_wrapped_selection_visibility``): as few off the
    top as keep the chosen one on screen."""
    start = 0
    most = max(height, 1)
    if chosen > start + most - 1:
        start = chosen + 1 - most
    while start < chosen:
        used = 0
        for at in range(start, len(heights)):
            if used and used + heights[at] > height:
                break
            if at == chosen:
                return start
            used += heights[at]
            if used >= height:
                break
        start += 1
    return start


def list_view(
    title: str,
    header: Sequence[str],
    options: Sequence[Option],
    *,
    chosen: int,
    width: int,
    height: int | None = None,
    hint: str = APPROVAL_HINT,
    hide_under: int | None = 24,
    view_all: bool = True,
    subtitle: bool = False,
) -> list[str]:
    """A list view ``width`` columns wide and at most ``height`` rows tall (its full height for
    ``None``): ``title``, a blank row (none before a ``subtitle``) and ``header`` over
    ``options``, ``chosen`` (from 0) highlighted, ``hint`` under them. The header is clipped
    behind ``[… N lines]`` where it does not fit."""
    inner = max(width - 4, 1)
    head = wrap(title, inner)
    if header:
        rows = [row for line in header for row in _indented(line, inner)]
        head = [*head, *([] if subtitle else [""]), *rows]
    column = _desc_col(options, width, hide_under=hide_under)
    drawn = [_option_rows(o, n, n - 1 == chosen, width, column) for n, o in enumerate(options, 1)]
    rows_height = sum(map(len, drawn))
    hints = wrap(hint, max(width - 2, 1))
    gap = 1 if head else 0  # `header_gap`
    full = len(head) + rows_height + 2 + gap + 1 + len(hints)
    area = full if height is None else min(full, height)
    # `render`: the hints yield before the title and one option; a blank row on top.
    footer = min(len(hints), max(area - (1 + min(len(head), 1) + 1), 0))
    content = area - footer
    top = 1 if content > 2 else 0
    content -= top
    # `picker_areas`, with no tabs, search or side panel.
    least_rows = min(rows_height, 3)
    least_header = 1 if head and content > (1 if rows_height else 0) else 0
    head_height = max(min(len(head), max(content - least_rows, 0)), least_header)
    left = max(content - head_height, 0)
    marks = 1 if left >= least_rows + 2 else 0
    left -= marks * 2
    gap = min(gap, max(left - min(least_rows, left), 0)) if head_height else 0
    list_height = min(rows_height, max(left - gap, 0))
    if head_height < len(head):
        clip = f"[{ELLIPSIS} {len(head)} lines]" + (" ^a view all" if view_all else "")
        head = [*head[: head_height - 1], clip] if head_height else []
    start = _window([len(rows) for rows in drawn], chosen, list_height)
    shown = [row for rows in drawn[start:] for row in rows]
    below = len(shown) > list_height
    screen = [""] * top
    screen += [f"  {row}".rstrip() for row in head]
    screen += [""] * gap
    screen += ["\u2191" if start > 0 else ""] * marks
    screen += shown[:list_height]
    screen += ["\u2193" if below else ""] * marks
    screen += [f"  {row}" for row in hints[:footer]]
    return [row[:width].rstrip() for row in screen]


# --- the question view (request_user_input) -----------------------------------------------------


def _question_option(
    option: Option, number: int, chosen: bool, width: int, column: int
) -> list[str]:
    """An option's rows in the question view (``wrap_two_column_row``): its label wrapped in its
    own column, its description in the one beside it."""
    prefix = f"{CHEVRON if chosen else ' '} {number}. "
    column = min(max(column, 1), max(width - 1, 1))
    left = max(column - 2, 1)
    names = textwrap.wrap(
        option.label,
        left,
        initial_indent=prefix[:left],
        subsequent_indent=" " * min(len(prefix), left - 1),
        break_on_hyphens=False,
    ) or [prefix.rstrip()]
    described = wrap(option.description or "", max(width - column, 1))
    rows = []
    for at in range(max(len(names), len(described))):
        name = names[at] if at < len(names) else ""
        words = described[at] if at < len(described) else ""
        gap = column if not name else max(column - len(name), 2)
        rows.append((name + " " * gap + words if words else name).rstrip())
    return rows


def _tips(tips: Sequence[str], width: int) -> list[str]:
    """The key hints packed into rows, none split (``wrap_hint_rows``), one wider than the pane
    cut at a word with an ellipsis."""
    rows: list[str] = []
    for tip in tips:
        if rows and len(rows[-1]) + 3 + len(tip) <= width:
            rows[-1] += f" | {tip}"
        else:
            rows.append(tip)
    cut = []
    for row in rows:
        if len(row) > width:
            kept = row[: max(width - 1, 0)]
            row = (kept.rpartition(" ")[0] or kept) + ELLIPSIS
        cut.append(row)
    return cut


def question_view(
    question: str,
    options: Sequence[Option],
    *,
    chosen: int,
    width: int,
    height: int | None = None,
    at: int = 1,
    of: int = 1,
    notes: str | None = None,
) -> list[str]:
    """Codex's question view (``request_user_input``), question ``at`` of ``of``, ``options``
    with ``chosen`` (from 0) highlighted, its notes input open and holding ``notes`` when given
    (``""`` shows its placeholder). No ``options``: the freeform question, its input alone."""
    inner = max(width - 4, 1)
    words = wrap(question, inner)
    free = not options
    typing = free or notes is not None
    column = _desc_col(options, inner, hide_under=None)
    drawn = [
        _question_option(o, n, n - 1 == chosen, inner, column) for n, o in enumerate(options, 1)
    ]
    rows_height = sum(map(len, drawn))
    tips = [] if free else ["tab or esc to clear notes" if typing else "tab to add notes"]
    tips.append("enter to submit all" if at == of > 1 else "enter to submit answer")
    if of > 1:
        if free:
            tips.append("ctrl + p / ctrl + n change question")
        elif not typing:
            tips.append("\u2190/\u2192 to navigate questions")
    if free or not typing:
        tips.append("esc to interrupt")
    footer = len(_tips(tips, inner))
    note = 3 if typing else 0
    spacers = 0 if free else 1 if typing else 2
    full = max(len(words) + rows_height + spacers + note + footer + 1 + 2, 8)
    area = max((full if height is None else min(full, height)) - 2, 0)
    if free:  # `layout_without_options`
        words = words[:area]
        left = area - len(words)
        note = min(note, left)
        left -= note
        foot = min(footer, left)
        left -= foot
        progress = min(left, 1)
        note += left - progress
        gap = after = list_height = 0
    else:  # `layout_with_options_normal`
        words = words[: max(area - 1, 0)]
        most = max(area - len(words), 0)
        least = min(most, 1)
        list_height = max(min(rows_height, most), least)
        left = area - len(words) - list_height
        extra = footer + 1 + (1 if typing else 2)
        if left < extra:
            give = min(extra - left, list_height - least)
            list_height -= give
            left += give
        progress = min(left, 1)
        left -= progress
        after = gap = 0
        if not typing:
            after = 1 if left > footer else 0
            left -= after
            foot = min(footer, left)
            left -= foot
            gap = min(left, 1)
            left -= gap
            list_height += min(left, rows_height - list_height)
        else:
            foot = min(footer, left)
            left -= foot
            gap = min(left, 1)
            left -= gap
            note = min(note, left)
            note += left - note
    if rows_height > list_height and not free:
        tips = [f"option {chosen + 1}/{len(options)}", *tips]
    start = _window([len(rows) for rows in drawn], chosen, list_height)
    shown = [row for rows in drawn[start:] for row in rows][:list_height]
    placeholder = "Type your answer (optional)" if free else "Add notes"
    typed = wrap(notes or placeholder, max(inner - 3, 1))
    composer = ["", f"{CHEVRON} {typed[0]}", *(f"  {row}" for row in typed[1:])]
    screen = [f"Question {at}/{of} ({of} unanswered)"] * progress
    screen += [*words, *[""] * gap, *[""] * (list_height - len(shown)), *shown, *[""] * after]
    if typing:
        screen += [*composer[:note], *[""] * (note - len(composer))]
    screen += _tips(tips, inner)[:foot]
    return ["", *(f"  {row[:inner]}".rstrip() for row in screen), ""]


def confirm_view(
    *, unanswered: int, chosen: int, width: int, height: int | None = None
) -> list[str]:
    """The question view's own ``Submit with unanswered questions?``
    (``render_unanswered_confirmation``)."""
    inner = max(width - 4, 1)
    counted = f"{unanswered} unanswered question{'' if unanswered == 1 else 's'}"
    options = [
        Option("Proceed", description=f"Submit with {counted}"),
        Option("Go back", description="Return to the first unanswered question"),
    ]
    head = [*wrap("Submit with unanswered questions?", inner), *wrap(counted, inner)]
    column = _desc_col(options, inner, hide_under=None)
    drawn = [_option_rows(o, n, n - 1 == chosen, inner, column) for n, o in enumerate(options, 1)]
    hints = wrap("Press enter to confirm or esc to go back", inner)
    full = max(len(head) + 1 + sum(map(len, drawn)) + 1 + len(hints) + 2, 8)
    area = max((full if height is None else min(full, height)) - 2, 0)
    left = max(area - len(head) - 1, 0)
    before = 1 if left > len(hints) else 0
    list_height = max(left - len(hints) - before, 0)
    start = _window([len(rows) for rows in drawn], chosen, list_height)
    shown = [row for rows in drawn[start:] for row in rows][:list_height]
    screen = [*head, "", *shown, *[""] * (list_height - len(shown)), *[""] * before, *hints][:area]
    return ["", *(f"  {row}".rstrip() for row in screen), ""]
