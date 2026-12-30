"""What a person calls each role: the themes of names, and the one line an agent reads of it.

A name here is dressing. The app shows it to the person at it (``cli.ui.names``), and an agent is
told in one line what its person may call it (:func:`agent_line`). Nothing else reads it: role ids,
labels, commands and what they print, the board, tasks, notes, briefs, files and logs say the role
(``manager``, ``coder``) whatever the person picked.

The table is :data:`THEMES`: a row a theme, a column a role. A theme that changes, or a new one,
changes there alone.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final, NamedTuple

ROLES: Final = ("captain", "bossman", "manager", "coder", "tester", "reviewer")
"""The roles with a name of their own in every theme, who leads whom first. Any other role, a
custom one among them, is called what it is."""

LEADS: Final = frozenset({"captain", "bossman", "manager"})
"""The roles that speak with their person about the others, so are told the others' names too."""


class Theme(NamedTuple):
    """A set of names, one for each of :data:`ROLES` in its order."""

    title: str
    """What App settings ▸ Display calls it."""
    names: tuple[str, str, str, str, str, str]


PLAIN: Final = "plain"
"""The default, and what an unknown or missing ``[ui] names`` reads as."""
OWN: Final = "own"
"""The person's own names (``[ui.own_names]``), a role left empty keeping its plain one."""
OWN_TITLE: Final = "Your own"

THEMES: Final[Mapping[str, Theme]] = {
    PLAIN: Theme("Plain", ("Captain", "Bossman", "Manager", "Coder", "Tester", "Reviewer")),
    "corporate": Theme(
        "Corporate", ("CEO", "Senior Manager", "Manager", "Engineer", "QA", "Auditor")
    ),
    "family": Theme("Family", ("Grandma", "Mom", "Big Sis", "Kid", "Baby", "Auntie")),
    "rides": Theme("Rides", ("Plane", "Bus", "Car", "Bike", "Crash Dummy", "Traffic Cop")),
    "game": Theme(
        "Video game", ("Final Boss", "Boss", "Mini-Boss", "Player", "Button Masher", "Judge")
    ),
    "school": Theme(
        "School",
        ("Principal", "Vice Principal", "Teacher", "Student", "Class Clown", "Examiner"),
    ),
    "space": Theme("Space", ("Galaxy", "Sun", "Planet", "Moon", "Meteor", "Telescope")),
    "sizes": Theme("Sizes", ("XXL", "XL", "L", "M", "S", "XS")),
}
"""Every theme of names, in the order App settings ▸ Display lists them; *Your own* comes after.
No real person's name, nor a character's: those a person types themself."""

CHOICES: Final = (*THEMES, OWN)
"""``[ui] names``' values."""

PLAIN_NAMES: Final[Mapping[str, str]] = dict(zip(ROLES, THEMES[PLAIN].names, strict=True))

LONGEST: Final = 20
"""The most characters, and cells, of a name a person types."""
MARKS: Final = "-'.&"
"""The marks a name may have, beside letters, digits and spaces."""


def theme_of(value: object) -> str:
    """``[ui] names`` as one of :data:`CHOICES`: anything else, a typo or a later release's
    theme, is :data:`PLAIN`, with no error."""
    return value if isinstance(value, str) and value in CHOICES else PLAIN


def _too_long(name: str) -> bool:
    """Whether ``name`` is over :data:`LONGEST`, in characters or in the cells it takes (a wide
    letter's two). Counted here: every hook loads this module, and ``rich`` with it for a width."""
    wide = sum(unicodedata.east_asian_width(char) in "WF" for char in name)
    return len(name) + wide > LONGEST


def clean(value: object) -> str:
    """``value`` as a name: one line of letters, digits, single spaces and :data:`MARKS`, at most
    :data:`LONGEST`; ``""`` for one that has no letter or digit. The one place a name a person
    typed is cleaned, for the screen and for an agent's instructions alike."""
    if not isinstance(value, str):
        return ""
    kept: list[str] = []
    for char in unicodedata.normalize("NFC", value.replace("\u2019", "'")):
        if char.isspace():
            char = " "
        elif unicodedata.category(char)[0] == "M":  # a vowel sign: part of the letter before it
            if not kept or not kept[-1][0].isalpha():
                continue
        elif not (char.isalnum() or char in MARKS):
            continue
        kept.append(char)
    words = " ".join("".join(kept).split()).lstrip(MARKS + " ")
    while _too_long(words):
        words = words[:-1]
    words = words.rstrip()
    return words if any(char.isalnum() for char in words) else ""


def _same(one: str, other: str) -> bool:
    return one.casefold() == other.casefold()


def refused(typed: Mapping[str, str]) -> tuple[str, str] | None:
    """What is wrong with the names a person typed, role by role: the role it is about and the
    words to say it in; ``None`` where they can be kept as typed."""
    names = {role: " ".join(typed.get(role, "").split()) for role in ROLES}
    for role, name in names.items():
        if not name:
            continue
        if _too_long(name):
            return role, f"{PLAIN_NAMES[role]}: at most {LONGEST} characters."
        if clean(name) != unicodedata.normalize("NFC", name.replace("\u2019", "'")):
            return role, f"{PLAIN_NAMES[role]}: letters, digits, spaces and {' '.join(MARKS)} only."
        for other in ROLES:
            if other == role:
                continue
            if _same(name, PLAIN_NAMES[other]):
                return role, f"{name} is what the {PLAIN_NAMES[other].lower()} is called."
            if _same(name, names[other]):
                pair = f"{PLAIN_NAMES[role]} and {PLAIN_NAMES[other]}"
                return other, f"{pair} cannot both be {name}."
    return None


def _own(typed: Mapping[str, str]) -> dict[str, str]:
    """The names of ``typed`` that hold, cleaned: a name another role has, by the person's pick or
    as its plain one, is left out, and that role keeps its plain name."""
    held: dict[str, str] = {}
    for role in ROLES:
        name = clean(typed.get(role, ""))
        others = [PLAIN_NAMES[other] for other in ROLES if other != role]
        if name and not any(_same(name, taken) for taken in (*others, *held.values())):
            held[role] = name
    return held


@dataclass(frozen=True)
class RoleNames:
    """What the roles are called: ``theme``, and each role's name in it. None in Plain, and in the
    person's own names a role they left empty has none: it keeps its plain name."""

    theme: str = PLAIN
    names: Mapping[str, str] = field(default_factory=dict)

    def called(self, role: str) -> str:
        """``role``'s name as a title: a tab, a button. ``Manager``, or ``Big Sis``."""
        return self.names.get(role) or PLAIN_NAMES.get(role, role)

    def said(self, role: str) -> str:
        """``role``'s name in a sentence or a row: ``manager``, or ``Big Sis``."""
        return self.names.get(role) or role

    def a(self, role: str) -> str:
        """:meth:`said` with its article: ``a manager``, ``an Auditor``, ``an XL``."""
        name = self.said(role)
        first = name.split()[0]
        spelt = first.isupper() and (len(first) == 1 or not any(c in "AEIOU" for c in first))
        vowel = name[0] in "AEFHILMNORSX" if spelt else name[0].lower() in "aeiou"
        return f"{'an' if vowel else 'a'} {name}"

    def many(self, *roles: str) -> str:
        """More than one of each of ``roles``: ``coders, testers and reviewers``, or ``Kid, Baby and
        Auntie agents``, as a name a person picked has no plural rlx could know."""
        named = [self.names.get(role) for role in roles]
        if all(named):
            return f"{listed([name for name in named if name])} agents"
        return listed(
            [
                f"{name} agents" if name else f"{role}s"
                for role, name in zip(roles, named, strict=True)
            ]
        )

    def beside(self, role: str) -> str:
        """``role``'s name with the role beside it, where a pick or a setting is by role: ``Kid
        (coder)``; the role alone where it has its plain name."""
        name = self.names.get(role)
        if not name:
            return role
        return name if name.casefold() == role else f"{name} ({role})"

    def labelled(self, label: str, role: str) -> str:
        """``label``, an agent's, as the person reads it: where it is only its role's id, as the
        first manager's and the captain's are, the role's name. Any other is the agent's own."""
        return self.said(role) if label == role else label


def listed(words: Sequence[str]) -> str:
    """``one, two and three``."""
    return f"{', '.join(words[:-1])} and {words[-1]}" if len(words) > 1 else "".join(words)


def names_of(theme: object, own: Mapping[str, str] | None = None) -> RoleNames:
    """The names of ``theme`` (``[ui] names``), ``own`` being ``[ui.own_names]``."""
    known = theme_of(theme)
    if known == PLAIN:
        return RoleNames()
    if known != OWN:
        # Corporate's Manager too, though it is the plain name: a title beside CEO and QA.
        return RoleNames(known, dict(zip(ROLES, THEMES[known].names, strict=True)))
    typed = _own(own or {})
    return RoleNames(OWN, {role: said for role, said in typed.items() if said != PLAIN_NAMES[role]})


# --- what an agent reads of it ------------------------------------------------------------

_ONLY_A_NAME: Final = (
    "Nothing else changes: not how you work, nor the tone of your files, commits, notes or reports."
)

BACK_TO_PLAIN: Final = (
    "The person you work for uses the plain role names again, yours too. Nothing else changes."
)
"""What an agent that was told a name reads once, after the person went back to the plain ones."""

_ANOTHER: Final[Mapping[str, str]] = {
    "captain": "the captain",
    "bossman": "bossman",
    "manager": "a manager",
    "coder": "a coder",
    "tester": "a tester",
    "reviewer": "a reviewer",
}


def agent_line(role: str, names: RoleNames) -> str:
    """The one line an agent of ``role`` is told of ``names``, or ``""`` where there is nothing to
    tell: what its person may call it, and, for one of :data:`LEADS`, the others."""
    if role not in ROLES:
        return ""
    mine = names.names.get(role)
    told = [f'you "{mine}"'] if mine else []
    others = [
        f'{_ANOTHER[other]} "{names.names[other]}"'
        for other in ROLES
        if role in LEADS and other != role and other in names.names
    ]
    told += others
    if not told:
        return ""
    if mine:
        use = "answer to yours and use the others" if others else "answer to it"
    else:
        use = "use these names"
    return (
        f"The person you work for may call {listed(told)}. You may {use}, but only when "
        f"you speak with them. "
        f"{_ONLY_A_NAME}"
    )
