"""The words of rlx's three ways out (QR1), shared by the app and the menu bar.

*Quit rlx* closes rlx and leaves the agents working, as it always did. *Quit rlx and stop
agents* stops every agent rlx runs and ends its tmux server; the next time rlx opens, each one
comes back with its session resumed, as after a reboot. *Restart agents* does both at once,
on a new tmux server whose environment is taken from now (``services.quit_choices``).

Both halves say the same thing, so the question each asks before it acts is built here: in
the app (``cli.ui.quit_menu``) and in the menu bar's process (``services.tray``), which must
not load the fleet (``tests/test_tray_imports.py``). Nothing here imports more than the
product's name.
"""

from __future__ import annotations

from aisquare.core.version import PRODUCT_NAME

QUIT = f"Quit {PRODUCT_NAME}"
QUIT_AND_STOP = f"Quit {PRODUCT_NAME} and stop agents"
RESTART_AGENTS = "Restart agents"

QUIT_ABOUT = "The agents keep working."
QUIT_AND_STOP_ABOUT = f"They stop now and come back, resumed, the next time {PRODUCT_NAME} opens."
RESTART_AGENTS_ABOUT = "They stop and come back, resumed, on a new tmux server."

STOP_AND_QUIT_BUTTON = f"Stop agents and quit {PRODUCT_NAME}"
"""The confirm's button for *Quit rlx and stop agents*."""
RESTART_BUTTON = RESTART_AGENTS
"""The confirm's button for *Restart agents*."""

PEOPLE_ONLY = (
    f"{QUIT_AND_STOP} and {RESTART_AGENTS} are for people: "
    f"{PRODUCT_NAME} doesn't let an agent stop every agent."
)
"""Why the two that stop agents refuse here: this process is an agent's, or one an agent
started (``services.quit_choices.agent_marks_in``). Nothing is stopped."""


def count_words(count: int, singular: str) -> str:
    """``1 agent``, ``3 agents``."""
    return f"{count} {singular}{'' if count == 1 else 's'}"


def agents_in_projects(agents: int, projects: int) -> str:
    """``3 agents in 2 projects``; ``1 agent`` when the projects are not known (``0``)."""
    said = count_words(agents, "agent")
    return f"{said} in {count_words(projects, 'project')}" if projects > 0 else said


def stop_question(agents: int, projects: int) -> str:
    """*Quit rlx and stop agents*'s confirm, one short line: how many agents in how many
    projects stop."""
    if agents <= 0:
        return f"No agent is running: {PRODUCT_NAME} quits, and its tmux server ends."
    return f"Stop {agents_in_projects(agents, projects)} and quit {PRODUCT_NAME}?"


def restart_question(agents: int, projects: int) -> str:
    """*Restart agents*'s confirm, one short line: how many agents in how many projects stop
    and come back."""
    if agents <= 0:
        return "No agent is running: nothing to restart."
    return f"Restart {agents_in_projects(agents, projects)}?"


STOP_DETAIL = (
    f"Each one comes back with its session resumed the next time {PRODUCT_NAME} opens. "
    "An agent in the middle of a turn loses only that turn."
)
RESTART_DETAIL = (
    "Each one stops and comes back with its session resumed, on a new tmux server with a "
    "fresh environment. An agent in the middle of a turn loses only that turn."
)
