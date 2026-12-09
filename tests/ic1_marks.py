"""What IC1 redrew: each emoji the app drew before it, and the app's own mark for it now.

A differential against a recording made before IC1 (rc's shown screens, ``fixtures/``) compares
figures and words; the marks IC1 changed on purpose are no regression. :func:`as_drawn_now`
spells such a recording's sidebar rows with today's marks (``cli.ui.icons``, the active set),
nothing else: a row's label keeps :data:`sidebar.LABEL_WIDTH` whatever its icon's width, so
every other cell of the row is as recorded.
"""

from __future__ import annotations

from typing import Any

from aisquare.cli.ui import icons

BEFORE_IC1: dict[str, str] = {
    "🧭": icons.ROLE_ICON["manager"],
    "🔨": icons.ROLE_ICON["coder"],
    "🧪": icons.ROLE_ICON["tester"],
    "👀": icons.ROLE_ICON["reviewer"],
    "🌐": icons.ROLE_ICON["ui-tester"],
    "🛡": icons.ROLE_ICON["validator"],
    "📡": icons.ROLE_ICON["remote"],
    "🤖": icons.CUSTOM_ROLE_ICON,
    "📁": icons.GROUP_ICON,
    "🗂": icons.PROJECT_ICON,
    "💤": icons.EXITED_ICON,
    "⏳": icons.LIMITED_ICON,
    "⏸": icons.PAUSED_ICON,
    "🚫": icons.NOT_MOVED_ICON,
}
"""Each mark that was an emoji in the sidebar's rows, and its mark now. ``👀`` here is the
reviewer's icon: only for a sidebar's rows, where no task's review status is drawn."""

EMOJI_VARIATION = "\ufe0f"


def as_drawn_now(value: Any) -> Any:
    """``value`` (a recorded answer: a string, or lists and dicts of them) with each of
    :data:`BEFORE_IC1`'s emoji, and its emoji variation selector, spelt as the app draws it:
    where the active set draws no such mark, the name alone, as ``icons.with_icon`` spells it."""
    if isinstance(value, str):
        for before, now in BEFORE_IC1.items():
            if not now:  # a set that draws no such mark (D's group and project): the name alone
                value = value.replace(f"{before}{EMOJI_VARIATION} ", "").replace(f"{before} ", "")
            value = value.replace(before + EMOJI_VARIATION, now).replace(before, now)
        return value
    if isinstance(value, list):
        return [as_drawn_now(item) for item in value]
    if isinstance(value, dict):
        return {key: as_drawn_now(item) for key, item in value.items()}
    return value
