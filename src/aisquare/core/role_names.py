"""What a person sees a role called: the one place a shown role name comes from.

The role's id, its label, its commands, the board and everything an agent writes keep the id
(``bossman``). Only the words the app shows a person ask here, each time they are drawn.
"""

from __future__ import annotations

PLAIN: dict[str, str] = {
    "captain": "Captain",
    "bossman": "Bossman",
    "manager": "Manager",
    "coder": "Coder",
    "tester": "Tester",
    "reviewer": "Reviewer",
}


def shown(role: str) -> str:
    """The name of ``role`` as a tab or a button writes it. A role with none here, a custom one
    say, is called what it is."""
    return PLAIN.get(role, role)
