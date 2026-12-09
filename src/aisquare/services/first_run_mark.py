"""Whether a home's first open asks for its first git repo: the first-run mark (ON1).

The one-line install ends in the app, which asks for the first repo to work on; someone whose
home holds anything resumes where they left off. One rule decides which, in one place:
``init --first-run-if-new``, which only the installer passes, marks a home that is NEW, one
whose store holds no project row (listed, captured, forgotten, rlx's own) and no live agent.
It marks it before it registers anything, so an install stopped between the two still opens
on the pick. A home holding a single row is never marked: an upgrade, a reinstall and the
app's Update resume as they always did. A spawn registers its project, so a home an agent
ever ran in has a project row, ended agents' homes included.

The app (``FleetApp.on_mount``) opens Welcome while the mark is :data:`PENDING`, with a
project listed or not, until an agent has run in the home (:func:`opens_on_the_pick`); then
the mark is :data:`DONE` and the app goes home as before. Welcome ends it once its manager
starts (:func:`end_first_run`).

The mark is one ``ui_state`` row. Nothing here writes config.toml, an account, a setting, a
persona or the Keychain: a first run changes which screen shows and what starts, nothing else.
"""

from __future__ import annotations

from aisquare.core.store import ContextStore

KEY = "onboarding.first_run"
"""The ``ui_state`` row holding the mark: :data:`PENDING` or :data:`DONE`; none for a home
that was never new to an installer."""

PENDING = "pending"
"""The home's first open asks for its first repo."""

DONE = "done"
"""The first run is over: an agent has run in the home. Never marked again."""


def home_is_new(store: ContextStore) -> bool:
    """Whether the home holds nothing to resume: no project row of any kind (forgotten and
    captured ones, and rlx's own home board, included) and no live agent."""
    return not store.list_projects(include_forgotten=True) and not store.live_fleet_agents()


def mark_if_new(store: ContextStore) -> bool:
    """Mark a new home :data:`PENDING` (:func:`home_is_new`), unless it holds a mark already;
    whether the home's first open asks for a repo, after this. Call it before registering."""
    if store.ui_state(KEY) is None and home_is_new(store):
        store.set_ui_state(KEY, PENDING)
    return is_pending(store)


def is_pending(store: ContextStore) -> bool:
    """Whether the mark says the home's first open asks for a repo."""
    return store.ui_state(KEY) == PENDING


def has_had_an_agent(store: ContextStore) -> bool:
    """Whether an agent has run in this home: a live row, or any row, ended or not, of any
    project the store holds."""
    if store.live_fleet_agents():
        return True
    return any(store.fleet_agents(p.id) for p in store.list_projects(include_forgotten=True))


def opens_on_the_pick(store: ContextStore) -> bool:
    """Whether the app opens on the repo pick: the mark is pending and no agent has run here.
    A pending mark in a home an agent has run in (started from the CLI, or the Manager tab)
    is ended (:data:`DONE`) here, and the app goes home."""
    if not is_pending(store):
        return False
    if has_had_an_agent(store):
        store.set_ui_state(KEY, DONE)
        return False
    return True


def end_first_run(store: ContextStore) -> None:
    """End a pending first run (:data:`DONE`): the manager the pick started is running."""
    if is_pending(store):
        store.set_ui_state(KEY, DONE)
