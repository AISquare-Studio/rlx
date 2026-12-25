"""Experimental features: each one switch, read here and nowhere else.

``captain`` — the home-level agent (``docs/captain.md``) ships OFF. The owner,
2026-09-29: "feature flag off captain for now, allow experimentally" (card
tsk_01m3qvghrpgg). ``[experimental] captain = true`` in config.toml turns it on
(``aisquare config set experimental.captain true``), and
``AISQUARE_EXPERIMENTAL_CAPTAIN`` wins over the config in both directions, as
``AISQUARE_CI`` does over ``[experiment]``: an on-value turns it on, anything else
set turns it off (``0``, and a typo), and unset or empty defers to the config.

Off: ``aisquare captain`` and every subcommand exit 2 with :func:`captain_off`, and so
does the server's lean entry (``python -m aisquare.services.captain``); only the group's
own ``--help`` prints. The fleet UI shows no Start captain, captain row or captain view and
starts no ui receiver, ``captain`` is an unknown role to ``launch`` and ``fleet spawn``
unless the owner declared it, the bundled ``captain`` persona is absent, the voice page
does not serve (it is a subcommand), ``fleet restart`` and ``fleet switch`` refuse the
captain's own row with the same line, the home's row is a captured row like any other
(``services.project.tracked``), and doctor says so in one ok row. The NAME ``captain``
is special nowhere (:func:`captain_role`): a role declared under it, and a label, behave
as on main. On, all of it is as it was before the switch. Nothing else reads it: every
other role, fleet row and board, and the store, are the same either way.

The captain's own window is handed the variable as its starter has it
(:func:`captain_environment`), so a switch set for one shell holds in the window too.

``remote`` — Remote, the fleet on a phone (#46) — ships OFF too, its own switch beside the
captain's in Settings' *Experimental*. ``[experimental] remote`` is ``None`` until decided:
then a home where Remote was set up before it had a switch (:func:`remote_set_up`) reads as
on, so no one is cut off by the upgrade, and :func:`settle_remote` writes that ``true`` once,
from the CLI. ``AISQUARE_EXPERIMENTAL_REMOTE`` wins in both directions, as the captain's does.
Off, nothing of Remote loads: no tab, worker, server or module (the TUI, the rlx service), and
``rlx remote`` exits 2 with :func:`remote_off`. Nothing here imports Remote.

``kimi`` — native Kimi Code CLI agents — ships OFF. ``[experimental]
kimi = true`` turns them on (``rlx config set experimental.kimi true``), and
``AISQUARE_EXPERIMENTAL_KIMI`` wins in both directions, as the captain's does. Off, this
install is one without Kimi Code: the adapter registry (``core.agent_adapters``) leaves its
adapter out, so no agent picker, Spawn, ``accounts add`` or sidebar offers it or lists its
accounts, an explicit ``--agent kimi`` is refused with :func:`kimi_off`, and a hook of a Kimi
Code session still running does nothing and says nothing. Only a removal looks past the switch
(``agent_adapters.every_agent``: ``rlx uninstall`` takes out the hooks rlx wrote while it was
on). Claude Code on a Kimi key (released in 0.10.4) is Claude Code, and no part of this.

``feeds`` — what waits for a person, from every source, as one list (``services.feeds``) —
ships OFF. ``[experimental] feeds = true`` turns it on, and ``AISQUARE_EXPERIMENTAL_FEEDS``
wins in both directions, as the captain's does. Off, ``rlx feed`` exits 2 with
:func:`feeds_off`, and every feed a page asks for reads ``off``.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from aisquare.core import paths
from aisquare.core import program as prog
from aisquare.core.config import load_config, save_config
from aisquare.core.places import EXPERIMENTAL_IN_SETTINGS

CAPTAIN_ENV = "AISQUARE_EXPERIMENTAL_CAPTAIN"
REMOTE_ENV = "AISQUARE_EXPERIMENTAL_REMOTE"
KIMI_ENV = "AISQUARE_EXPERIMENTAL_KIMI"
FEEDS_ENV = "AISQUARE_EXPERIMENTAL_FEEDS"


class ExperimentalAgentOff(ValueError):
    """An explicitly named agent whose experimental switch is off."""


CAPTAIN_OFF_IN_RLX = f"the captain is experimental; turn it on in {EXPERIMENTAL_IN_SETTINGS}"
""":func:`captain_off` as a person reads it in the app and on the phone (R13): where in rlx,
never the command or the variable. :func:`captain_off` stays the agents' and the shell's."""


def captain_off() -> str:
    """The one line every refusal says: the CLI's, the lean server entry's, the ui receiver's
    and doctor's."""
    return (
        f"the captain is experimental; turn it on with {prog.word()} config set "
        "experimental.captain "
        f"true, or {CAPTAIN_ENV}=1"
    )


_ON_VALUES = frozenset({"1", "true", "yes", "on"})


def captain_enabled() -> bool:
    """Whether the captain is on: the variable when set, else ``[experimental] captain``.

    Read at every call, never cached: a command asks once, the fleet UI once at its
    start, and a persona walk only on the bundled ``captain`` directory. A config that
    cannot be read opts into nothing; doctor and every command that loads it say why.
    """
    override = os.environ.get(CAPTAIN_ENV, "").strip().lower()
    if override:
        return override in _ON_VALUES
    try:
        return load_config(copy=False).experimental.captain  # a read, never a change (R2-m4)
    except Exception:  # an unreadable config is no opt-in
        return False


def captain_forced() -> bool | None:
    """What :data:`CAPTAIN_ENV` forces, as :func:`captain_enabled` reads it: on, off, or
    ``None`` when it is unset or empty and the config decides.

    For Settings' *Captain* box, which shows a forced state greyed and says why: a tick
    there saves the config, which the variable then overrides.
    """
    override = os.environ.get(CAPTAIN_ENV, "").strip().lower()
    return override in _ON_VALUES if override else None


def captain_role(role: str) -> bool:
    """Whether ``role`` is the captain's: its name while the captain is on.

    Every special case for the captain's role or label asks this, never the name alone.
    Off, ``captain`` is a name like any other: a ``[team.profiles.captain]`` the owner
    declared launched under the captain's refusals and briefing, and a coder labelled
    ``captain`` was stopped by a restart that then could not start it (review of #240,
    R1-F1 and R1-F2).
    """
    return role == "captain" and captain_enabled()


def captain_environment() -> dict[str, str]:
    """The variable as THIS process has it, as the pair a window is started with; unset
    here, nothing.

    For the captain's own window (``services.fleet.spawn``; review of #240, finding 13).
    Its launcher looks the bundled ``captain`` persona up again, and a window's
    environment is the tmux SERVER's plus the pairs its spawn passes: a switch set for one
    shell, the way :func:`captain_off` itself suggests, passed the spawner's check and
    was off in the window — "no persona named 'captain'", a dead pane, and "started the
    captain" said over it. The value travels as it is, so the window decides exactly as
    its starter did. Unset here, the window reads the server's environment and the
    config, as it always did.
    """
    value = os.environ.get(CAPTAIN_ENV)
    return {} if value is None else {CAPTAIN_ENV: value}


# --- Native Kimi Code CLI ----------------------------------------------------------------------

KIMI_READ_AGAIN_AFTER = 1.0
"""Seconds :func:`kimi_enabled` keeps what it read at most, whatever the file's stat says."""

_KIMI_KEPT: tuple[tuple[str | None, ...], Path, tuple[int, int, int] | None, float, bool] | None = (
    None
)
"""What ``[experimental] kimi`` last read as: what named the home then (:func:`_home_named`),
its config file, that file's stat (``None`` for no file), when (``time.monotonic``), and the
answer."""


KIMI_IN_CONFIG = "[experimental] kimi = true in config.toml"
"""The switch as rlx's own pages name it: it has no box in Settings, so the file's line."""


def kimi_off() -> str:
    """The one refusal a request for native Kimi Code by name gets while its switch is off
    (``--agent kimi``, a role bound to it, ``accounts add --agent kimi``): the command at a
    shell, the config's line in rlx, which has no box for it (R13)."""
    return "native Kimi Code is experimental and off; turn it on with " + prog.shell_advice(
        f"{prog.word()} config set experimental.kimi true, or {KIMI_ENV}=1",
        app=KIMI_IN_CONFIG,
    )


def kimi_forced() -> bool | None:
    """What :data:`KIMI_ENV` forces: on, off, or ``None`` when it is unset or empty and the
    config decides."""
    override = os.environ.get(KIMI_ENV, "").strip().lower()
    return override in _ON_VALUES if override else None


def kimi_enabled() -> bool:
    """Whether native Kimi Code is on: the variable when set, else ``[experimental] kimi``. A
    config that cannot be read opts into nothing.

    The adapter registry asks at every walk and at every lookup of Kimi Code's adapter,
    hundreds of times a screen, where the captain's switch is asked once a command. Asked of
    the config each time, every ask found the home (``paths.config_path``: eight stats, about
    half a millisecond measured) and read the file, or with no file built the defaults whole.
    So the answer is kept, with the file's path, while what names the home stands
    (:func:`_home_named`) and the file's stat does (its mtime, size and inode; every save of
    rlx's replaces the file, so each moves it): an ask is then one stat. And for
    :data:`KIMI_READ_AGAIN_AFTER` at most. A home moved under the same variables, and an edit
    in place, to the same size, inside one tick of the kernel's clock, move neither
    (``config._parsed`` measured the second), and are read a second later.
    """
    forced = kimi_forced()
    if forced is not None:
        return forced
    global _KIMI_KEPT
    named, now, kept = _home_named(), time.monotonic(), _KIMI_KEPT
    if (
        kept is not None
        and kept[0] == named
        and 0 <= now - kept[3] < KIMI_READ_AGAIN_AFTER
        and kept[2] == _stat_of(kept[1])
    ):
        return kept[4]
    path = paths.config_path()
    stat = _stat_of(path)  # before the read: a write between the two is read again next time
    try:
        on = load_config(copy=False).experimental.kimi  # a read, never a change
    except Exception:  # an unreadable config is no opt-in
        on = False
    _KIMI_KEPT = (named, path, stat, now, on)
    return on


def _home_named() -> tuple[str | None, ...]:
    """What names this process's home, read without a stat: rlx's two variables and the user's
    own home's (``paths.home_of`` reads these, then the disk)."""
    env = os.environ
    return (
        env.get(paths.RLX_HOME_ENV),
        env.get(paths.HOME_ENV_VAR),
        env.get("HOME"),
        env.get("USERPROFILE"),
    )


def _stat_of(path: Path) -> tuple[int, int, int] | None:
    """What moves when the file at ``path`` is written: its mtime, size and inode; ``None``
    for no file, or one that cannot be read."""
    try:
        found = os.stat(path)
    except OSError:
        return None
    return (found.st_mtime_ns, found.st_size, found.st_ino)


def kimi_environment() -> dict[str, str]:
    """The variable as THIS process has it, as the pair a Kimi Code agent's window is started
    with; unset here, nothing. As the captain's (:func:`captain_environment`): a window's
    environment is the tmux SERVER's plus the pairs its spawn passes,
    so a switch set for one shell, the way :func:`kimi_off` itself suggests, passed the
    spawner's check and was off in the window, whose own ``launch`` then refused the agent:
    a dead pane under "spawned". The value travels as it is, so the window, and the agent's
    hooks under it, decide exactly as its starter did."""
    value = os.environ.get(KIMI_ENV)
    return {} if value is None else {KIMI_ENV: value}


# --- Feeds -------------------------------------------------------------------------------------


def feeds_off() -> str:
    """The line ``rlx feed`` refuses with while feeds are off, and what each feed then says."""
    return "feeds are experimental and off; turn them on with " + prog.shell_advice(
        f"{prog.word()} config set experimental.feeds true, or {FEEDS_ENV}=1",
        app="[experimental] feeds = true in config.toml",
    )


def feeds_enabled() -> bool:
    """Whether feeds are on: the variable when set, else ``[experimental] feeds``. Read at
    every call; a config that cannot be read opts into nothing."""
    override = os.environ.get(FEEDS_ENV, "").strip().lower()
    if override:
        return override in _ON_VALUES
    try:
        return load_config(copy=False).experimental.feeds  # a read, never a change
    except Exception:  # an unreadable config is no opt-in
        return False


# --- Remote (#46) ------------------------------------------------------------------------------


def remote_off() -> str:
    """The line ``rlx remote`` refuses with while Remote is off."""
    where = "Settings > App settings > Experimental"
    return "Remote is experimental and off; turn it on in " + prog.shell_advice(
        f"{where}, or with {prog.word()} config set experimental.remote true, or {REMOTE_ENV}=1",
        app=EXPERIMENTAL_IN_SETTINGS,  # the CLI's, byte for byte, above
    )


def remote_enabled() -> bool:
    """Whether Remote is on: the variable when set, else ``[experimental] remote``, else (not
    decided) whether the home had Remote set up (:func:`remote_set_up`).

    Read at every call, never cached, never a write, and nothing of Remote imported: the TUI
    asks at its start, the rlx service at each of its ticks, ``rlx remote`` once.
    """
    forced = remote_forced()
    if forced is not None:
        return forced
    try:
        chosen = load_config(copy=False).experimental.remote
    except Exception:  # an unreadable config is no opt-in
        return False
    return remote_set_up() if chosen is None else chosen


def remote_forced() -> bool | None:
    """What :data:`REMOTE_ENV` forces: on, off, or ``None`` when it is unset or empty."""
    override = os.environ.get(REMOTE_ENV, "").strip().lower()
    return override in _ON_VALUES if override else None


#: The keys of Remote's own on/off in ``state.json`` (``cli.ui.remote_control.SWITCHES``):
#: there only once that switch was used.
_REMOTE_SWITCH_KEYS = ("remote_enabled", "auto_off_minutes", "remote_auto_off_at")


def remote_set_up() -> bool:
    """Whether this home had Remote set up before it had a switch (the manager's ruling on
    #46): (a) a saved ngrok token; (b) a paired device in ``remote.json``, or what a paired
    phone leaves (``push.json``, ``needs.json``, ``audit.log``), since a device is forgotten a
    week after it paired; (c) Remote's own on/off in ``state.json``.

    Not ``remote.json`` alone: any first look at Remote (its page, ``rlx remote status``)
    makes one, with a fresh link and password. Stats and two small reads; nothing of Remote is
    imported, and nothing that cannot be read counts.
    """
    from aisquare.core import paths

    try:
        if paths.ngrok_token_path().read_bytes().strip():
            return True
    except OSError:
        pass
    traces = (paths.remote_push_path(), paths.remote_needs_path(), paths.remote_audit_path())
    if any(trace.is_file() for trace in traces):
        return True
    remote = _json_object(paths.remote_state_path())
    if remote is not None and remote.get("devices"):
        return True
    state = _json_object(paths.state_path())
    return state is not None and any(key in state for key in _REMOTE_SWITCH_KEYS)


def _json_object(path: Path) -> dict[str, object] | None:
    """The JSON object at ``path``; ``None`` when it is not one or cannot be read."""
    import json

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def settle_remote() -> bool:
    """Write ``[experimental] remote = true`` once, for a home :func:`remote_set_up` finds
    set up while the key is undecided: whether it wrote. Afterwards the key is decided, so it
    is never written again. Called from the CLI only (the TUI's start;
    test_config_writes_stay_in_the_cli). A config that cannot be read or written is left as it
    is: the reader still finds such a home on.
    """
    try:
        config = load_config()
    except Exception:
        return False
    if config.experimental.remote is not None or not remote_set_up():
        return False
    config.experimental.remote = True
    try:
        save_config(config)
    except OSError:
        return False
    return True
