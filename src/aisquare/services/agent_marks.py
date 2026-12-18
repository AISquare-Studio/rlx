"""The marks rlx, and an agent, put on an agent's processes: how a person's process is told from
an agent's (QR1).

*Quit rlx and stop agents* and *Restart agents* are for people, so they refuse in a process
that carries one (``services.quit_choices``). The service is a person's whoever's shell started
it, so it starts with none of them (:func:`persons_env`), and in no pane of tmux: its menu bar
is clicked by the person.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from aisquare.core import orchestrator, spawn
from aisquare.services import store_broker

RLX_AGENT_MARKS: tuple[str, ...] = (
    orchestrator.FLEET_AGENT_ENV_VAR,
    spawn.TMP_KEY_ENV,
    "AISQUARE_LAUNCH_ID",
    spawn.LAUNCH_AGENT_ENV,
    spawn.LAUNCH_PID_ENV,
    spawn.AGENT_TREE_ENV,
    spawn.MANAGER_DIR_ENV,
    spawn.OUTER_TMPDIR_ENV,
    store_broker.DIR_ENV,
    store_broker.NONCE_ENV,
)
"""What rlx puts on the processes of an agent it runs, and so on its tools' shells: a fleet
window's row and temporary directory (``fleet.spawn``'s ``-e`` pairs), every ``aisquare
launch``'s id, agent, pid, tree, manager folder and outer ``TMPDIR`` (``agent_launch``,
``agent_tmp``), and a sandboxed launch's broker. Each is an agent's alone: the seat's other
variables (``AISQUARE_ROLE``, ``AISQUARE_PERSONA``, ``AISQUARE_TEAM_HUB``,
``AISQUARE_BOARD_CONTEXT``) are a person's shell's to set as well, and every agent rlx starts
carries the launch's marks anyway."""


def every_mark() -> tuple[str, ...]:
    """:data:`RLX_AGENT_MARKS`, and the marks each agent puts on its own processes
    (``core.spawn.agent_identity_env_vars``: Claude Code's ``CLAUDECODE`` on every one, Codex's
    ``CODEX_THREAD_ID`` on its tools' shells, …), so an agent rlx did not start is one too."""
    return tuple(dict.fromkeys((*RLX_AGENT_MARKS, *spawn.agent_identity_env_vars())))


def agent_marks_in(env: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """The marks of an agent (:func:`every_mark`) that ``env`` (this process's) carries, set
    and not blank: none for a person's terminal, the app it opens, or the service."""
    source = os.environ if env is None else env
    return tuple(name for name in every_mark() if source.get(name, "").strip())


PANE_VARS = ("TMUX", "TMUX_PANE")
"""What tmux sets in a pane: the server it is on, and which pane it is."""


def persons_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """``env`` (this process's) as the service runs in it: as it is from a person's shell, and
    from an agent's, what rlx hands a tmux server it starts there
    (``core.spawn.tmux_client_env``: no seat, no agent's home, the ``TMPDIR`` from before its
    launch) without the marks left. An agent that starts the service is no agent's menu bar.

    Never :data:`PANE_VARS`, whoever's shell it was: the service outlives the pane it was
    started from and is in none. Kept, they told ``fleet.shutdown`` it ran inside rlx's own
    tmux server, so the menu bar's *Restart agents* never got a new one (review of #985)."""
    here = os.environ if env is None else env
    source = {name: value for name, value in here.items() if name not in PANE_VARS}
    if not agent_marks_in(source):
        return source
    return {
        name: value
        for name, value in spawn.tmux_client_env(source).items()
        if name not in RLX_AGENT_MARKS
    }
