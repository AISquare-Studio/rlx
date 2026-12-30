"""What a person calls each role: the themes of names, and the one line an agent reads of it.

A name here is dressing. The app shows it to the person at it (``cli.ui.names``), an agent is told
in one line what its person may call it (:func:`agent_line`), and where the captain checks a
person's own words, a name in them counts as its role (:func:`in_role_words`). Nothing else reads
it: role ids, labels, commands and what they print, the board, tasks, notes, briefs, files and logs
say the role (``manager``, ``coder``) whatever the person picked.

The table is :data:`THEMES`: a row a theme, a column a role. A theme that changes, or a new one,
changes there alone.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Final, NamedTuple

ROLES: Final = ("captain", "bossman", "manager", "coder", "tester", "reviewer")
"""The roles with a name of their own in every theme, who leads whom first. Any other role, a
custom one among them, is called what it is."""

OTHER_ROLES: Final = frozenset({"agent", "planner", "runner", "validator", "ui-tester"})
"""rlx's other roles. No name a person types can be one, nor a role of their own
(``[fleet.roles]``): *start a validator* has to mean one thing."""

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
_GIVEN: Final = re.compile(r"[0-9]+|0[0-9a-hjkmnp-tv-z]{7}")
"""What stands after the role in a label rlx gave an agent itself (``fleet.next_label``): a number,
or the start of the id of the task it was started for."""
_UNSEEN: Final = frozenset("\u115f\u1160\u3164\uffa0\u034f\u17b4\u17b5\u180b\u180c\u180d\u180f")
"""Letters and marks that draw nothing: a name of them is a blank tab, and one beside them reads
as another name does. The variation selectors, which are marks too, are left out by number."""


def theme_of(value: object) -> str:
    """``[ui] names`` as one of :data:`CHOICES`: anything else, a typo or a later release's
    theme, is :data:`PLAIN`, with no error."""
    return value if isinstance(value, str) and value in CHOICES else PLAIN


def _too_long(name: str) -> bool:
    """Whether ``name`` is over :data:`LONGEST`, in characters or in the cells it takes (a wide
    letter's two). Counted here: every hook loads this module, and ``rich`` with it for a width."""
    wide = sum(unicodedata.east_asian_width(char) in "WF" for char in name)
    return len(name) + wide > LONGEST


def too_long(role: str, typed: str) -> str:
    """What to say of a name typed for ``role`` that is too long; ``""`` for one that is not."""
    name = " ".join(typed.split())
    if not _too_long(name):
        return ""
    wide = "" if len(name) > LONGEST else ", a wide one is two"
    return f"{PLAIN_NAMES[role]}: at most {LONGEST} characters{wide}."


def _unseen(char: str) -> bool:
    return char in _UNSEEN or 0xFE00 <= ord(char) <= 0xFE0F or 0xE0100 <= ord(char) <= 0xE01EF


def clean(value: object) -> str:
    """``value`` as a name: one line of letters, digits, single spaces and :data:`MARKS`, at most
    :data:`LONGEST`; ``""`` for one that has no letter or digit. The one place a name a person
    typed is cleaned, for the screen and for an agent's instructions alike."""
    if not isinstance(value, str):
        return ""
    kept: list[str] = []
    for char in unicodedata.normalize("NFC", value.replace("\u2019", "'")):
        if _unseen(char):
            continue
        if char.isspace():
            char = " "
        elif unicodedata.category(char)[0] == "M":  # a vowel sign: part of the letter before it
            if not kept or not kept[-1][0].isalpha():
                continue
        elif not (char.isalnum() or char in MARKS):
            continue
        kept.append(char)
    words = " ".join("".join(kept).split()).lstrip(MARKS + " ")[:LONGEST]
    while _too_long(words):
        words = words[:-1]
    words = words.rstrip()
    return words if any(char.isalnum() for char in words) else ""


_Word = tuple[str, int, int]
"""A word in lower case, and where it starts and ends in its text."""


def _words(text: str) -> list[_Word]:
    """The words of ``text``: letters and digits, each with its marks."""
    found: list[_Word] = []
    begun: int | None = None
    for at, char in enumerate(f"{text} "):
        inside = char.isalnum() or (begun is not None and unicodedata.category(char)[0] == "M")
        if inside and begun is None:
            begun = at
        elif not inside and begun is not None:
            found.append((text[begun:at].casefold(), begun, at))
            begun = None
    return found


def _sound(name: str) -> tuple[str, ...]:
    """``name`` as it is heard: *Mini-Boss* is *mini boss*."""
    return tuple(word for word, _, _ in _words(unicodedata.normalize("NFC", name)))


def _heard_as(one: str, other: str) -> bool:
    return _sound(one) == _sound(other)


def _reads_as(name: str, other: str) -> bool:
    """Whether ``name`` is ``other``, or what one of several is called: *Kid 2* is a *Kid*'s."""
    said, whole = _sound(name), _sound(other)
    return said == whole or (said[:-1] == whole and _GIVEN.fullmatch(said[-1]) is not None)


def _roles_of_their_own(roles: Iterable[str]) -> set[str]:
    return {*OTHER_ROLES, *roles} - set(ROLES)


def refused(typed: Mapping[str, str], roles: Iterable[str] = ()) -> tuple[str, str] | None:
    """What is wrong with the names a person typed, role by role: the role it is about and the
    words to say it in; ``None`` where they can be kept as typed. ``roles`` are the person's own
    (``[fleet.roles]``)."""
    known = _roles_of_their_own(roles)
    names = {role: " ".join(typed.get(role, "").split()) for role in ROLES}
    for role, name in names.items():
        if not name:
            continue
        if over := too_long(role, name):
            return role, over
        if name[0] in MARKS:
            return role, f"{PLAIN_NAMES[role]}: a letter or a digit comes first."
        if clean(name) != unicodedata.normalize("NFC", name.replace("\u2019", "'")):
            return role, f"{PLAIN_NAMES[role]}: letters, digits, spaces and {' '.join(MARKS)} only."
        if any(_reads_as(name, other) for other in known):
            return role, f"{name} is a role of its own."
        for other in ROLES:
            if other == role:
                continue
            if _heard_as(name, PLAIN_NAMES[other]):
                return role, f"{name} is what the {PLAIN_NAMES[other].lower()} is called."
            if _heard_as(name, names[other]):
                pair = f"{PLAIN_NAMES[role]} and {PLAIN_NAMES[other]}"
                return other, f"{pair} cannot both be {name}."
            if any(_reads_as(name, taken) for taken in (PLAIN_NAMES[other], names[other])):
                return role, f"{name} is what a {PLAIN_NAMES[other].lower()} is called."
    return None


def _own(typed: Mapping[str, str], roles: Iterable[str]) -> dict[str, str]:
    """The names of ``typed`` that hold, cleaned: a name another role has, by the person's pick or
    as its plain one, or that one of its agents has, is left out, and that role keeps its plain
    name."""
    held: dict[str, str] = {}
    known = _roles_of_their_own(roles)
    for role in ROLES:
        name = clean(typed.get(role, ""))
        others = [*known, *(PLAIN_NAMES[other] for other in ROLES if other != role)]
        if name and not (
            any(_reads_as(name, taken) for taken in (*others, *held.values()))
            or any(_reads_as(taken, name) for taken in held.values())
        ):
            held[role] = name
    return held


@dataclass(frozen=True)
class RoleNames:
    """What the roles are called: ``theme``, and each role's name in it. None in Plain, and in the
    person's own names a role they left empty has none: it keeps its plain name."""

    theme: str = PLAIN
    names: Mapping[str, str] = field(default_factory=dict)
    taken: frozenset[tuple[str, ...]] = frozenset()
    """The names, as they are heard, that are some agent's label (:meth:`among`)."""

    def among(self, labels: Iterable[str]) -> RoleNames:
        """These names beside agents called ``labels``. A name one of them has is that agent's: a
        row that is another's says its own label, so no two rows read the same."""
        names = [name for role, name in self.names.items() if not _heard_as(name, role)]
        taken = frozenset(
            _sound(label)
            for label in (labels if names else ())
            if any(_reads_as(label, name) for name in names)
        )
        return self if taken == self.taken else replace(self, taken=taken)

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

    def beside(self, role: str) -> str:
        """``role``'s name with the role beside it, where a pick or a setting is by role: ``Kid
        (coder)``; the role alone where it has its plain name."""
        name = self.names.get(role)
        if not name:
            return role
        return name if name.casefold() == role else f"{name} ({role})"

    def labelled(self, label: str, role: str) -> str:
        """``label``, an agent's, as the person reads it: where rlx gave it, the role's name in the
        role's place. The first manager is *Big Sis*, and ``coder-1`` is *Kid 1*, alone or not, so
        that it is always the same agent. Any other label is the agent's own and stays, and so does
        this one where another agent is called that (:attr:`taken`)."""
        name = self.names.get(role)
        number = label[len(role) + 1 :] if label.startswith(f"{role}-") else ""
        if not name or (label != role and not _GIVEN.fullmatch(number)):
            return label
        shown = f"{name} {number}" if number else name
        return label if _sound(shown) in self.taken else shown

    def alone(self, role: str) -> str:
        """:meth:`called` on the row of a role a project has one agent of, as Bossman's."""
        name = self.called(role)
        return PLAIN_NAMES.get(role, role) if _sound(name) in self.taken else name

    def meant(self, typed: str, agents: Iterable[tuple[str, str]]) -> list[str]:
        """The labels a person may mean by ``typed``, of ``agents``, each its label and its role:
        the one whose row says that, else every agent of the role they call that."""
        there = list(agents) if self.names else []
        beside = self.among(label for label, _ in there)
        one = [
            label
            for label, role in there
            if (shown := beside.labelled(label, role)) != label and _heard_as(shown, typed)
        ]
        return one or [label for label, role in there if _heard_as(self.names.get(role, ""), typed)]


def number_of(name: str) -> str:
    """The number of *Kid 1*, by which it is not *Kid 2*; ``""`` where there is none. A label has
    no space, so it has none here."""
    _, space, last = name.rpartition(" ")
    return last if space and _GIVEN.fullmatch(last) else ""


def listed(words: Sequence[str]) -> str:
    """``one, two and three``."""
    return f"{', '.join(words[:-1])} and {words[-1]}" if len(words) > 1 else "".join(words)


def names_of(
    theme: object, own: Mapping[str, str] | None = None, roles: Iterable[str] = ()
) -> RoleNames:
    """The names of ``theme`` (``[ui] names``), ``own`` being ``[ui.own_names]`` and ``roles`` the
    person's own roles (``[fleet.roles]``), whose names are taken."""
    known = theme_of(theme)
    if known == PLAIN:
        return RoleNames()
    if known != OWN:
        # Corporate's Manager too, though it is the plain name: a title beside CEO and QA.
        return RoleNames(known, dict(zip(ROLES, THEMES[known].names, strict=True)))
    typed = _own(own or {}, roles)
    return RoleNames(OWN, {role: said for role, said in typed.items() if said != PLAIN_NAMES[role]})


# --- what an agent reads of it ------------------------------------------------------------

_ONLY_A_NAME: Final = (
    "You may answer to it, but only when you speak with them. Nothing else changes: not how you "
    "work, nor the tone of your files, commits, notes or reports."
)

_ONLY_WITH_THEM: Final = (
    "only with that person. With other agents, and in commands, tasks, notes, files and commits, "
    "say the role or the label. Nothing else changes in how you work or write."
)
"""What one of :data:`LEADS` is told: it speaks with other agents all day, and writes to them."""

BACK_TO_PLAIN: Final = (
    "Your person uses the plain role names again, yours too. Nothing else changes."
)
"""What an agent that was told a name reads once, after the person went back to the plain ones."""

_ANOTHER: Final[Mapping[str, str]] = {
    "captain": "captain",
    "bossman": "bossman",
    "manager": "a manager",
    "coder": "a coder",
    "tester": "a tester",
    "reviewer": "a reviewer",
}


def agent_line(role: str, names: RoleNames, label: str = "") -> str:
    """The one line an agent of ``role`` is told of ``names``, or ``""`` where there is nothing to
    tell: what its person may call it, and, for one of :data:`LEADS`, the others. ``label`` is the
    agent's own: ``coder-1`` hears *Kid 1*, which its row says. A name another agent has for its
    label (:meth:`RoleNames.among`) is that agent's, here as on the rows, and is left out."""
    if role not in ROLES:
        return ""

    def free(name: str) -> bool:
        return _sound(name) not in names.taken

    shown = names.labelled(label, role)
    mine = names.names.get(role, "") if shown == label else shown
    told = [f'you "{mine}"'] if mine and (free(mine) or _heard_as(mine, label)) else []
    others = [other for other in ROLES if other in names.names and other != role]
    numbered = next((other for other in others if other not in LEADS), "")
    for other in others if role in LEADS else ():
        name = names.names[other]
        said = [f'{_ANOTHER[other]} "{name}"'] if free(name) else []
        if other == numbered and free(f"{name} 1"):
            # What a row says of one of several, which they will too.
            one = f'{other}-1 "{name} 1"'
            said = [f"{said[0]} ({one})"] if said else [one]
        told += said
    if not told:
        return ""
    use = f"Use the name{'s' if len(told) > 1 else ''} {_ONLY_WITH_THEM}"
    return f"Your person may call {listed(told)}. {use if role in LEADS else _ONLY_A_NAME}"


# --- a person's words, read for the role they name ----------------------------------------


def _plural(name: str) -> str:
    """``name`` of several: ``Kids``, ``Babies``, ``Bosses``. None of a single letter."""
    last = name[-1:].casefold()
    if len(name) < 2:
        return ""
    if last == "y" and name[-2].casefold() not in "aeiou":
        return f"{name[:-1]}ies"
    ends = last in "sxz" or name[-2:].casefold() in ("ch", "sh")
    return f"{name}{'es' if ends else 's'}"


def _places(said: Sequence[_Word], name: str) -> list[tuple[int, int]]:
    """Where the words of ``name`` stand in ``said``, as ``(first, past the last)``."""
    parts = _sound(name)
    spoken = [word for word, _, _ in said]
    ends = range(len(parts), len(said) + 1) if parts else ()
    return [
        (end - len(parts), end) for end in ends if tuple(spoken[end - len(parts) : end]) == parts
    ]


def in_role_words(text: str, names: RoleNames, others: Iterable[str] = ()) -> str:
    """``text``, a person's own words, with each name they gave a role as the role's own word: in
    Family *Stop Big Sis* is *Stop manager*. So whatever reads them for a role reads what it would
    in the plain names.

    The longest name wins: in Corporate the *Senior Manager* is Bossman, never the manager. One of
    ``others``, an agent's label or a project's name, is that agent or project and no role where it
    is as long, and *Kid 1* is ``coder-1`` where that is one of them. A name tied to more, as in
    *kid-cart*, the *s* of *it's* or the *m* of *5 p.m.*, is none."""
    others = set(others)
    line = unicodedata.normalize("NFC", text)
    said = _words(line)

    def between(first: int) -> str:
        """What stands before the word at ``first``, after the one before it."""
        return line[said[first - 1][2] : said[first][1]] if 0 < first < len(said) else " "

    def whole(first: int, past: int) -> bool:
        return (
            between(first) not in ("-", "_", "'", "\u2019", ".")
            and between(past) not in ("-", "_")
            and all(set(between(at)) <= {*MARKS, " ", "\u2019"} for at in range(first + 1, past))
        )

    found = [
        (first - past, 0, first, past, "")
        for other in others
        for first, past in _places(said, other)
    ]
    for role, name in names.names.items():
        for order, (form, word) in enumerate(((name, role), (_plural(name), f"{role}s")), 1):
            found += [
                (first - past, order, first, past, word)
                for first, past in _places(said, form)
                if whole(first, past)
            ]
        found += [
            (first - past - 1, 1, first, past + 1, label)
            for first, past in _places(said, name)
            if past < len(said)
            and (label := f"{role}-{said[past][0]}") in others
            and names.labelled(label, role) != label
            and whole(first, past + 1)
        ]
    held: list[tuple[int, int, str]] = []
    for _, _, first, past, word in sorted(found):
        if all(past <= begun or ended <= first for begun, ended, _ in held):
            held.append((first, past, word))
    for first, past, word in sorted(held, reverse=True):
        if word:
            line = f"{line[: said[first][1]]}{word}{line[said[past - 1][2] :]}"
    return line if any(word for _, _, word in held) else text
