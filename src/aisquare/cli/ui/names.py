"""What the app calls each role: the names the person picked (``[ui] names``, NT1).

The one place a shown role name comes from, as ``icons`` is for a mark. A widget reads it as it
draws, never at import, and one whose words are set once follows it (:func:`follow`), so a pick
shows at once. The themes and their names are ``core.role_names``'.

Plain on purpose, whatever the person picked: a warning, a stop, pause or delete question, Doctor
and an error, where a name of theirs could be unclear, and whatever a command prints. Such a line
says an agent's label, any other that points the person to one agent the name its row has
(:func:`shown_as`). ``board -w`` is a command: it never calls :func:`draw`, so its board reads the
plain names.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING
from weakref import WeakMethod, ref

from rich.cells import cell_len
from rich.text import Text

from aisquare.core.role_names import RoleNames, number_of

if TYPE_CHECKING:
    from textual.widget import Widget
    from textual.widgets import Button

    from aisquare.models import FleetAgent

_drawn = RoleNames()
_labels: frozenset[str] = frozenset()
"""The labels of the agents there are, as the app last read them."""


def draw(names: RoleNames) -> bool:
    """Call the roles by ``names`` from now on; whether that changed a name."""
    global _drawn
    if names.names == _drawn.names:
        return False
    _drawn = names.among(_labels)
    return True


def agents_are(labels: Iterable[str]) -> bool:
    """The agents there are now, by their labels; whether a row says another name for it: one that
    is called by its role keeps its label while another agent is called what the role is."""
    global _drawn, _labels
    _labels = frozenset(labels)
    before, _drawn = _drawn, _drawn.among(_labels)
    return before is not _drawn


def drawn() -> RoleNames:
    """The names shown now, for a paint's cache key: a pick paints again."""
    return _drawn


def called(role: str) -> str:
    """``role`` as a title, a tab or a button: ``Manager``."""
    return _drawn.called(role)


def alone(role: str) -> str:
    """``role`` on the row of the one agent a project has of it: ``Bossman``."""
    return _drawn.alone(role)


def said(role: str) -> str:
    """``role`` in a sentence or a row: ``manager``."""
    return _drawn.said(role)


def a(role: str) -> str:
    """``role`` in a sentence, with its article: ``a manager``."""
    return _drawn.a(role)


def the(role: str) -> str:
    """``role`` on a button that says *the*: ``the manager``, and a picked name alone, as the
    name it is: *Open Big Sis*."""
    return _drawn.said(role) if _drawn.names.get(role) else f"the {role}"


def beside(role: str, plain: str | None = None) -> str:
    """``role``'s name and the role, where a pick or a setting is by role: ``Kid (coder)``; with
    its plain name, ``plain`` (else the role) alone."""
    return _drawn.beside(role) if _drawn.names.get(role) else plain or role


def labelled(label: str, role: str) -> str:
    """An agent's ``label`` as a row shows it: its own, or the role's name where rlx gave the label
    (*Big Sis* the first manager, *Kid 1* ``coder-1``) and no agent is called that."""
    return _drawn.labelled(label, role)


def shown_as(agent: FleetAgent) -> str:
    """``agent`` in a line that points the person to it: the name its row has."""
    return _drawn.labelled(agent.label, agent.role)


def cut(name: str, cells: int) -> str:
    """``name`` as a row says it, in ``cells``: a name longer than that gives way and its number
    stays, *Button Ma… 1*, for two agents of a role differ in nothing else. Any other is cut at
    its end, as ever."""
    number = number_of(name)
    if not number or cell_len(name) <= cells:
        return _shortened(name, cells)
    left = cells - len(number)
    if left > 2:  # a letter, the ellipsis and the space
        return f"{_shortened(name.removesuffix(f' {number}'), left - 1)} {number}"
    if left > 0:
        return f"{_shortened(name, left)}{number}"
    return f"…{number[1 - cells :]}" if left < 0 < cells - 1 else number[-cells:]


def _shortened(name: str, cells: int) -> str:
    line = Text(name)
    line.truncate(cells, overflow="ellipsis")
    return line.plain


def reword(words: str, *buttons: Button) -> None:
    """``words`` on ``buttons``, laid out again where they changed: a label alone only repaints."""
    for button in buttons:
        if str(button.label) != words:
            button.label = words
            button.refresh(layout=True)


def follow(widget: Widget, paint: Callable[[], object]) -> None:
    """Run ``paint``, a method of ``widget``'s, whenever the names change, while it is mounted.
    They change by the theme's signal, as the marks do (``FleetApp.icons_switched``); a theme or a
    set of marks alone runs nothing here: a tab given its own label again draws its underline anew.

    It holds neither: Textual lets go of a subscriber that was removed only when the signal is next
    sent, so an agent's page, and all its pane had drawn, stayed until the next theme (#43)."""
    seen = drawn()
    follower, painting = ref(widget), WeakMethod(paint)

    def changed() -> None:
        nonlocal seen
        repaint = painting()
        if repaint is not None and seen is not drawn():
            seen = drawn()
            repaint()

    def sent(_theme: object) -> None:
        # In the widget's own turn, as Textual does for one it holds.
        if (mounted := follower()) is not None:
            mounted.call_next(changed)

    widget.app.theme_changed_signal.subscribe(widget, sent, immediate=True)
