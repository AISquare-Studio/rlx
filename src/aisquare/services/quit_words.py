"""The words of rlx's three ways out (QR1), shared by the app and the menu bar.

*Quit rlx* closes rlx and leaves the agents working, as it always did. *Quit rlx and stop
agents* stops every agent rlx runs and ends its tmux server; the next time rlx opens, each one
comes back with its session resumed, as after a reboot. *Restart agents* does both at once,
on a new tmux server: its environment is taken from now in the app, and from the old server in
the menu bar (``services.quit_choices``).

Both halves ask the same thing, so the question each asks before it acts is built here: in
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
started (``services.agent_marks.agent_marks_in``). Nothing is stopped."""

RESTART_OVER_SSH = (
    f"{RESTART_AGENTS} doesn't work over SSH: agents started from an SSH login can't read the "
    f"Keychain. Use it in {PRODUCT_NAME} on the Mac."
)
"""Why *Restart agents* refuses from an SSH login on macOS (#20). Nothing is stopped."""

ALREADY_WORKING = (
    f"{PRODUCT_NAME} is already stopping or restarting the agents: wait until it's done."
)
"""Why a second stop or restart refuses while one runs, in this process or another."""


def try_again(agents: int) -> str:
    """After who did not come back: what brings ``agents`` of them back."""
    stays, them = ("It stays", "it") if agents == 1 else ("They stay", "them")
    return (
        f"{stays} paused: Resume agents starts {them} again, and so does {PRODUCT_NAME}'s next "
        "start."
    )


def progress(done: int, total: int, *, back: bool) -> str:
    """How far a stop or a return of many agents is: ``3 of 8 agents stopped``, ``2 of 8
    agents back``."""
    return f"{done} of {count_words(total, 'agent')} {'back' if back else 'stopped'}"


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


def next_open(*, over_ssh: bool = False) -> str:
    """When the agents a quit stopped come back: an rlx opened over SSH on a Mac cannot start
    them (:data:`RESTART_OVER_SSH`)."""
    where = " on the Mac itself, not over SSH" if over_ssh else ""
    return f"the next time {PRODUCT_NAME} opens{where}"


def quit_and_stop_about(*, over_ssh: bool = False) -> str:
    """What *Quit rlx and stop agents* does, under it in the app's menu."""
    return f"They stop now and come back, resumed, {next_open(over_ssh=over_ssh)}."


def stop_detail(*, over_ssh: bool = False) -> str:
    """What *Quit rlx and stop agents*'s confirm says under its question."""
    return (
        f"Each one comes back with its session resumed {next_open(over_ssh=over_ssh)}. "
        "An agent in the middle of a turn loses only that turn."
    )


SERVICE_STAYS_OFF = (
    f"The {PRODUCT_NAME} service stays off until you start it again: no handovers at their "
    "limits, and no Remote."
)
"""What the menu bar's own *Quit rlx and stop agents* costs besides: it stops the service as
*Quit rlx* does, the person's own stop, which opening rlx does not undo."""
RESTART_DETAIL = (
    "Each one stops and comes back with its session resumed, on a new tmux server with a "
    "fresh environment. An agent in the middle of a turn loses only that turn."
)
"""What *Restart agents*'s confirm says under its question in the app."""
MENU_BAR_RESTART_DETAIL = (
    "Each one stops and comes back with its session resumed, on a new tmux server with the "
    f"environment it had. For a fresh one, restart them in {PRODUCT_NAME} itself. An agent in "
    "the middle of a turn loses only that turn."
)
"""The same from the menu bar, whose restart carries the old server's environment over
(``quit_choices.restart_agents``): a person restarting to drop a stale proxy does it in the app."""
