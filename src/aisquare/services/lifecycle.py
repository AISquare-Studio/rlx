"""Setup, upgrade and removal of aisquare itself.

Everything the upgrade path calls is imported at module top, and that is
load-bearing rather than tidy: ``uv tool install --force`` deletes and
recreates the environment this process was loaded from while it is still
running (measured: the directory's inode changes). Any import made after the
installer returns would load the NEW version's module into the OLD process —
or fail. So the code after the install reaches only what is already in
memory, and anything that needs the new version runs AS the new version, in a
subprocess.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import IO, Any

from aisquare.core import agents as agent_core
from aisquare.core import claude_accounts as accounts_core
from aisquare.core import credentials as credentials_store
from aisquare.core import harness, paths, regular_files, selfcli
from aisquare.core import program as prog
from aisquare.core.agent_adapters import DEFAULT_AGENT, adapters, get_adapter, switched_on
from aisquare.core.agent_adapters.types import AgentAdapter, LastingInstall
from aisquare.core.config import (
    LAST_ARGS_ONLY_DENY,
    AppConfig,
    ExplainabilitySettings,
    Key,
    OneModelSettings,
    PowerSaverSettings,
    UiSettings,
    defaults_a_whole_file_reader_lacks,
    load_config,
    salvaged_remote,
    salvaged_start_at_login,
    save_config,
    split_denied_tools,
)
from aisquare.core.store import store_session
from aisquare.core.tmux import (
    SocketAnswer,
    SocketReads,
    TmuxError,
    TmuxServer,
    asking_server,
    server_may_run,
)
from aisquare.core.version import DISTRIBUTION, __version__, release_name
from aisquare.core.workspace import project_id_for
from aisquare.models import ProjectInfo, SetupReport
from aisquare.services import agents as agents_service
from aisquare.services import explainability as explainability_service
from aisquare.services import first_run_mark, home_place, install_route, onboarding
from aisquare.services import project as project_service


class ExplainabilityResetRefused(RuntimeError):
    """``--reinit`` would discard a configured explainability section.

    Raised rather than warned because the loss is not recoverable from anything
    on the machine: ``[explainability.targets]`` holds a gateway URL and the
    NAME of the environment variable holding the key, both configured out of
    band. Afterwards ``status`` reads as a plausible *unconfigured* machine
    rather than a broken one, so nothing downstream reports it.

    A config that cannot be read is refused too, as
    :class:`UnreadableConfigResetRefused`: what it configures cannot be seen,
    so neither can what a reset would take.
    """

    def __init__(self, summary: str) -> None:
        super().__init__(summary)
        self.summary = summary


class UnreadableConfigResetRefused(ExplainabilityResetRefused):
    """``--reinit`` would replace a ``config.toml`` it cannot read; ``summary`` is why not.

    The reset used to go ahead on such a file, on the grounds that a section
    nobody can read has nothing to protect. That held only while "cannot read"
    meant "holds nothing". A config.toml PowerShell 5.1 saved as UTF-16 holds
    everything its operator configured, and it was replaced with the defaults
    by a plain ``--reinit`` (review of the #203 final-review fixes). A file in
    an encoding this build now reads is refused like any other. One it still
    cannot read needs ``--yes``, which says the operator means to lose what
    is in it. ``doctor``'s fix for an invalid config says so, so the recovery
    it prescribes is still one command.
    """


def _configured_explainability(settings: ExplainabilitySettings) -> str | None:
    """What a reset would take, or None if there is nothing configured.

    Keys on three fields rather than one: a machine mid-cutover may have any of
    them set, and checking only ``targets`` would let a half-configured machine
    be reset in silence.
    """
    parts: list[str] = []
    if settings.targets:
        parts.append("targets " + ", ".join(sorted(settings.targets)))
    if settings.enabled:
        parts.append("tracing enabled")
    if settings.gateway_url:
        parts.append(f"gateway {settings.gateway_url}")
    return "; ".join(parts) or None


def initialize(
    path: Path | None,
    *,
    api_key: str | None,
    local: bool,
    agents: list[str],
    onboard: bool,
    reinit: bool,
    assume_yes: bool,
    explainability: bool | None = None,
    register: bool = True,
    first_run_if_new: bool = False,
) -> SetupReport:
    """Set up ``~/.rlx``, register the project, and connect agents.

    Idempotent and non-interactive: safe to re-run (``assume_yes`` is therefore
    moot for now). ``reinit`` resets ``config.toml`` to defaults. Agents named via
    ``--agent`` are connected (hooks installed + context ingested); cloud auth is
    not wired yet.

    ``path`` is refused unless it is a folder (``project.NotAFolder``), before anything is
    written: a file or a mistyped folder was registered as a project of its own (review of
    #259, round 43, 3/7).

    ``register`` False (``--no-project``, the installer's run outside a git repository)
    registers nothing and onboards nothing: with no ``path`` the working directory was
    registered, and an install from ``~`` listed ``~`` as a project (ON1, G2).
    ``first_run_if_new`` (``--first-run-if-new``, the installer's alone) marks a home that
    holds nothing to resume, BEFORE anything is registered, so its first open asks for a repo
    (``services.first_run_mark``); the report's ``first_run`` says whether it does, after
    this run.
    """
    root = project_service.typed_root(path) if register else None
    home = paths.aisquare_home()
    already_initialized = paths.config_path().exists() or paths.db_path().exists()
    paths.ensure_home()

    discarded: str | None = None
    unreadable: str | None = None
    # The rlx service's login choice (S2): carried across a reset, as Reset all carries it,
    # or the init after it would add back a login item the person turned off (#33's ruling).
    start_at_login: bool | None = None
    # And Remote's switch once decided (#46): undecided again, a home with Remote set up would
    # read as on, an off undone.
    remote: bool | None = None
    # And power saver's switch and limits from a fleet agent's environment: they are the
    # owner's, as `rlx power-saver` and `config set` refuse them there (PS1).
    power_saver: PowerSaverSettings | None = None
    # And the one model for every agent, theirs the same way (UM1).
    shared: dict[str, OneModelSettings] | None = None
    # And what the person calls their roles, for the same reason (NT1).
    called: UiSettings | None = None
    owners_keys: list[Key] = []  # each the person's, at the default too (CF1)
    if reinit and paths.config_path().exists():
        try:
            loaded = load_config()
            existing: ExplainabilitySettings | None = loaded.explainability
            start_at_login = loaded.service.start_at_login
            remote = loaded.experimental.remote
            from aisquare.services import settings as settings_service

            if settings_service.reset_keeps_the_owners():
                held = settings_service.held_keys()
                savers, models, names = (
                    settings_service.power_saver_held(held),
                    settings_service.one_model_held(held),
                    settings_service.role_names_held(held),
                )
                owners_keys = [*savers, *models, *names]
                if savers:  # kept, and said, only when the file held some of it
                    power_saver = loaded.power_saver
                if models:
                    shared = loaded.agents.one_model
                if names:
                    called = loaded.ui
        except Exception as exc:
            # Read from its text: the reset of a broken file must not lose an off (#33).
            with contextlib.suppress(OSError):
                raw = paths.config_path().read_bytes()
                start_at_login, remote = salvaged_start_at_login(raw), salvaged_remote(raw)
            # Nothing can say what it configures, so the reset needs consent
            # (UnreadableConfigResetRefused).
            existing, unreadable = None, str(exc)
            if not assume_yes:
                raise UnreadableConfigResetRefused(unreadable) from exc
        if existing is not None:
            discarded = _configured_explainability(existing)
            if discarded and not assume_yes:
                raise ExplainabilityResetRefused(discarded)

    if reinit or not paths.config_path().exists():
        fresh = AppConfig()
        fresh.service.start_at_login = start_at_login
        fresh.experimental.remote = remote
        if power_saver is not None:
            fresh.power_saver = power_saver
        if shared is not None:
            fresh.agents.one_model = shared
        if called is not None:
            fresh.ui.names, fresh.ui.own_names = called.names, called.own_names
        # A start over: what the file held is not kept at the default (CF1's save keeps a
        # key the file holds), so no setting the person had reads as theirs after a reset.
        save_config(
            fresh,
            discard_unreadable=unreadable is not None,
            keep_held=False,
            chosen=owners_keys,
        )

    project: ProjectInfo | None = None
    warning: str | None = None
    with store_session() as store:
        # The mark first: a run stopped after it and before the registration still opens on
        # the pick, where a registration first would read as a home holding something.
        if first_run_if_new:
            first_run = first_run_mark.mark_if_new(store)
        else:
            first_run = first_run_mark.is_pending(store)
        if root is not None:
            project = ProjectInfo(id=project_id_for(root), root=root, linked_repos=[])
            _, warning = project_service.onboard_on_purpose(store, project)  # deliberate (#139)

    notes: list[str] = []
    if warning is not None:
        notes.append(f"Warning: {warning}.")
    if unreadable is not None:
        notes.append(f"reset replaced a config.toml it could not read ({unreadable})")
    if power_saver is not None:
        from aisquare.services.settings import POWER_SAVER_KEPT

        notes.append(POWER_SAVER_KEPT)
    if shared is not None:
        from aisquare.services.settings import ONE_MODEL_KEPT

        notes.append(ONE_MODEL_KEPT)
    if called is not None:
        from aisquare.services.settings import NAMES_KEPT

        notes.append(NAMES_KEPT)
    if discarded:
        # Consent was given, so the reset happened — but say what went, because
        # nothing downstream reports a missing targets table.
        notes.append(f"reset discarded the configured explainability section ({discarded})")
    if api_key:
        # Merged rather than replaced: `serve` keeps its bearer token in the same
        # file, and a whole-file write erased it (and, in the other order, this
        # key). One helper owns the format so the two cannot diverge again --
        # and reports whether the file could really be locked to this account,
        # because on NTFS the 0600 that guarded it is a no-op.
        _, restricted = credentials_store.store(**{credentials_store.API_KEY: api_key})
        # One string with one branch, rather than two near-copies sharing a
        # prefix: the two paths cannot drift into saying different things about
        # where the key landed.
        notes.append(
            f"Stored API key in {paths.shown(paths.credentials_path())}"
            + (
                "."
                if restricted
                else " — but could NOT restrict it to your account; other users on this "
                "machine may be able to read it."
            )
        )
    elif not local:
        notes.append(
            "No API key given — running local-only; re-run with --api-key to connect later."
        )

    notes.extend(_explainability_step(explainability))

    onboarded = 0
    if onboard and register:
        report = project_service.onboard(path, refresh=False)
        onboarded = len(report.seeded)
        if report.code_index is not None:
            notes.append(f"Code index: {report.code_index}.")

    for agent in agents:
        try:
            connection = agents_service.connect(agent)
        except (KeyError, ValueError) as exc:
            notes.append(f"Could not connect {agent}: {exc}")
            continue
        # Always installed: `connect` refuses rather than return a connection without hooks.
        if connection.hooks_off is not None:
            notes.append(
                f"Installed {agent}'s hooks and imported {connection.imported} entries, but "
                f"{connection.hooks_off} sets "
                f"{agent_core.HOOKS_OFF_SETTINGS.get(agent, 'every hook off')}, so they will "
                "not run until you remove that key."
            )
        else:
            notes.append(
                f"Connected {agent}: hooks installed, imported {connection.imported} entries."
            )
        if connection.detail:
            notes.append(f"{agent}: {connection.detail}")
        # What `agents connect` says beside an enabled plugin, from the same helper.
        beside = agents_service.plugin_beside_note(agent)
        if beside is not None:
            notes.append(beside)

    return SetupReport(
        home=home,
        already_initialized=already_initialized,
        project=project,
        onboarded=onboarded,
        notes=notes,
        first_run=first_run,
    )


def _explainability_step(decision: bool | None) -> list[str]:
    """The optional explainability step: offer it, take it, or leave no trace.

    Three outcomes, and the middle one is the important one:

    * ``True``  — the user opted in; configure and say what will be captured.
    * ``None``  — not asked or not answered. Mention the step exists, if and
      only if it could actually be accepted here, and change nothing.
    * ``False`` — declined. Say nothing, do nothing. #50's first acceptance
      clause is that declining leaves ZERO behavioural change, and a decline
      that still wrote a config key or printed a nag would not be zero.

    Never raises: a machine with a broken gateway config must still finish
    ``init``.
    """
    if decision is False:
        return []
    try:
        offer = explainability_service.shipping_offer()
    except Exception:  # setup must not die of an optional step
        return []
    level = explainability_service.redaction_now()
    ships = explainability_service.what_ships(level)
    # With redaction off, what that carries, in a sentence of its own (SH2).
    said = explainability_service.redaction_off_said(level)
    if decision is None:
        if not offer.available:
            return []
        return [
            f"Explainability: this machine can ship {ships} to {offer.gateway_url}. "
            + (f"{said} " if said else "")
            + "Off until you ask for it"
            + prog.shell_advice(f": {prog.word()} init --explainability")
        ]
    if not offer.available:
        return [f"Explainability not configured — {offer.reason}"]
    state = explainability_service.configure_shipping()
    if not state.configured:
        return [f"Explainability not configured — {state.reason}"]
    return [
        f"Explainability on: shipping {ships} to {state.gateway_url}."
        + (f" {said}" if said else "")
        + prog.shell_advice(f" Drain with: {prog.word()} explainability ship")
    ]


# --- upgrade -----------------------------------------------------------------------------

HOOK_AGENT = DEFAULT_AGENT
"""The first agent whose hooks aisquare wrote (``core.agents._HOOKS``), and what every
per-agent helper here reads when it is not told another (:func:`hook_agents`)."""


def hook_agents() -> tuple[str, ...]:
    """Every agent aisquare writes hooks for, in the registry's order (Claude Code first):
    upgrade re-connects, and uninstall removes, the hooks of each."""
    return tuple(spec.name for spec in agent_core.specs() if spec.hooks)


def agent_label(agent: str) -> str:
    """``agent`` as a person names it: Claude Code, Codex."""
    return get_adapter(agent).label


def settings_name(agent: str) -> str:
    """The file ``agent``'s hooks live in, inside its config dir: Claude Code's
    ``settings.json``, Codex's ``hooks.json`` (its adapter's ``settings_name``)."""
    return get_adapter(agent).settings_name


VERSION_CHECK_TIMEOUT_SECONDS = 60.0
HOOK_REFRESH_TIMEOUT_SECONDS = 120.0
HOME_MOVE_TIMEOUT_SECONDS = 1800.0
"""How long ``rlx upgrade`` follows the move of an old home (``rlx move-home``, #31): renames
and one store transaction, but a store of years and every slot's Keychain item; and since
0.10.2.1 the pause of every agent before it and their resume after. Past it the move goes on
by itself (it is detached), and the run says so: it is never killed."""
FIRST_PAUSING_MOVE = "0.10.2.1"
"""The first release whose ``move-home`` pauses what runs on the home and resumes it after
(``--yes``, ``--progress``): an install older than it is asked as before."""


class InvalidVersion(ValueError):
    """``--version`` named something that is not a version."""


class UpgradeRefused(RuntimeError):
    """This install is not one ``aisquare upgrade`` runs; ``command`` is the one that does."""

    def __init__(self, reason: str, command: str, *, stopping: Any = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.command = command
        self.stopping = stopping
        """The rlx service (its ``instances.Instance``) this run asked to stop and gave up
        waiting for: it may end any moment now, and :func:`service_back_after_refusal` starts
        it again. ``None`` when none was left stopping."""


@dataclass(frozen=True)
class HookSite:
    """One agent's config directory, and what its aisquare hooks run.

    ``reason`` is set when the directory is left alone, and says why.
    """

    config_dir: Path
    programs: tuple[str, ...] = ()
    reason: str | None = None
    hooks_off: Path | None = None
    """For a site the upgrade rewrites: the file that switches every hook off there
    (Claude Code's ``"disableAllHooks": true``, Codex's ``features.hooks = false``:
    :func:`agent_core.hooks_off`). The hooks are rewritten so they run once the setting
    goes; until then the agent runs none, so it is not "connected"."""
    agent: str = HOOK_AGENT
    """Whose directory it is (:func:`hook_agents`): Claude Code's, or a Codex home."""


@dataclass(frozen=True)
class UpgradePlan:
    """What ``aisquare upgrade`` would do, decided before anything runs."""

    route: install_route.InstallRoute
    current: str
    target: str | None
    """The version asked for with ``--version``; ``None`` means the latest release."""
    latest: install_route.LatestRelease | None
    """What PyPI said, or ``None`` when it was not asked (a pinned or refused run)."""
    argv: tuple[str, ...]
    env: dict[str, str]
    reason: str | None
    """Why this route is reported rather than run; ``None`` when it runs."""
    refresh: tuple[HookSite, ...] = ()
    """Recorded hook sites the new install re-connects afterwards (issue #58)."""
    left: tuple[HookSite, ...] = ()
    """Recorded hook sites left as they are, each with its reason."""
    live_agents: tuple[str, ...] = ()
    """Live fleet agents, counted as uninstall counts them (:func:`running_fleet`)."""
    fleet_error: str | None = None
    """Why the fleet's live agents could not be counted, when they could not."""
    remote: str | None = None
    """The Remote that is on for this home in another process, named (:func:`running_remote`);
    ``None`` when none is."""
    asqs: tuple[str, ...] = ()
    """The asq UIs live on this home, named (:func:`running_asqs`): the upgrade refuses while
    one runs (:attr:`asqs_refusal`)."""
    launchers: tuple[str, ...] = ()
    """The sessions started with ``aisquare launch`` that wait on their agents, holding this
    install's files open, named (:func:`running_launchers`): Windows', whatever the route, as
    a reinstall there is run by hand and fails on files in use (:attr:`launchers_refusal`)."""
    commands_taken: tuple[Path, ...] = ()
    """Another program's ``rlx`` or ``relax`` where uv puts this tool's executables
    (``install_route.taken_commands``): the reinstall would replace it without a word, so the
    upgrade refuses while one is there (:attr:`taken_refusal`)."""
    pin_refused: bool = False
    """Whether :attr:`reason` is that ``--version`` cannot pick a release for this route
    (``install_route.pin_refusal``): Homebrew's, a checkout's or a local source's."""
    pin_unmet: str | None = None
    """Why ``--version``'s release may not be installed here, when ``--check`` found so: the
    reinstall's Python, or the uv cutoff, excludes it, or PyPI does not list it. The first
    two are :attr:`reason` too when the route is otherwise one ``aisquare upgrade`` runs;
    an index set up for it may list what PyPI does not."""
    config_defaults_lost: tuple[str, ...] = ()
    """The settings a move back to a release that reads config.toml whole
    (:data:`LAST_WHOLE_CONFIG` and earlier) takes from that release's defaults, not this
    one's, as the file says nothing of them: ``accounts.pick default (here headroom)``."""
    env_files_dropped: tuple[str, ...] = ()
    """The roles bound to a file (``RoleLaunchProfile.env_files``) that a move back to a
    release before :data:`FIRST_ENV_FILES` ignores, each with its variables:
    ``reviewer (GH_TOKEN)``."""
    tools_regained: tuple[str, ...] = ()
    """The roles a move back to a release up to :data:`LAST_ARGS_ONLY_DENY` launches with
    tools their safety list denies here, each with those tools:
    ``reviewer (Edit, NotebookEdit, Write)``."""
    home_move: str | None = None
    """What is left of a move of this home that has begun (:func:`home_move_left`), in words;
    ``None`` for any other home, one from before 0.10.2 too: no update moves it (0.10.8)."""
    home_refusal: str | None = None
    """Why this rlx cannot finish the move that has begun, when it cannot (its journal)."""
    home_busy: tuple[str, ...] = ()
    """What the move pauses on this home and resumes after it, said in rlx's words, grouped
    and de-duplicated, with no command (``home_migration.WhatPauses.said``, 0.10.2.1): read
    only when there is a move to make (the reviewer's m7 on #31)."""
    home_blocked: str | None = None
    """What the move cannot pause, in plain words: the move is refused for it."""
    tray: bool = False
    """Whether the reinstall adds the ``tray`` extra this install lacks
    (``install_route.tray_to_add``), on a route the upgrade runs: with a newer release, as
    every upgrade of a PyPI uv tool does (#34); with none, alone (:attr:`tray_only`). Only
    where the tray would show once added (``install_route.tray_could_run``)."""

    @property
    def runnable(self) -> bool:
        return self.reason is None

    @property
    def tray_only(self) -> bool:
        """Whether the run installs nothing newer and adds the ``tray`` extra: the release that
        runs, reinstalled with it, unpinned as every upgrade is (PL15). An install 0.10.1's
        upgrade moved to this release kept only the extras it had, so it has no tray icon."""
        return self.tray and self.target is None and self.update_available is False

    @property
    def backwards(self) -> bool:
        """Whether this run moves to a release older than the one running (``--version``)."""
        return self.target is not None and install_route.is_newer(self.current, self.target) is True

    @property
    def fleet_warning(self) -> str | None:
        """What upgrading now costs the live fleet agents, or ``None`` when none runs.

        Uninstall refuses while they run, because the program their hooks call goes
        for good. Here it goes only while ``uv tool install --force`` recreates the
        environment, so it is said, in the plan and in the question, rather than
        refused: stopping the fleet costs every session in it, and the window is
        seconds (review of #257).
        """
        if not self.live_agents:
            return None
        count = len(self.live_agents)
        return (
            f"{count} fleet agent{'s are' if count != 1 else ' is'} running "
            f"({', '.join(self.live_agents)}): a hook {'they fire' if count != 1 else 'it fires'} "
            "while the install is being replaced fails, and that turn's board update is lost. "
            f"To be safe, stop {'them' if count != 1 else 'it'} first: {fleet_shutdown()}"
        )

    @property
    def remote_warning(self) -> str | None:
        """What upgrading now costs the Remote on in another process, or ``None`` when none is.

        Said, as :attr:`fleet_warning` is, rather than refused, which uninstall does: the
        install is away only while it is replaced. Its process keeps the release it started
        with, and what it has not imported yet it imports from the new one (follow-up of
        #259)."""
        if self.remote is None:
            return None
        return (
            f"Remote is on ({self.remote}): while the install is being replaced, its page and "
            f"what phones ask of it can fail, and after that it runs {self.current} over the new "
            f"install's files until it is started again. To be safe, turn it off first: "
            f"{remote_off()}"
        )

    @property
    def asqs_refusal(self) -> str | None:
        """Why the upgrade will not run while :attr:`asqs` do, or ``None`` when none does; else
        while :attr:`launchers` wait (:attr:`launchers_refusal`), or another program's command
        is in the way (:attr:`taken_refusal`)."""
        return asqs_refusal("upgrade", self.asqs) or self.launchers_refusal or self.taken_refusal

    @property
    def launchers_refusal(self) -> str | None:
        """Why the reinstall cannot run while :attr:`launchers` wait, or ``None``."""
        return launchers_refusal("upgrade", self.launchers)

    @property
    def taken_refusal(self) -> str | None:
        """Why the reinstall will not run over :attr:`commands_taken`, or ``None`` when
        nothing is."""
        return taken_refusal("upgrade", self.commands_taken)

    @property
    def config_warning(self) -> str | None:
        """What a move back reads differently in config.toml, or ``None`` when nothing.

        This release's file holds only what the user changed, over defaults built in; a
        release up to :data:`LAST_WHOLE_CONFIG` reads it with its own defaults instead, so
        the settings the file leaves to today's defaults change with the move (review of
        #261, M2). Said, as :attr:`fleet_warning` is, rather than refused: nothing is lost,
        and the way forward again reads the file as before.
        """
        if not self.config_defaults_lost:
            return None
        first = self.config_defaults_lost[0].split()[0]
        return (
            f"{self.target} reads config.toml without this release's defaults under it, so "
            f"what your file leaves to them takes {self.target}'s there: "
            f"{', '.join(self.config_defaults_lost)}. Your own settings read the same in "
            f"both; to keep one of these there, set it after the move (`{prog.word()} config "
            "set "
            f"{first} …`)"
        )

    @property
    def env_files_warning(self) -> str | None:
        """What a move back costs the roles bound to a file, or ``None`` when it costs none.

        A release before :data:`FIRST_ENV_FILES` ignores the keys its config does not know,
        so such a role launches there with whatever value the launching shell has: for a
        reviewer bound to a token that cannot push, often one that can. 0.8.1 refuses an
        unreadable file to prevent exactly that, and the move back said nothing of it
        (review of #259, round 2). Said, as :attr:`fleet_warning` is, rather than refused:
        the bindings stay in config.toml for the way forward again.
        """
        if not self.env_files_dropped:
            return None
        one = len(self.env_files_dropped) == 1
        return (
            f"{self.target} predates `team bind --env-file` (new in {FIRST_ENV_FILES}) and "
            f"ignores {'that binding' if one else 'those bindings'}: "
            f"{', '.join(self.env_files_dropped)} would launch there with whatever value the "
            "launching shell has, such as a GH_TOKEN that can push. The "
            f"{'binding stays' if one else 'bindings stay'} in config.toml, read again from "
            f"{FIRST_ENV_FILES} on"
        )

    @property
    def tools_warning(self) -> str | None:
        """What a move back costs the roles whose safety list denies tools, or ``None``.

        Here a role's safety list is its own (``harness.RoleProfile.denied_tools``: the
        reviewer's Edit, Write and NotebookEdit), and the config leaves the reviewer's
        ``extra_args`` empty. A release up to :data:`LAST_ARGS_ONLY_DENY` denies a role only
        what those ``extra_args`` say, so its reviewer would launch able to edit the tree it
        reviews (#280). Said, as :attr:`env_files_warning` is, rather than refused: the fix
        is one ``config set``, which reads the same in both.
        """
        if not self.tools_regained:
            return None
        one = len(self.tools_regained) == 1
        role, _, tools = self.tools_regained[0].partition(" (")
        names = " ".join(tools.rstrip(")").split(", "))
        whose = "its" if one else "each role's"
        return (
            f"{self.target} denies a role only the tools its extra_args name, which your "
            f"config leaves without them: {', '.join(self.tools_regained)} would launch there "
            f"with {'those tools' if one else 'theirs'}. To keep them denied there, add the "
            f"deny to {whose} extra_args before the move (`{prog.word()} config set "
            f"fleet.roles.{role}.extra_args '--disallowedTools={names}'`)"
        )

    @property
    def home_warning(self) -> str | None:
        """What a move back to a release before ``services.home_migration.FIRST_RELEASE``
        costs a home in the new layout (#31, the manager's condition 7): it keeps its home in
        ``~/.aisquare``, laid out as before, and finds no store there. ``None`` for any other
        run."""
        from aisquare.services import home_migration

        if self.target is None or not self.backwards:
            return None
        if install_route.is_newer(home_migration.FIRST_RELEASE, self.target) is not True:
            return None
        if paths.home_layout() != paths.NEW:
            return None
        return home_migration.DOWNGRADE_GAP

    @property
    def store_warning(self) -> str | None:
        """What a move back to a release before :data:`FIRST_ACCOUNT_RANK` keeps and loses of
        this home's store, or ``None`` for any other run.

        That release opens the store this one migrated as it is, every row of it kept, and
        what this one added stays for the way forward again. What it writes there that this
        one reads elsewhere is the cost: the accounts' order, kept here in its own table, so
        a reorder or a new default made there is not read again, and an account added there
        ranks last (R3 of 0.10.0, F5: the move back said nothing of either). Said, as
        :attr:`config_warning` is, rather than refused."""
        if self.target is None or not self.backwards:
            return None
        if install_route.is_newer(FIRST_ACCOUNT_RANK, self.target) is not True:
            return None
        said = (
            f"{self.target} opens this home's store as it is and keeps every row, agent and "
            f"setting; but an account order or default you set while on {self.target} is not "
            "kept when you upgrade again, and an account you add there is ranked last"
        )
        # That release numbers its own accounts by the legacy agent's slots alone, so one it
        # adds may take another agent's account's number (seq 11271, #100).
        from aisquare.core import claude_accounts as accounts_core

        try:
            others = sorted(
                {
                    accounts_core.agent_label(account.agent)
                    for account in accounts_core.all_managed_accounts()
                    if not accounts_core.kind(account.agent).legacy_slots
                }
            )
        except OSError:
            others = []
        if others:
            said += (
                "; it may give it the number of "
                f"{accounts_core.with_article(' or '.join(others))} account, which this "
                "release then lists last and asks which you mean"
            )
        return said

    @property
    def command(self) -> str:
        return install_route.command_line(self.argv)

    @property
    def latest_version(self) -> str | None:
        return self.latest.version if self.latest is not None else None

    @property
    def destination(self) -> str:
        """Where the upgrade goes, for a person: a version, or what ``@latest`` means."""
        # Not "the latest release": a recorded setting may pick another (`resolution`).
        return self.target or self.latest_version or "the release uv picks"

    @property
    def update_available(self) -> bool | None:
        """Whether PyPI has something newer; ``None`` when PyPI could not say."""
        return newer_release(self.latest_version, self.current)

    @property
    def up_to_date(self) -> bool:
        """Nothing to install: the pin is what runs, or nothing newer is published and the
        install has every extra it should (:attr:`tray_only` is something to install).

        A running version AHEAD of PyPI's (a pre-release, a mirror) is up to
        date here — moving it would be a downgrade, and a downgrade is only ever
        done by asking for one with ``--version``.
        """
        if self.target is not None:
            return install_route.same_version(self.target, self.current)
        return self.update_available is False and not self.tray


@dataclass(frozen=True)
class HookRefresh:
    """One recorded hook site, re-connected by the new install — or why not."""

    config_dir: Path
    ok: bool
    error: str | None = None
    hooks_off: Path | None = None
    """:attr:`HookSite.hooks_off`: rewritten, but switched off there."""
    agent: str = HOOK_AGENT
    review: bool = False
    """Whether the rewrite changed a definition the agent runs only once trusted (Codex's
    ``/hooks``) and its record of that trust could not be made (:func:`_trusted`): it now
    asks for them to be reviewed again (:func:`_definition`)."""


@dataclass(frozen=True)
class HomeMove:
    """What the move of an old home did (``services.home_migration``): its lines for a person,
    or why it did not move (``problem``), the home then as it was."""

    moved: bool
    lines: tuple[str, ...] = ()
    problem: str | None = None
    rolled_back: bool = True
    """Whether a move that stopped left the home as it was (else the next run finishes it)."""
    payload: dict[str, Any] | None = None
    """What ``move-home --json`` answered, for ``upgrade --json``."""
    resumed: tuple[str, ...] = ()
    """What the move paused and brought back (0.10.2.1), said once each: after a move, on the
    new home; after one that was refused or rolled back, on the old."""


@dataclass(frozen=True)
class UpgradeReport:
    """What an upgrade did. ``problem`` is set when the new version could not be confirmed."""

    plan: UpgradePlan
    exit_code: int
    version: str | None = None
    """What the install reports afterwards, asked in a new process, also after a failed
    install; ``None`` when it could not say."""
    problem: str | None = None
    hooks: tuple[HookRefresh, ...] = ()
    notes: tuple[str, ...] = ()
    home: HomeMove | None = None
    """The home's move, when the plan had one (:attr:`UpgradePlan.home_move`)."""
    tray_problem: str | None = None
    """Why the ``tray`` extra was not added, in a run that moved the home all the same with
    the release kept (:func:`_moves_the_home_anyway`); ``None`` otherwise."""
    behind: bool = False
    """Whether :attr:`problem` is only that PyPI's index had not caught up with a release
    minutes old when the wait for it ended (:func:`_wait_for_pypi`): nothing failed here."""
    service_left: str | None = None
    """What there is to say of the service when a failed install left no rlx to start it again
    with: the person starts it, after the command that brings rlx back."""

    @property
    def installed(self) -> bool:
        """Whether the installer itself reported success."""
        return self.exit_code == 0

    @property
    def upgraded(self) -> bool:
        """Whether a NEW process reports the version this upgrade was for, with what it was for:
        the tray's add too, for a tray-only run."""
        return (
            self.installed
            and self.problem is None
            and self.tray_problem is None
            and self.version is not None
        )


def newer_release(latest: str | None, current: str) -> bool | None:
    """Whether ``latest`` is something newer than ``current``; ``None`` when there is no
    ``latest``. Two versions this cannot order are told apart by their text, so a release
    named in a way it does not read is still offered. The one rule
    :attr:`UpgradePlan.update_available` and asq's release check (``services.updates``) ask.
    """
    if latest is None:
        return None
    newer = install_route.is_newer(latest, current)
    return (latest.strip() != current.strip()) if newer is None else newer


def latest_release() -> install_route.LatestRelease:
    """PyPI's newest release for THIS install, asked as ``aisquare upgrade --check`` asks it
    (:func:`_latest_for`): asq's daily release check, which must not be a second lookup with
    rules of its own (``services.updates``)."""
    return _latest_for(install_route.detect())


def upgrade_plan(
    target: str | None = None,
    *,
    check: bool = False,
    known_latest: install_route.LatestRelease | None = None,
) -> UpgradePlan:
    """Decide what ``aisquare upgrade`` would do. Reads only; starts nothing.

    PyPI is asked only when its answer is used: by ``--check``, and by a run
    that targets the latest release on a route that runs. A refused route is
    refused offline, and a pin needs no lookup; ``--check`` with one also says
    whether the reinstall's Python can take it.

    ``known_latest`` is an answer already in hand (asq's release check, which asked
    :func:`latest_release`), taken where a run for the latest release would ask PyPI: asq's
    update dialog builds its plan with it, offline, and asks nothing twice.
    """
    if target is not None:
        pinned = install_route.version_argument(target)
        if pinned is None:
            raise InvalidVersion(target)
        target = pinned
    route = install_route.detect()
    reason = install_route.not_automated(route)
    pin_refused = False
    if target is not None and not install_route.same_version(target, __version__):
        # The pin is what was asked: a route's reason for the newest says how to get that.
        # The version that runs is nothing to do, on every route (a later review of #257).
        refusal = install_route.pin_refusal(route, target)
        if refusal is not None:
            reason, pin_refused = refusal, True
    latest: install_route.LatestRelease | None = None
    pin_unmet: str | None = None
    if check or (reason is None and target is None):
        known = known_latest if target is None else None
        latest = known if known is not None else _latest_for(route, target)
        if target is not None:
            pin_unmet = _pin_unmet(route, target, latest)
        # uv refuses a pin its Python or its cutoff excludes, and the run named it again
        # (review of #257's fixes). A route aisquare does not run keeps its own reason and
        # command (a later review). Not a pin PyPI does not list: `uv tool install` also
        # reads an index its receipt does not record (uv.toml, UV_INDEX_URL), as
        # `_as_recorded` says, and that index may list it (round 20).
        if not latest.pin_unlisted:
            reason = reason or pin_unmet
    refresh: tuple[HookSite, ...] = ()
    left: tuple[HookSite, ...] = ()
    dropped: tuple[str, ...] = ()
    live: tuple[str, ...] = ()
    fleet_error: str | None = None
    remote: str | None = None
    asqs: tuple[str, ...] = ()
    lost: tuple[str, ...] = ()
    regained: tuple[str, ...] = ()
    if reason is None:
        refresh, left = refresh_sites(route.facts)
        if target is not None:
            # upgrade() leaves the hooks alone on a move back to a release before
            # `agents refresh-hooks`, so the plan must not promise a re-connect: the plan,
            # its --json, the question and the report agree (review of #257). Said once,
            # here, with the remedy: a note in the report said it again. So are a Codex
            # home's on a move back to a release with no Codex hooks.
            refresh, held = _held_by_target(refresh, target)
            left = (*left, *held)
        if target is not None and reads_config_whole(target):
            lost = _config_defaults_lost()
        if target is not None and lacks_env_files(target):
            dropped = _env_file_bindings()
        if target is not None and denies_by_extra_args_only(target):
            regained = _tools_regained()
        live, _unlistened, fleet_error = running_fleet()
        remote = running_remote()
        asqs = running_asqs()
    home_move, home_refusal = home_move_left()
    home_busy, home_blocked = _running_on_home() if home_move is not None else ((), None)
    return UpgradePlan(
        route=route,
        current=__version__,
        target=target,
        latest=latest,
        pin_refused=pin_refused,
        pin_unmet=pin_unmet,
        argv=tuple(install_route.upgrade_argv(route, target, current=__version__)),
        env=install_route.installer_env(route),
        reason=reason,
        refresh=refresh,
        left=left,
        live_agents=live,
        fleet_error=fleet_error,
        remote=remote,
        asqs=asqs,
        launchers=running_launchers(),
        commands_taken=install_route.taken_commands(route),
        config_defaults_lost=lost,
        env_files_dropped=dropped,
        tools_regained=regained,
        home_move=home_move,
        home_refusal=home_refusal,
        home_busy=home_busy,
        home_blocked=home_blocked,
        tray=(
            reason is None
            and install_route.tray_to_add(route)
            and not (home_move is not None and _tray_not_added_here(__version__))
        ),
    )


TRAY_NOT_ADDED_KEY = "updates.tray_not_added"
"""``ui_state``: the release whose add of the ``tray`` extra failed in a run that left the home's
move unfinished (review of #748, MAJOR 2). While something of that move is left, the plan
finishes it alone (:func:`_tray_not_added_here`): a retry never reinstalls first. Once it is
finished, the add is offered again, as a press of its own."""


def record_tray_not_added(version: str) -> None:
    """Remember that ``version``'s add of the tray failed with its home not moved
    (:data:`TRAY_NOT_ADDED_KEY`). Never raises: a store that will not take it costs one more
    reinstall at the next press, never the run's own report."""
    try:
        with store_session() as store:
            store.set_ui_state(TRAY_NOT_ADDED_KEY, version)
    except Exception:
        return


def _tray_not_added_here(version: str) -> bool:
    """Whether :func:`record_tray_not_added` said ``version``. Read with a plain ``query_only``
    connection, as :func:`_live_fleet_agents` reads the fleet: the plan writes nothing. A store
    that cannot answer says no."""
    database = paths.db_path()
    try:
        if not database.is_file() or database.stat().st_size == 0:
            return False
        connection = sqlite3.connect(str(database), timeout=2.0)
    except (OSError, sqlite3.Error):
        return False
    try:
        connection.execute("PRAGMA query_only = ON")
        row = connection.execute(
            "SELECT value FROM ui_state WHERE key = ?", (TRAY_NOT_ADDED_KEY,)
        ).fetchone()
    except sqlite3.Error:
        return False
    finally:
        connection.close()
    return row is not None and install_route.same_version(str(row[0]), version)


def home_move_left() -> tuple[str | None, str | None]:
    """``(left, refusal)``: what is left of a move of this home that has begun, in words, and why
    this rlx cannot finish it; both ``None`` where none has. Reads only.

    A home from before 0.10.2 that nobody asked to move has none: since 0.10.8 no update moves
    it, and nothing offers to (``rlx move-home`` still does)."""
    from aisquare.services import home_change, home_migration

    try:
        found = home_migration.begun_move()
    except home_migration.MigrationRefused as exc:
        return None, exc.reason
    if found is None:
        if home_migration.pause_left() is not None or home_change.switched_by_a_crash():
            # The move was made, and the run that made it stopped before it resumed what it
            # paused (0.10.2.1): the next run of it resumes them.
            return f"{RESUME_LEFT}: {paths.shown(paths.aisquare_home())}", None
        return None, None
    # A run of the move stopped part-way (the tester's N4): the next one finishes it.
    return found.shown, None


RESUME_LEFT = "nothing left to move; resumes what a stopped move paused"
""":func:`home_move_left`'s words for a home whose move was made by a run that stopped
before it resumed what it paused (0.10.2.1): the next run of the move resumes them."""


def _running_on_home() -> tuple[tuple[str, ...], str | None]:
    """What the home's move would pause now (``home_migration.what_pauses``), the service left
    out (every move stops it), said in rlx's words; and what it cannot pause, the first of
    them, for which it is refused."""
    from aisquare.services import home_migration

    try:
        # The move made, its run stopped before it resumed (RESUME_LEFT): the next run pauses
        # nothing and resumes what that one paused, which is what is said (#758's tester).
        left = home_migration.pause_left() if home_migration.begun_move() is None else None
        if left is not None:
            return tuple(home_migration.resumes_said(left)), None
        found = home_migration.what_pauses(but_the_service=True)
    except Exception as exc:
        return (), f"whether anything runs on the home could not be told ({exc})"
    return tuple(found.said()), found.blocked[0] if found.blocked else None


def move_home_here(*, progress: Callable[[str], None] | None = None) -> HomeMove:
    """Finish the home's move that has begun by THIS install (``rlx move-home``): what ``rlx
    upgrade`` does when the release is already the latest. Since 0.10.2.1 in a process of its
    own, detached (:func:`_run_the_mover`): it pauses what runs on the home, the app's own
    window among what it may stop."""
    return _run_the_mover(selfcli.argv_for([]), pauses=True, progress=progress)


def move_home_in(
    script: Path, *, version: str | None = None, progress: Callable[[str], None] | None = None
) -> HomeMove:
    """Finish the home's move that has begun by the NEW install, in a process of its own:
    ``<script> --json move-home``, as the hook refresh runs it (:func:`_refresh`). Its answer is
    one JSON object; anything else is said as the problem, and the home is then whatever that
    run left, which its journal says (a re-run finishes or rolls it back). An install of
    :data:`FIRST_PAUSING_MOVE` or later (``version``) pauses what runs and resumes it after,
    as the run that asked for the upgrade agreed to."""
    pauses = version is not None and install_route.is_newer(FIRST_PAUSING_MOVE, version) is False
    return _run_the_mover([str(script)], pauses=pauses, progress=progress, new_install=True)


MOVER_POLL_SECONDS = 0.2
"""How often :func:`_run_the_mover` looks at the mover's log and whether it ended."""


def _run_the_mover(
    command: Sequence[str],
    *,
    pauses: bool,
    progress: Callable[[str], None] | None = None,
    new_install: bool = False,
) -> HomeMove:
    """Run ``<command> --json move-home`` DETACHED (:func:`_spawn_mover`): in a session (a
    process group on Windows) of its own, never this process's child in a terminal, a pane or
    a tmux server, so it survives what it stops (0.10.2.1: the app's window may be a pane on
    rlx's own tmux server). Its output goes to a log beside the home (never a pipe, whose
    reader may go), which is followed here: each line it says handed to ``progress``, its
    answer the last JSON object in it. Followed for :data:`HOME_MOVE_TIMEOUT_SECONDS` at most;
    past it the move goes on by itself, which is said."""
    from aisquare.services import home_migration

    whose = "the new install's move" if new_install else "the move"
    argv = [*command, "--json", "move-home", *(["--yes", "--progress"] if pauses else [])]
    log = home_migration.mover_log_path(os.getpid())
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "wb") as out:
            child = _spawn_mover(argv, out)
    except OSError as exc:
        return HomeMove(
            False,
            problem=f"{whose} could not be started ({exc.strerror or exc})",
            rolled_back=paths.unfinished_home_move() is None,
        )
    finished, text = _follow_the_mover(child, log, progress)
    # Whether the home is as it was is read from the home, never from what the run said: a
    # run killed at its timeout says nothing, and its journal says where it stopped (the
    # reviewer's m2 on #31).
    as_it_was = paths.unfinished_home_move() is None
    if not finished:
        return HomeMove(
            False,
            problem=(
                f"{whose} is still running after {HOME_MOVE_TIMEOUT_SECONDS / 60:.0f} minutes: "
                f"it goes on by itself, and writes what it does to {log}"
            ),
            rolled_back=as_it_was,
        )
    with contextlib.suppress(OSError):
        log.unlink()
    payload = _last_json_object(text)
    code = child.returncode
    if payload is None:
        said = _reason_line(text, "") or f"exit {code}"
        return HomeMove(
            False,
            problem=f"{whose} answered nothing readable ({said})",
            rolled_back=as_it_was,
        )
    resumed = tuple(str(one) for one in payload.get("resumed") or [])
    if code != 0 or payload.get("error"):
        message = str(payload.get("message") or payload.get("error") or "it stopped")
        return HomeMove(
            False,
            problem=message.removeprefix("the home was not moved: "),
            rolled_back=as_it_was,
            payload=payload,
            resumed=resumed,
        )
    if not payload.get("moved"):
        return HomeMove(False, payload=payload)
    moved = home_migration.Moved(
        old_root=Path(str(payload.get("old_home", ""))),
        new_root=Path(str(payload.get("home", ""))),
        named=bool(payload.get("in_place")),
        backup=Path(str(payload.get("backup", ""))),
        copied=[str(one) for one in payload.get("keychain_copied") or []],
        notes=[str(one) for one in payload.get("notes") or []],
        left=[str(one) for one in payload.get("left") or []],
        linked=bool(payload.get("linked")),
        cache_dropped=bool(payload.get("cache_dropped")),
        resumed=list(resumed),
        finished_earlier=bool(payload.get("finished_earlier")),
    )
    return HomeMove(
        True, tuple(home_migration.said_of_move(moved)), payload=payload, resumed=resumed
    )


def _spawn_mover(argv: Sequence[str], out: IO[bytes]) -> subprocess.Popen[bytes]:
    """The one place the home's mover is started (``core.spawn.SEAMS``): ``argv`` detached from
    this process, its output appended to ``out``. On POSIX in a session of its own
    (``start_new_session``), so a hangup or a kill of this terminal's, this pane's or this tmux
    server's process group never reaches it; on Windows in a process group of its own with no
    console (``CREATE_NEW_PROCESS_GROUP``, ``DETACHED_PROCESS``), so a Ctrl+C or a closed
    console window never reaches it. Without any agent's tracing identity or fleet row: the
    mover pauses the fleet, and is none of its agents. The suite replaces this
    (``tests/conftest.py::no_real_mover``)."""
    from aisquare.core import spawn

    env = spawn.untraced_env()
    env.pop("AISQUARE_FLEET_AGENT", None)
    return subprocess.Popen(list(argv), **mover_spawn_options(out, env))


def mover_spawn_options(out: IO[bytes], env: Mapping[str, str]) -> dict[str, Any]:
    """How :func:`_spawn_mover` starts the mover, by platform (a test reads it for both)."""
    options: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": out,
        "stderr": subprocess.STDOUT,
        "close_fds": True,
        "env": dict(env),
        "cwd": str(Path.home()),
    }
    if sys.platform == "win32":
        options["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200) | getattr(
            subprocess, "DETACHED_PROCESS", 0x8
        )
    else:
        options["start_new_session"] = True
    return options


def _follow_the_mover(
    child: Any, log: Path, progress: Callable[[str], None] | None
) -> tuple[bool, str]:
    """Follow the mover's log until it ends: whether it did within the time allowed, and all
    it wrote. Each whole line that is not its JSON answer is handed to ``progress`` as it
    comes."""
    deadline = _mover_clock() + HOME_MOVE_TIMEOUT_SECONDS
    seen = 0
    text = ""
    while True:
        ended = child.poll() is not None
        with contextlib.suppress(OSError):
            text = log.read_bytes().decode("utf-8", errors="replace")
        whole = text[: text.rfind("\n") + 1] if "\n" in text else ""
        for line in whole[seen:].splitlines():
            if progress is not None and line.strip() and _last_json_object(line) is None:
                progress(line)
        seen = max(seen, len(whole))
        if ended:
            for line in text[seen:].splitlines():
                if progress is not None and line.strip() and _last_json_object(line) is None:
                    progress(line)
            return True, text
        if _mover_clock() >= deadline:
            return False, text
        _mover_sleep(MOVER_POLL_SECONDS)


def _mover_clock() -> float:
    return time.monotonic()


def _mover_sleep(seconds: float) -> None:
    time.sleep(seconds)


def _last_json_object(stdout: str) -> dict[str, Any] | None:
    """The last line of ``stdout`` that is a JSON object, or ``None``."""
    for line in reversed(stdout.splitlines()):
        try:
            loaded: Any = json.loads(line)
        except ValueError:
            continue
        if isinstance(loaded, dict):
            return loaded
    return None


def _pin_unmet(
    route: install_route.InstallRoute, target: str, latest: install_route.LatestRelease
) -> str | None:
    """Why uv would refuse ``--version``'s ``target`` here, from the lookup, or ``None``."""
    if latest.pin_unlisted:
        return f"PyPI lists no {DISTRIBUTION} {target}"
    if latest.pin_after_cutoff:
        held = install_route.cutoff(route) or "--exclude-newer"
        return f"your uv cutoff ({held}) excludes {target}, uploaded after it"
    if latest.pin_requires is None:
        return None
    # A uv tool's reinstall restates its Python; another route's need not run on this one.
    runs = "this install's upgrade runs on" if route.receipt is not None else "this install runs on"
    return (
        f"{target} requires Python {latest.pin_requires}, and {runs} Python "
        f"{install_route.reinstall_python(route)}; installing it needs a Python that meets "
        f"{latest.pin_requires}"
    )


def lacks_refresh_hooks(release: str) -> bool:
    """Whether ``release`` predates ``agents refresh-hooks`` (:data:`REFRESH_HOOKS`), so the
    install it makes cannot rewrite the hooks without re-importing CLAUDE.md. Decided on the
    release, not on the direction: from 0.8.1, a move back to 0.8.0 left every site and
    advised `agents connect` (review of #257)."""
    return install_route.is_newer(FIRST_REFRESH_HOOKS, release) is True


def lacks_watch_restart(release: str) -> bool:
    """Whether ``release`` predates ``watch --restart`` (:data:`FIRST_WATCH_RESTART`), where it
    is no such option: a watcher is restarted there with ``--stop``, then ``--detach``."""
    return install_route.is_newer(FIRST_WATCH_RESTART, release) is True


def lacks_the_service(release: str) -> bool:
    """Whether ``release`` predates ``rlx service`` (:data:`FIRST_SERVICE`): its login item
    would run ``service run --at-login`` there, exit 2 on "No such command", and be started
    again by the OS every few seconds at every login (review of #33, M1)."""
    return install_route.is_newer(FIRST_SERVICE, release) is True


def lacks_the_app_entry(release: str) -> bool:
    """Whether ``release`` predates rlx's app entry (:data:`FIRST_APP_ENTRY`, AE1): the entry
    would run ``app-entry open`` there, which it does not have."""
    return install_route.is_newer(FIRST_APP_ENTRY, release) is True


def _no_app_entry_for(app_entry: ModuleType, release: str) -> str | None:
    """A move back to a release before the app entry takes every home's away, as it does the
    login items (:func:`_no_login_item_for`): clicked, it would run a command that release does
    not have. Said in words when there was one; never fails the upgrade."""
    # ``app_entry`` is passed in, imported before the installer swapped the package: the
    # release being moved back to has no such module (review of #875, C1 of #8830).
    try:
        gone = app_entry.remove_files(app_entry.ours_everywhere())
        app_entry.forget(gone.files)
    except Exception as exc:  # the release is in place either way
        return f"rlx's app entry could not be taken away ({exc}): {release} cannot open from it"
    if gone.not_removed:
        why = app_entry.not_removed_words(gone)
        return f"rlx's app entry could not be taken away ({why}): {release} cannot open from it"
    if not gone.files:
        return None
    return f"rlx's app entry was taken away from your apps: {release} cannot open from it"


def lacks_agent_hooks(agent: str, release: str) -> bool:
    """Whether ``release`` has no hooks for ``agent`` to write: one up to the adapter's
    ``capabilities.hookless_through`` (Codex's 0.8.2). Claude Code's have been there since
    before ``upgrade`` (:func:`lacks_refresh_hooks` is that release's question)."""
    through = get_adapter(agent).capabilities.hookless_through
    if through is None:
        return False
    return install_route.is_newer(release, through) is False


def _held_by_target(
    sites: tuple[HookSite, ...], target: str
) -> tuple[tuple[HookSite, ...], tuple[HookSite, ...]]:
    """Which of ``sites`` the install of ``target`` re-connects, and the rest, each left
    with why: a release with no hooks for the site's agent (:func:`lacks_agent_hooks`), or
    one before ``agents refresh-hooks`` (:func:`lacks_refresh_hooks`)."""
    kept: list[HookSite] = []
    held: list[HookSite] = []
    for site in sites:
        if lacks_agent_hooks(site.agent, target):
            held.append(_left_without_agent_hooks(site, target))
        elif lacks_refresh_hooks(target):
            held.append(_left_by_move_back(site, target))
        else:
            kept.append(site)
    return tuple(kept), tuple(held)


def reads_config_whole(release: str) -> bool:
    """Whether ``release`` reads config.toml as it stands, without the system defaults under
    it: :data:`LAST_WHOLE_CONFIG` and earlier."""
    return install_route.is_newer(release, LAST_WHOLE_CONFIG) is False


def _config_defaults_lost() -> tuple[str, ...]:
    """Each setting a release that :func:`reads_config_whole` reads otherwise
    (:attr:`UpgradePlan.config_defaults_lost`); none when the config cannot be read, which
    says nothing either way."""
    try:
        config = load_config()
    except Exception:
        return ()
    return tuple(
        f"{key} {theirs} (here {ours})"
        for key, ours, theirs in defaults_a_whole_file_reader_lacks(config)
    )


def denies_by_extra_args_only(release: str) -> bool:
    """Whether ``release`` denies a role only the tools its ``extra_args`` name, with no
    safety list of the role's own: :data:`LAST_ARGS_ONLY_DENY` and earlier."""
    return install_route.is_newer(release, LAST_ARGS_ONLY_DENY) is False


def _tools_regained() -> tuple[str, ...]:
    """Each role whose safety-listed tools a release that :func:`denies_by_extra_args_only`
    hands back, with those tools (:attr:`UpgradePlan.tools_regained`): what the role denies
    here as its own, less ``allow_tools`` and less what its ``extra_args`` deny, which that
    release denies too. None when the config cannot be read, which says nothing either way.
    """
    try:
        fleet = load_config().fleet
    except Exception:
        return ()
    regained: list[str] = []
    for role, settings in sorted(fleet.roles.items()):
        profile = harness.profile_of(role)
        if profile is None:
            continue
        kept, _rest = split_denied_tools(settings.extra_args)
        tools = set(profile.denied_tools) - set(settings.allow_tools) - kept
        if tools:
            regained.append(f"{role} ({', '.join(sorted(tools))})")
    return tuple(regained)


def lacks_env_files(release: str) -> bool:
    """Whether ``release`` predates ``env_files`` bindings (:data:`FIRST_ENV_FILES`), whose
    keys its config then ignores."""
    return install_route.is_newer(FIRST_ENV_FILES, release) is True


def _env_file_bindings() -> tuple[str, ...]:
    """Each role bound to a file, with its variables (:attr:`UpgradePlan.env_files_dropped`);
    none when the config cannot be read, which says nothing either way."""
    try:
        profiles = load_config().team.profiles
    except Exception:
        return ()
    return tuple(
        f"{role} ({', '.join(sorted(profile.env_files))})"
        for role, profile in sorted(profiles.items())
        if profile.env_files
    )


def _left_by_move_back(site: HookSite, target: str) -> HookSite:
    """``site`` left as it is by a move back to ``target``, a release that
    :func:`lacks_refresh_hooks`, with the command that rewrites its hooks for that release."""
    # Run after the move, by ``target``: a release that predates refresh-hooks predates the rlx
    # rename too, and answers only to aisquare (tests/test_program_name.py keeps it).
    rewrite = install_route.command_line(
        ["aisquare", "agents", "connect", site.agent, "--config-dir", str(site.config_dir)]
    )
    why = (
        f"{target} predates `agents refresh-hooks` (new in {FIRST_REFRESH_HOOKS}): the move "
        f"back leaves the hooks as they are; `{rewrite}` rewrites them for {target}"
    )
    return HookSite(site.config_dir, site.programs, why, agent=site.agent)


def _left_without_agent_hooks(site: HookSite, target: str) -> HookSite:
    """``site`` left as it is by a move back to ``target``, which has no hooks for its agent
    (:func:`lacks_agent_hooks`): they then run a program that does not know them, so the
    command that takes them out is named, to run before the move."""
    # Run before the move, by this install: the word hints print.
    remove = install_route.command_line(
        [prog.word(), "agents", "disconnect", site.agent, "--config-dir", str(site.config_dir)]
    )
    why = (
        f"{target} has no {agent_label(site.agent)} hooks: the move back leaves them as they "
        f"are, and they fail in every {agent_label(site.agent)} session there — take them out "
        f"first with `{remove}`"
    )
    return HookSite(site.config_dir, site.programs, why, agent=site.agent)


def _held_back(route: install_route.InstallRoute) -> str | None:
    """Why PyPI's newest may not be what uv takes for this install, or ``None``.

    The settings its uv receipt records that may change the release (``UvReceipt.holds``),
    named as recorded, or that the receipt could not be read. Nothing more is claimed:
    review after review found each finer account of WHY false for some combination of uv
    settings (#257).
    """
    receipt = route.receipt
    if receipt is not None and receipt.unreadable is not None:
        return f"this install's uv receipt could not be read ({receipt.unreadable})"
    if receipt is None or not receipt.holds:
        return None
    return f"this install's uv settings can hold releases back ({', '.join(receipt.holds)})"


def _cutoff_alone(route: install_route.InstallRoute) -> bool:
    """Whether a global uv cutoff is the only such setting: the one case PyPI's upload times
    answer, measured with real uv (:func:`_latest_for`)."""
    holds = route.receipt.holds if route.receipt is not None else ()
    return bool(holds) and set(holds) <= {"exclude-newer", "exclude-newer-span"}


def _latest_for(
    route: install_route.InstallRoute, pin: str | None = None
) -> install_route.LatestRelease:
    """PyPI's newest release, pre-releases counted when this install's upgrade takes them
    (``install_route.takes_prereleases``); under a global uv cutoff alone, the newest
    uploaded before it; never one the reinstall's Python cannot take. Under any other
    setting that can hold a release back, PyPI's word says nothing about what uv takes, so
    it is not asked (:func:`_held_back`). With ``pin``, whether that Python can take it.

    Taken as the target under a cutoff, PyPI's newest failed the unchanged version uv
    rightly left as §3.9.1's silent no-op; then, not asked, every run and --check found
    something to do, and each reinstall changed nothing (#257).
    """
    why = _held_back(route)
    before = None
    if why is not None:
        if _cutoff_alone(route):
            before = install_route.cutoff_time(route, datetime.now(UTC))
        if before is None:
            return install_route.LatestRelease(None, f"PyPI was not asked: {why}")
    # The Python the reinstall runs on, which uv reads each Requires-Python for; the rest
    # only when asked for.
    asked: dict[str, Any] = {"python": install_route.reinstall_python(route)}
    if install_route.takes_prereleases(route, __version__):
        asked["prereleases"] = True
    if before is not None:
        asked["uploaded_before"] = before
    if pin is not None:
        asked["pin"] = pin
    found = install_route.fetch_latest(**asked)
    if before is None or found.version is None:
        return found
    return replace(found, cutoff=install_route.cutoff(route))


def runs_this_install(binary: agent_core.HookBinary, found: install_route.Facts) -> bool:
    """Whether a hook's program is THIS install — the one being upgraded.

    A console script counts when it IS one of this environment's scripts or a
    link into them: the installer's hooks name ``~/.local/bin/aisquare``'s
    target, and a hand-written hook may name the link itself. ``python -m
    aisquare`` counts when its interpreter sits in this environment's ``bin``,
    compared by directory because every venv's ``python`` resolves to one base
    interpreter.
    """
    if binary.module_form:
        return agent_core.dir_identity(binary.program.parent) == agent_core.dir_identity(
            found.executable.parent
        )
    program = agent_core.dir_identity(binary.program)
    prefix = agent_core.dir_identity(found.prefix)
    return program == prefix or prefix in program.parents


def _refresh_candidates(agent: str) -> list[Path]:
    """The directories whose ``agent`` hooks an upgrade may rewrite: those THIS home
    connected (``agents.json``), and every account home of the agent's under this home
    (:func:`_account_homes`), which only aisquare makes. Not a retired one
    (``<n>.removed-<stamp>``): `refresh-hooks` records the home it writes as connected,
    and a removed account would come back as a connection."""
    slots = [home for slot, home in _account_homes(get_adapter(agent)) if not _retired(slot)]
    return [*agent_core.connected_dirs(agent), *slots]


def refresh_sites(found: install_route.Facts) -> tuple[tuple[HookSite, ...], tuple[HookSite, ...]]:
    """Which recorded hook sites the upgraded install re-connects, and which it leaves.

    Every agent's (:func:`hook_agents`), and only directories THIS home connected
    (``agents.json``) or made (an account home, :func:`_refresh_candidates`) — a
    directory found on disk was never this home's to rewrite — and only those that still
    carry aisquare hooks: an operator who removed them by hand did not ask for them
    back. A site whose hooks run ANOTHER install of aisquare that is still on
    disk is left alone and named, because re-connecting it would quietly move a
    developer's hooks off the checkout they chose and onto this release. A
    program that is gone is not another install: those hooks fail every
    session, and re-connecting is the fix.
    """
    refresh: list[HookSite] = []
    left: list[HookSite] = []
    seen: set[tuple[str, Path]] = set()
    sites = [(name, path) for name in hook_agents() for path in _refresh_candidates(name)]
    for agent, directory in sites:
        key = (agent, agent_core.dir_identity(directory))
        if key in seen:
            continue
        seen.add(key)
        binaries, error = hook_binaries(directory, agent)
        if error is not None:
            left.append(HookSite(directory, reason=error, agent=agent))
            continue
        if not binaries:
            continue
        programs = tuple(str(binary.program) for binary in binaries)
        # Whether it STARTS, as the plugin's launcher asks (agent_core.starts): a script whose
        # `#!` Python is gone exists, and was left as "another install", failing every
        # session (a later review of #257). Its os.path checks, not Path's: on 3.11 to 3.13
        # those raise PermissionError for a directory this user cannot enter, and upgrade
        # crashed. A program that cannot start counts as gone, and re-connecting is the fix.
        foreign = next(
            (
                b
                for b in binaries
                if agent_core.starts(b.program) and not runs_this_install(b, found)
            ),
            None,
        )
        unwritable = agents_service.settings_unwritable(directory / settings_name(agent))
        if foreign is not None:
            left.append(
                HookSite(
                    directory,
                    programs,
                    f"its hooks run {foreign.program}, another install of rlx",
                    agent=agent,
                )
            )
        elif unwritable is not None:
            # Planned, it failed in the new install after a good upgrade, which then
            # exited 1 and kept asq closed; the remedy it printed failed the same way
            # (review of #257). The hooks name the tool path the reinstall keeps.
            left.append(
                HookSite(directory, programs, _cannot_rewrite(agent, unwritable), agent=agent)
            )
        else:
            # Rewritten all the same, as `agents connect` does: they run once the key goes.
            # Said, because the plan and the report called such a site re-connected, where
            # connect and init now say it is not (sweep of #257).
            off = agent_core.hooks_off(agent, directory)
            refresh.append(HookSite(directory, programs, hooks_off=off, agent=agent))
    return tuple(refresh), tuple(left)


def refresh_recorded() -> tuple[tuple[HookRefresh, ...], tuple[HookSite, ...]]:
    """Rewrite, in THIS install, the hooks of every site an upgrade re-connects
    (:func:`refresh_sites`), and say which it left and why: ``agents refresh-hooks
    --recorded``.

    The one-line installer's upgrade is ``uv tool install --force`` and then ``init``, which
    wires the config dir sessions from its shell read and no account slot. A fleet launch loads
    no plugin, so a slot's own settings.json hooks are what its agents run, and they kept the
    release before's: 0.10.0's session end with no ``timeout``, cut off at 1.5 s (R26a, the
    final review of #503, M1). ``aisquare upgrade`` and asq's *Update* rewrite them from the
    new install (:func:`_refresh`, a process each); the installer runs this, which IS the new
    install, once. The sites and their verdicts are the upgrade's own: only those this home
    connected or made, still carrying our hooks, not one another install of aisquare runs,
    and other tools' hooks and an operator's longer timeout kept (``agents_service
    .refresh_hooks``)."""
    refresh, left = refresh_sites(install_route.facts())
    done: list[HookRefresh] = []
    for site in refresh:
        before = _definition(site)
        try:
            written = agents_service.refresh_hooks(site.agent, site.config_dir)
        except (KeyError, ValueError, OSError) as exc:  # AgentFileUnreadableError is a ValueError
            done.append(HookRefresh(site.config_dir, False, str(exc), agent=site.agent))
            continue
        if not written:
            said = f"{site.agent} has no hooks for rlx to write"
            done.append(HookRefresh(site.config_dir, False, said, agent=site.agent))
            continue
        after = _definition(site) if before is not None else None
        review = after is not None and after != before and not _trusted(site)
        done.append(
            HookRefresh(
                site.config_dir, True, hooks_off=site.hooks_off, agent=site.agent, review=review
            )
        )
    return tuple(done), left


def _cannot_rewrite(agent: str, why: str) -> str:
    """Why a site whose hooks are ours is left: aisquare may not write its settings file."""
    return f"its {settings_name(agent)} cannot be rewritten: {why}"


#: A ``"command": "…"`` pair in settings.json text, found without parsing the JSON.
_COMMAND_FIELD = re.compile(r'"command"\s*:\s*"((?:[^"\\]|\\.)*)"')


def lenient_hook_commands(text: str) -> list[str]:
    """The aisquare hook commands in settings.json ``text``, valid JSON or not.

    Claude Code reads its settings more forgivingly than ``json.loads``: a
    Latin-1 byte or a trailing comma need not stop it running the hooks inside.
    So whether a file holds OUR hooks is decided from every ``"command"`` value
    in it, matched as text, each judged by the same matcher ``connect`` uses.
    """
    found: list[str] = []
    for match in _COMMAND_FIELD.finditer(text):
        try:
            command = json.loads(f'"{match.group(1)}"')
        except ValueError:
            command = match.group(1)
        if isinstance(command, str) and agent_core.hook_binary(command) is not None:
            found.append(command)
    return found


#: Byte-order marks a hand-saved settings.json may start with: PowerShell 5.1 writes
#: UTF-16, Notepad has written UTF-8 with a BOM.
_BOMS = ((b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16"), (b"\xef\xbb\xbf", "utf-8-sig"))


def lenient_text(raw: bytes) -> str:
    """``raw`` as text for :func:`lenient_hook_commands`: by its BOM, else UTF-8 with
    replacement characters, so no byte stops the search for our commands."""
    for bom, codec in _BOMS:
        if raw.startswith(bom):
            return raw.decode(codec, errors="replace")
    return raw.decode("utf-8", errors="replace")


def settings_unreadable(directory: Path, agent: str = HOOK_AGENT) -> str | None:
    """Why the aisquare hooks in ``directory`` cannot be read or rewritten, or ``None``.

    ``hook_commands`` reads a file it cannot parse as one with no hooks (#247),
    which is right for doctor and wrong for a step that has to act on the hooks.
    A site is named, with its reason, when:
    - its settings file (``agent``'s: :func:`settings_name`) cannot be read at all,
      which may hide hooks; or
    - it holds aisquare hook commands (:func:`lenient_hook_commands`) in a file
      that is not UTF-8, not valid JSON, or not an object with a ``hooks``
      object, or, for an agent whose hooks file is refused rather than rewritten in
      another shape (Codex's, ``agent_core.hooks_shape_strict``), one with an event that
      is not an array. The agent may still run those hooks, and this CLI cannot
      rewrite that file safely.
    A file that cannot be parsed but holds nothing of ours is not this
    command's business (review of #254).
    """
    name = settings_name(agent)
    settings = directory / name
    if paths.names_no_home(settings):
        return None  # a home this machine does not have holds no file (agent_core.present)
    # One read, "missing" split out. An exists() first raised PermissionError on 3.11 to
    # 3.13 for a directory this user cannot enter, and answers False on 3.14, passing it
    # as one with no hooks; either broke the promise above (review of #257). "Missing" is
    # agent_core's one notion of it, a symlink loop included, so this reader and the
    # doctor agree that such a directory is gone (review of #257).
    try:
        raw = regular_files.read_regular(settings)
    except OSError as exc:
        if agent_core.nothing_there(exc):
            return None
        return f"its {name} could not be read ({exc})"
    problem: str | None = None
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError as exc:  # UnicodeDecodeError is one
        problem = f"cannot be read as UTF-8 JSON ({exc})"
    else:
        hooks = data.get("hooks", {}) if isinstance(data, dict) else None
        if not isinstance(hooks, dict):
            problem = "is not a JSON object with a hooks object"
        elif agent_core.hooks_shape_strict(agent) and any(
            not isinstance(groups, list) for groups in hooks.values()
        ):
            problem = "has a hooks event that is not an array"
    if problem is None or not lenient_hook_commands(lenient_text(raw)):
        return None
    # Said by upgrade's plan and by uninstall's: both act on the hooks by rewriting the
    # file, so the ending names that, not either command's verb (review of #257).
    return f"its {name} holds rlx hooks but {problem}, so rlx cannot rewrite it safely"


def hook_binaries(
    directory: Path, agent: str = HOOK_AGENT
) -> tuple[list[agent_core.HookBinary], str | None]:
    """The distinct programs ``directory``'s aisquare hooks for ``agent`` run — or why it
    could not be read.

    The one reader for upgrade's refresh and uninstall's plan. A settings file
    this user cannot read, or that is not UTF-8, is a reason (:func:`settings_unreadable`),
    and so is anything else the read raises: one bad file must not stop the work
    on every other directory, and must never pass for a directory with no hooks.
    """
    unreadable = settings_unreadable(directory, agent)
    if unreadable is not None:
        return [], unreadable
    try:
        commands = agent_core.hook_commands(agent, directory)
    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        # RuntimeError: pathlib's, for a recorded `~olduser/.claude` (sweep of #257).
        return [], f"its {settings_name(agent)} could not be read ({exc})"
    binaries: list[agent_core.HookBinary] = []
    for command in commands:
        binary = agent_core.hook_binary(command)
        if binary is not None and binary not in binaries:
            binaries.append(binary)
    return binaries, None


def hooks_stuck(
    directory: Path, agent: str = HOOK_AGENT
) -> tuple[list[agent_core.HookBinary], str | None]:
    """The programs ``directory``'s aisquare hooks for ``agent`` run, and why they cannot be
    taken out of it, or ``None`` when they can: :func:`hook_binaries`' reason, else, for
    hooks that are there, a settings file this user may not write.

    The one rule for uninstall's plan and for `agents disconnect`
    (``agents_service.access``): disconnect asked only the first half and ended in a
    PermissionError traceback on a read-only settings.json holding the hooks, the
    home-manager shape, which the doctor's own fixes sent people to (review of #257).
    """
    binaries, error = hook_binaries(directory, agent)
    if error is None and binaries:
        unwritable = agents_service.settings_unwritable(directory / settings_name(agent))
        if unwritable is not None:
            error = _cannot_rewrite(agent, unwritable)
    return binaries, error


PYPI_LAG_TRIES = 5
PYPI_LAG_SECONDS = 8.0
"""How often, and how many seconds apart, an upgrade asks again for a release minutes old
(:func:`_wait_for_pypi`): install.sh's ``PYPI_LAG_TRIES`` and ``PYPI_LAG_SECONDS``, held equal by
the tests."""


def _lag_sleep(seconds: float) -> None:
    time.sleep(seconds)


INSTALL_AGAIN_TRIES = 2
INSTALL_AGAIN_SECONDS = 1.5
"""How often, and how long after, the installer is run again when it stopped partway."""


def _held_in(prefix: Path) -> frozenset[str]:
    """The files of the install in ``prefix``, but Python's cache, which whatever runs from it
    writes and replaces at any time."""
    return frozenset(
        os.path.join(folder, name)
        for folder, _below, names in os.walk(prefix)
        if os.path.basename(folder) != "__pycache__"
        for name in names
    )


def _install_until_whole(
    plan: UpgradePlan, run: Callable[[], int], *, say: Callable[[str], None]
) -> int:
    """``run`` (the installer), and again, at most :data:`INSTALL_AGAIN_TRIES` times, while it
    fails with files of the old install gone; its last exit code.

    uv removes the old install before it makes the new one, and stops with "Directory not empty"
    when a hook or a status line an agent runs from it writes a cache file into a folder being
    removed (UP1): rlx was then gone. The same command mends that. A failure that removed
    nothing (no network, a version no index has: uv resolves first) left the release that runs
    in place, and another run would only fail again. Told by the files, not by the version the
    install reports: one that lost only some may still answer."""
    held = _held_in(plan.route.facts.prefix)
    code = run()
    for tried in range(INSTALL_AGAIN_TRIES):
        if code == 0 or held <= _held_in(plan.route.facts.prefix):
            break
        if not tried:
            say("the install stopped partway, as it can while agents use rlx. Trying again")
        _lag_sleep(INSTALL_AGAIN_SECONDS)
        code = run()
    return code


def _pypi_may_trail(
    plan: UpgradePlan, ran: install_route.InstallRoute, version: str | None
) -> bool:
    """Whether uv's success at ``version`` may be PyPI's index trailing its JSON: the run was
    for the latest release, PyPI named one newer than what uv installed, and no setting only
    uv's own receipt records (:func:`_newly_recorded`) explains it. Not below the release that
    ran, which is a failure whatever the index has (:func:`_verify`)."""
    latest = plan.latest_version
    return (
        plan.target is None
        and not plan.tray_only
        and version is not None
        and latest is not None
        and install_route.is_newer(latest, version) is True
        and install_route.is_newer(plan.current, version) is not True
        and not _newly_recorded(plan, ran)
    )


@dataclass(frozen=True)
class _Waited:
    """What :func:`_wait_for_pypi` left: the receipt, version and problem of uv's last run, and
    ``behind``, why the release is still not here when PyPI has not caught up, in words."""

    ran: install_route.InstallRoute
    version: str | None
    problem: str | None
    behind: str | None = None


def _wait_for_pypi(
    plan: UpgradePlan, first: _Waited, *, install: Callable[[], int], say: Callable[[str], None]
) -> _Waited:
    """Run the upgrade again once PyPI's index has the release its JSON named, for up to about a
    minute (install.sh's ``wait_for_pypi``).

    In the minutes after a release PyPI's JSON names it while the index uv installs from still
    serves only the one before: uv then succeeds at that one, and the upgrade ended in "the
    upgrade did not take effect". The index is asked first (``install_route.index_serves``) and
    uv run again only where it has the release, or does not answer: each run replaces the
    install, and a hook an agent fires meanwhile is lost. So uv gets one run at an index that
    has the release: when it succeeds there and still does not move, that is no lag, waiting
    mends nothing, and its problem stands with that said. Ctrl-C ends the wait, never the
    upgrade: what it stopped is started again and it says where things stand."""
    latest, now = plan.latest_version or "", first
    trailing = f"PyPI is still catching up with {latest}, which came out moments ago"
    unsure = f"uv could not get {latest} from PyPI yet, which may still be catching up with it"
    behind = unsure
    say(
        f"uv installed {first.version}, not {latest}: PyPI may still be catching up with a "
        "release this new. Trying again for up to a minute"
    )
    for _ in range(PYPI_LAG_TRIES):
        try:
            _lag_sleep(PYPI_LAG_SECONDS)
            serves = install_route.index_serves(latest)
        except KeyboardInterrupt:
            break
        if serves is False:
            behind = trailing
            continue
        failed = install() != 0
        ran = _as_recorded(plan.route)
        version, problem = _verify(plan, ran)
        now = _Waited(ran, version, problem)
        if not _pypi_may_trail(plan, ran, version):
            return now
        if serves and not failed:
            has_it = f"{problem}, although PyPI's index has {latest}" if problem else None
            return replace(now, problem=has_it)
        behind = unsure
    return replace(now, behind=behind)


def service_back_after_refusal(
    plan: UpgradePlan, service: Any, *, say: Callable[[str], None]
) -> str:
    """The rlx service after an upgrade that gave up waiting for it to stop
    (:attr:`UpgradeRefused.stopping`): it took the quit request, so it ends once it is done, and
    nothing else starts it again where it does not start at login. Waited for a little longer,
    then started again on the release that runs, as nothing was installed; what to say of it.
    Ctrl-C ends this wait too, and what it leaves stopped is said as when the wait runs out."""
    from aisquare.core import instances
    from aisquare.services import service_host

    name = f"the {service_host.SERVICE}"
    say(f"waiting for {name} to finish, to start it again")
    try:
        gone = instances.wait_gone(service, SERVICE_BACK_WAIT_SECONDS)
    except KeyboardInterrupt:
        gone = False
    if not gone:
        return f"{name} (pid {service.pid}) was asked to stop and has not finished" + (
            prog.shell_advice(f"; once it has, start it again: {prog.words('service', 'start')}")
        )
    return _start_the_service_again(service_host, plan, plan.current)


SERVICE_BACK_WAIT_SECONDS = 30.0
"""How long :func:`service_back_after_refusal` waits, past the stop's own wait."""


def _the_service_renews_it(version: str) -> bool:
    """Whether the rlx service runs on ``version`` and looks after the watcher an older release
    started: from an SSH login on a Mac, as which it was started just now too, it leaves that."""
    from aisquare.core import login_session
    from aisquare.services import service_host

    try:
        service = service_host.running_service()
        here = login_session.remote_session() is not True
        return here and service is not None and install_route.same_version(service.version, version)
    except Exception:
        return False


def _watcher_left(watch: ModuleType, version: str | None) -> str | None:
    """That the fleet's watcher, started before the upgrade, keeps the release it started with,
    and how to restart it; ``None`` when none runs or it runs ``version`` already, as one the
    home's move started again does, and where the service that runs now on ``version`` puts one of
    its own in its place (``watch.renew``). Never raises."""
    if version is None:
        return None
    try:
        found = watch.watch_status()
        old = found.left_on(version)
    except Exception:
        return None
    if old is None:
        return None
    # The release now installed runs the command, and a move back may be to one without it.
    renews = not install_route.is_newer(FIRST_RENEWS, version)
    by_itself = renews and watch.a_start_replaces(found, version)
    if by_itself and _the_service_renews_it(version):
        return None
    return (
        f"the fleet watcher (pid {found.pid}) still runs {old}"
        + ("; the next start of rlx or its service restarts it" if by_itself else "")
        + prog.shell_advice(
            (", or do it now: " if by_itself else f"; restart it on {release_name(version)}: ")
            + (
                f"`{prog.words('watch', '--stop')}`, then `{prog.words('watch', '--detach')}`"
                if lacks_watch_restart(version)
                else f"`{prog.words('watch', '--restart')}`"
            )
        )
    )


def upgrade(
    plan: UpgradePlan,
    *,
    to_stderr: bool = False,
    progress: Callable[[str], None] | None = None,
    waiting: Callable[[str], None] | None = None,
    noting: Callable[[str], None] | None = None,
) -> UpgradeReport:
    """Run the plan: install, confirm the version in a NEW process, refresh the hooks.

    ``to_stderr`` sends the installer's output to stderr, for ``--json``. ``progress`` is
    handed each step the home's move says as the new install's mover makes it (0.10.2.1): what
    it pauses and resumes, as a move with nothing to install says them (:func:`move_home_here`).
    ``waiting`` is handed what the run waits for, as it starts to: PyPI's index, over a release
    minutes old (:func:`_wait_for_pypi`), or an install to run again
    (:func:`_install_until_whole`). ``noting`` is handed the one note a run ended by Ctrl-C
    has, with no report to carry it: whether the rlx service runs again. Nothing after the
    installer imports anything (see the module docstring); the version check and the hook
    refresh are the new install's own processes. A hook site that fails is reported and the
    rest still run.
    """
    if plan.reason is not None:
        raise UpgradeRefused(plan.reason, plan.command)
    unkept = _keep_the_numbers(plan)
    # Before the installer: nothing is imported after, by these or by what they call.
    from aisquare.services import app_entry, service_host, service_login, watch

    prog.word()  # kept for the process, and read from PATH, where a failed install leaves none
    say = waiting or (lambda _line: None)
    service_ran = _stop_the_service(plan.command)

    def install() -> int:
        try:
            return _install_until_whole(
                plan,
                lambda: install_route.run_installer(plan.argv, env=plan.env, to_stderr=to_stderr),
                say=say,
            )
        except KeyboardInterrupt:
            # Ctrl-C in uv's run ends the upgrade, not the service it stopped.
            if service_ran:
                back = _start_the_service_again(service_host, plan, None)
                if noting is not None:
                    noting(back)
            raise

    # One that did not run is started after too when it starts at login, as the next login
    # would start it, so the tray shows now and not only from that login (SV1). Read before the
    # installer, as everything this process reads of the service is.
    at_login = not service_ran and service_login.starts_at_login()
    # Or with no item yet, nothing chosen on the default home, where it is on by default (SV2).
    by_default = not service_ran and not at_login and service_login.on_by_default()
    # Into a release with no service, its login item goes first: there it would run a command
    # that release does not have at every login, and nothing there could take it away (M1).
    item_said, taken = _no_login_item_for(service_login, plan.target or plan.latest_version)
    code = install()
    tray_problem: str | None = None
    behind: str | None = None
    if code != 0:
        # Asked too: uv resolves before it replaces anything (measured, uv 0.12.19), so a
        # run it could not resolve, as under a cutoff that excludes even the release that
        # runs, leaves that release installed, and no reinstall from nothing is needed.
        kept, _ = _installed_version(plan)
        if not _moves_the_home_anyway(plan, kept):
            if taken is not None and (kept is None or not lacks_the_service(kept)):
                # The move did not happen: what was taken away for it comes back as it was.
                item_said = _put_the_login_items_back(service_login, taken) or item_said
            service_said = (
                _start_the_service_again(service_host, plan, kept) if service_ran else None
            )
            left = service_ran and kept is None and service_host.running_service() is None
            return UpgradeReport(
                plan,
                exit_code=code,
                version=kept,
                problem=f"{plan.argv[0]} exited {code}",
                notes=tuple(note for note in (item_said, None if left else service_said) if note),
                service_left=service_said if left else None,
            )
        # Only the tray's add failed, the release that runs kept: its home still moves.
        tray_problem = f"{plan.argv[0]} exited {code}"
    ran = _as_recorded(plan.route)
    if tray_problem is not None:
        version, problem = kept, None
    else:
        version, problem = _verify(plan, ran)
        if _pypi_may_trail(plan, ran, version):
            waited = _wait_for_pypi(plan, _Waited(ran, version, problem), install=install, say=say)
            ran, version, problem, behind = (
                waited.ran,
                waited.version,
                waited.problem,
                waited.behind,
            )
        if problem is not None and _moves_the_home_anyway(plan, version):
            # uv said yes and its receipt still lacks the extra: the same, the release kept.
            tray_problem, problem = problem, None
    # The login items first, by what is in place now (S2, #33): into a release with no service,
    # the item goes; where the installer said yes but the release in place has the service (one
    # other than asked for, or this one still), what was taken away for the move comes back as
    # it was (reviewer of #33, round 4).
    if version is not None and lacks_the_service(version):
        item_said = item_said or _no_login_item_for(service_login, version)[0]
    elif version is not None and taken is not None:
        item_said = _put_the_login_items_back(service_login, taken) or item_said
    # And rlx's app entry (AE1), which a release before it cannot open.
    entry_said = (
        _no_app_entry_for(app_entry, version)
        if version is not None and lacks_the_app_entry(version)
        else None
    )
    if problem is not None:
        if version is not None and not lacks_the_service(version):
            _refresh_the_login_item(plan)
        service_said = _start_as_set(
            service_host, plan, version, ran=service_ran, at_login=at_login, by_default=by_default
        )
        said = tuple(note for note in (item_said, entry_said, service_said) if note)
        return UpgradeReport(
            plan,
            exit_code=code,
            version=version,
            problem=behind or problem,
            notes=said,
            behind=behind is not None,
        )
    home = None
    if plan.home_move is not None and not plan.backwards:
        # The new install moves the home after it said its version, while the service is still
        # stopped and before any hook is rewritten (#31): the service then starts on the home
        # where it now is, and the sites are read again at their new places.
        home = move_home_in(
            _new_install_script(plan.route.facts), version=version, progress=progress
        )
    if version is not None and not lacks_the_service(version):
        # Only ever refreshed, never made (design #1875), by the install now in place, as its
        # hooks are: a new path to rlx, a new PATH, and after the home moved (#31), the home
        # where it now is.
        _refresh_the_login_item(plan)
    moved = home is not None and home.moved
    service_said = _start_as_set(
        service_host,
        plan,
        version,
        ran=service_ran,
        at_login=at_login,
        by_default=by_default,
        moved=moved,
    )
    notes: list[str] = [note for note in (item_said, entry_said, service_said) if note]
    latest = plan.latest_version
    moved_elsewhere = latest is not None and not install_route.same_version(version or "", latest)
    pypis = plan.latest is not None and plan.latest.cutoff is None
    unseen = _newly_recorded(plan, ran)
    now = f" — its uv settings now record: {', '.join(unseen)}" if unseen else ""
    if behind is not None:
        # Moved, but not all the way: a release between the two, with the latest on its way.
        notes.append(f"{behind}. Run the same upgrade again in a minute to get it")
    elif plan.target is None and version is not None and moved_elsewhere and (pypis or unseen):
        # Not why: "your package index served" named an index that had served the newer one,
        # and "newest" was false where a setting picks (`resolution = "lowest"`).
        python = plan.latest.for_python if plan.latest is not None else None
        which = f"PyPI's latest for Python {python}" if python else "PyPI's latest"
        held = f"{which} is {latest}; " if pypis else ""
        notes.append(f"{held}uv picks {version} here{now}")
    if not (plan.tray_only and install_route.same_version(version or "", plan.current)):
        # Not after the tray alone: those processes run the release in place (PL15).
        notes.append(
            f"rlx, `{prog.word()} serve` and `{prog.word()} remote serve` processes that were "
            "already "
            f"running keep {plan.current} until they are restarted"
        )
    if unkept is not None:
        notes.append(unkept)
    if (watcher := _watcher_left(watch, version)) is not None:
        notes.append(watcher)  # the last line, as it names what is left to do
    if version is not None and lacks_refresh_hooks(version):
        # A move back to a release before `agents refresh-hooks`: the plan left every site,
        # each saying so with its remedy.
        return UpgradeReport(plan, exit_code=code, version=version, notes=tuple(notes))
    sites = _sites_after_move(plan) if home is not None and home.moved else plan.refresh
    hooks = tuple(_refresh(site, plan.route.facts) for site in sites)
    return UpgradeReport(
        plan,
        exit_code=code,
        version=version,
        hooks=hooks,
        notes=tuple(notes),
        home=home,
        tray_problem=tray_problem,
    )


def _moves_the_home_anyway(plan: UpgradePlan, version: str | None) -> bool:
    """Whether a run whose add of the tray failed still finishes the home's move (review of
    #748, MAJOR 2): a tray-only run (:attr:`UpgradePlan.tray_only`) with a move that has begun,
    whose install in place answers the release that runs (``version``). The add was all it would
    have installed, so that release is kept, and the move goes ahead by it. Before, the home
    stayed where it was, nothing said so, and every retry reinstalled first."""
    return (
        plan.tray_only
        and plan.home_move is not None
        and not plan.backwards
        and version is not None
        and install_route.same_version(version, plan.current)
    )


def _new_install_script(found: install_route.Facts) -> Path:
    """The new install's console script, as :func:`_refresh` runs it."""
    return found.executable.with_name("aisquare.exe" if found.platform == "win32" else "aisquare")


def _sites_after_move(plan: UpgradePlan) -> tuple[HookSite, ...]:
    """The hook sites :func:`upgrade_plan` would list now that the home moved: the connected
    directories and account homes, at their new places."""
    refresh, _left = refresh_sites(plan.route.facts)
    if plan.target is not None:
        refresh, _held = _held_by_target(refresh, plan.target)
    return refresh


def _no_login_item_for(
    service_login: ModuleType, release: str | None
) -> tuple[str | None, Any | None]:
    """Every home's rlx login item taken away on a move to ``release`` when it has no service
    (:func:`lacks_the_service`), this home's ON choice with it only when its item was there
    and on (``service_login.forget_at_login``); what to say of it, and what was taken away
    (``service_login.Taken``), which an installer that fails puts back."""
    if release is None or not lacks_the_service(release):
        return None, None
    service = service_login.SERVICE
    try:
        taken = service_login.forget_at_login()
    except (service_login.LoginError, OSError) as exc:
        # What was taken away before an item that stayed, kept to put back (NotAllTaken).
        return (
            f"the {service}'s login item could not be taken away ({exc}): {release} has none",
            getattr(exc, "taken", None),
        )
    if not taken.gone:
        return None, taken
    return f"the {service} no longer starts at login: {release} has no {service}", taken


def _put_the_login_items_back(service_login: ModuleType, taken: Any) -> str | None:
    """What :func:`_no_login_item_for` took away, put back as it was after an install that
    failed, which left this release, with its service, in place (review of #33, round 3)."""
    service = service_login.SERVICE
    try:
        said: str | None = service_login.put_back(taken)
    except (service_login.LoginError, OSError) as exc:
        return f"the {service}'s login items, taken away for the move, could not be put back: {exc}"
    return said


def _refresh_the_login_item(plan: UpgradePlan) -> None:
    """The install now in place rewrites the login item that is there (``rlx service refresh``,
    which never makes one), as its own hooks are rewritten by its own process. Best effort:
    an item left as it was still starts the service."""
    command = [str(plan.route.facts.executable), "-P", "-m", "aisquare", "service", "refresh"]
    install_route.run_captured(command, timeout=VERSION_CHECK_TIMEOUT_SECONDS)


def _stop_the_service(command: str) -> bool:
    """Stop the rlx service before the installer replaces the code it runs (#32), as a quit
    request does; whether one ran. :class:`UpgradeRefused` when it will not stop: the upgrade
    replaces nothing under a running service."""
    from aisquare.services import service_host

    try:
        return service_host.stop_service()
    except service_host.ServiceError as exc:
        raise UpgradeRefused(
            f"{exc}: the upgrade replaces nothing under it",
            command,
            stopping=exc.service if isinstance(exc, service_host.StillStopping) else None,
        ) from exc


def _start_as_set(
    service_host: ModuleType,
    plan: UpgradePlan,
    version: str | None,
    *,
    ran: bool,
    at_login: bool,
    by_default: bool = False,
    moved: bool = False,
) -> str | None:
    """The service after an upgrade that put a release in place (SV1): started again when it ran
    before (``ran``), and started now when it did not but starts at login (``at_login``, read
    before the installer), as the next login would start it, so the tray shows now, or is on by
    default with no item yet (``by_default``, SV2), as asq's start would start it. One that
    did not run is started only into a release told to have the service: where the release in
    place has none, or could not be told, nothing is said of it. ``None`` when nothing was to
    do; a service the person turned off stays off. A failed install never asks: it starts again
    only the service it stopped (#2927), whatever its item says, as the upgrade did not happen.

    After the home's move (``moved``), a service that runs was started by the new install's
    mover, which said so: the upgrade stopped it before the installer, and the mover, finding
    none, starts one that starts at login (``home_migration``). Said once, by the move, not again
    here of the same process (coder-tray-extra's #7950)."""
    if moved and service_host.running_service() is not None:
        return None
    if ran:
        return _start_the_service_again(service_host, plan, version)
    if not (at_login or by_default) or version is None or lacks_the_service(version):
        return None
    return _start_the_service_again(service_host, plan, version, ran=False, by_default=by_default)


def _start_the_service_again(
    service_host: ModuleType,
    plan: UpgradePlan,
    version: str | None,
    *,
    ran: bool = True,
    by_default: bool = False,
) -> str:
    """Start the rlx service that :func:`_stop_the_service` stopped (``ran``), or one that did
    not run and starts at login (:func:`_start_as_set`), as a new process of the install now in
    place: what the upgrade says of it.

    On that install's interpreter (``plan.route.facts.executable``, the one the version check
    asks), never this process's: the installer has replaced what this one runs. And only into
    a release that has the service, which that interpreter is asked first: a move back to
    0.10.1 restarted into "No such command" (review of #32, #1717); it stays stopped, said.

    A start that fails, whatever it raises, is said too, with what recovers from it
    (:func:`_to_recover`), and ends nothing: the release is in place either way, and its hooks
    and its report come after (RB1)."""
    command = [str(plan.route.facts.executable), "-P", "-m", "aisquare", "service"]
    asked = install_route.run_captured([*command, "--help"], timeout=VERSION_CHECK_TIMEOUT_SECONDS)
    release, stopped = version or "the release now installed", f"the {service_host.SERVICE}"
    if asked.error is not None:
        said = f"{stopped} stays stopped: {release} could not be asked ({asked.error})"
        return said + _to_recover(plan, version)
    if asked.returncode != 0:
        return f"{stopped} stays stopped: {release} has no {service_host.SERVICE}"
    try:
        service = service_host.start_service(argv=[*command, "run"])
    except Exception as exc:
        why = str(exc)
        if not isinstance(exc, service_host.ServiceError):
            why = f"{type(exc).__name__}: {why}"
        failed: str = service_host.not_started(why, again=ran)
        return failed + _to_recover(plan, version)
    if not ran:
        why = service_host.why_it_runs_now(by_default)
        on = f"on {service.version}"
        return f"the {service_host.SERVICE} runs now (pid {service.pid}), {on}, {why}"
    return f"the {service_host.SERVICE} runs again (pid {service.pid}), on {service.version}"


def _to_recover(plan: UpgradePlan, version: str | None) -> str:
    """How :func:`_start_the_service_again`'s line ends when the service does not run: the
    commands that recover. The service's alone where the release that ran is still in place,
    whose hooks nothing left behind; the hooks' too where it moved, or could not be told.
    Nothing for a release with no service to start (:func:`lacks_the_service`)."""
    if version is not None and lacks_the_service(version):
        return ""
    if version is not None and install_route.same_version(version, plan.current):
        return prog.shell_advice(f"; to recover, run `{prog.words('service', 'start')}`")
    return prog.shell_advice(
        f"; to recover, run `{prog.words('service', 'start')}`, then "
        f"`{prog.words('agents', 'refresh-hooks', '--recorded')}`"
    )


def _keep_the_numbers(plan: UpgradePlan) -> str | None:
    """A move back, before its installer runs, the last of this release's code: every number
    another agent's account holds is kept from the release it moves to
    (``core.claude_accounts.reserve_every_number``), so an account that release adds never
    takes it, whatever build made the account and with no read of the order since (#100's
    reopen 2, A2). Best effort: what could not be kept is said, and the move goes on. ``None``
    for a move forward, a home with Claude Code's accounts alone, and every number kept."""
    if not plan.backwards:
        return None
    from aisquare.core import claude_accounts as accounts_core

    unkept = accounts_core.reserve_every_number()
    if not unkept:
        return None
    return (
        f"{plan.destination} may give an account you add there the number of another agent's "
        f"account, which this release then lists last: its number was not kept, as "
        f"{'; '.join(unkept)}"
    )


def _newly_recorded(plan: UpgradePlan, ran: install_route.InstallRoute) -> list[str]:
    """The settings that can hold releases back which the receipt uv wrote for the run
    records and the plan's receipt did not: from uv's own config, applied to this run."""
    seen = set(plan.route.receipt.holds) if plan.route.receipt is not None else set()
    return [key for key in (ran.receipt.holds if ran.receipt else ()) if key not in seen]


def _as_recorded(route: install_route.InstallRoute) -> install_route.InstallRoute:
    """``route`` with the receipt uv wrote for the install that just ran.

    A cutoff or an index set in uv's own settings (uv.toml, ``UV_EXCLUDE_NEWER``,
    ``UV_INDEX_URL``) applies to that install and is recorded in its receipt, never in
    the one the plan read (measured, uv 0.12.19). Only reads: tomllib and the receipt
    parser are already in memory (see the module docstring).
    """
    try:
        receipt = install_route.read_receipt(route.facts.prefix)
    except OSError:
        receipt = None
    return route if receipt is None else replace(route, receipt=receipt)


def _reason_line(*texts: str) -> str:
    """Why a command failed, whole: from the first text that says anything, the line that
    names the failure, read past Rich's wrapping and box borders. The child writes to a
    pipe, so Rich lays it out at 80 columns, and the last line was a wrapped path's tail
    (``n'``) or a usage box's bottom border (review of #257). A traceback's exception
    line comes with what follows it; this CLI's own ``✗ …`` loses its mark."""
    for text in texts:
        verdict = onboarding.stderr_verdict(text)
        if verdict:
            return verdict.removeprefix("✗ ")
    return ""


def _installed_version(plan: UpgradePlan) -> tuple[str | None, str | None]:
    """``(version, problem)``: what the install in ``plan``'s prefix reports, asked in a NEW
    process, or why it could not say."""
    probe = agent_core.HookBinary(plan.route.facts.executable, module_form=True)
    answer = install_route.run_captured(probe.version_argv(), timeout=VERSION_CHECK_TIMEOUT_SECONDS)
    if answer.error is not None:
        return None, f"the new install could not be started ({answer.error})"
    if answer.returncode != 0:
        said = _reason_line(answer.stderr, answer.stdout) or f"exit {answer.returncode}"
        return None, f"the new install could not be started ({said})"
    found = agent_core.version_in(answer.stdout)
    if found is None:
        return None, "the new install did not report a version"
    return found, None


def _verify(plan: UpgradePlan, ran: install_route.InstallRoute) -> tuple[str | None, str | None]:
    """``(version, problem)`` from asking the NEW install its version in a new process.

    The exit code of the installer is not the evidence: §3.9.1's failure was a
    success code over an unchanged version. So success is a version the new
    process reports — the pin when one was asked for, otherwise any move that is
    not BACK: a downgrade is only done by asking for one with ``--version``. An
    unchanged version is a failure exactly when PyPI said there is something
    newer and the receipt uv wrote for the install that ``ran`` (:func:`_as_recorded`)
    explains nothing the plan had not accounted for: a recorded cutoff the plan had compared
    excused a real no-op as ✓ (#257). Settings only that receipt records
    (:func:`_newly_recorded`), and an unknown latest, make it the release uv picks. A run
    that only adds the tray (:attr:`UpgradePlan.tray_only`) keeps the version, and succeeds
    when that receipt records the extra.
    """
    found, problem = _installed_version(plan)
    if found is None:
        return None, problem
    if plan.target is not None:
        if install_route.same_version(found, plan.target):
            return found, None
        return found, f"{plan.target} was asked for, but the new install reports {found}"
    if install_route.is_newer(plan.current, found):
        # The command asks for this release or newer (install_route._uv_spec), so uv fails
        # rather than resolve below it. Still a failure, never ✓ and asq reopened on a
        # release that may have no `upgrade` of its own (sweep of #257).
        return found, f"the new install reports {found}, which is older than {plan.current}"
    latest = plan.latest_version
    if not install_route.same_version(found, plan.current) or latest is None:
        return found, None
    if plan.tray_only:
        # The release that runs, as asked: what moved is the receipt, which records the tray
        # now, or uv's success changed nothing this run was for (PL15).
        if ran.receipt is not None and install_route.TRAY_EXTRA in ran.receipt.extras:
            return found, None
        return found, (
            f"uv reported success but the install still lacks the {install_route.TRAY_EXTRA} extra"
        )
    if _newly_recorded(plan, ran):
        # A setting in uv's own config (uv.toml, UV_EXCLUDE_NEWER) the plan could not see held
        # it back: what uv picks, said with those settings named (upgrade()'s note).
        return found, None
    return found, (
        f"uv reported success but rlx still reports {found}, not {latest} — "
        "the upgrade did not take effect"
    )


#: What the new install runs per site: ``agents refresh-hooks``, never ``agents
#: connect``, which also re-imports the agent's ``CLAUDE.md`` into memory — on every
#: upgrade it brought back sections the user had removed (review of #251).
REFRESH_HOOKS = ("agents", "refresh-hooks", HOOK_AGENT)
#: The first release with ``agents refresh-hooks``: 0.7.0, on PyPI, has none.
FIRST_REFRESH_HOOKS = "0.8.0"
#: The last release that reads config.toml as it stands: those after lay it over defaults.
LAST_WHOLE_CONFIG = "0.8.0"
#: The first release that reads ``env_files`` (``team bind --env-file``): 0.8.0 ignores it.
FIRST_ENV_FILES = "0.8.1"
#: The first release whose store keeps the accounts' order in a table of its own
#: (``account_rank``, store v50): a release before it orders them by what it writes itself.
FIRST_ACCOUNT_RANK = "0.10.0"
#: The first release with ``rlx service`` (S1) and its login item (S2): a release before it
#: has no command for the item to run, and none to take it away.
FIRST_SERVICE = "0.10.2.dev0"
#: The first release with ``rlx watch --restart`` (FU1).
FIRST_WATCH_RESTART = "0.10.6.dev0"
#: The first release whose start restarts a watcher that an older one left running.
FIRST_RENEWS = "0.10.8.dev0"
#: The first release with rlx's app entry (AE1): a move back to one before it takes it away.
FIRST_APP_ENTRY = "0.10.3.dev0"


def refresh_hooks_argv(agent: str = HOOK_AGENT) -> tuple[str, ...]:
    """:data:`REFRESH_HOOKS` for ``agent``: what the new install runs for one of its sites."""
    return (*REFRESH_HOOKS[:2], agent)


def _definition(site: HookSite) -> str | None:
    """The definition of ``site``'s hooks its agent trusts, for one that runs them only once
    trusted (Codex, ``requires_hook_trust``), else ``None``; ``None`` too when it cannot be
    read. Changed by a refresh whose trust the agent's record could not take (:func:`_trusted`),
    Codex asks for the hooks to be reviewed again in ``/hooks``."""
    if not get_adapter(site.agent).capabilities.requires_hook_trust:
        return None
    try:
        return agent_core.hook_fingerprint(site.agent, site.config_dir)
    except (OSError, ValueError):  # AgentSettingsError is a ValueError
        return None


def _refresh(site: HookSite, found: install_route.Facts) -> HookRefresh:
    """Rewrite one site's hooks BY the new install, so they name the new install.

    The console script beside the interpreter, not ``python -m aisquare``: hooks
    are written for whatever program the refresh ran as, and the module form
    would fall back to whichever ``aisquare`` comes first on PATH. A Codex home's
    whose definition the rewrite changed is said to need review (:func:`_definition`):
    an identical one is not rewritten at all (``agent_core._write_settings``).
    """
    script = _new_install_script(found)
    if not script.exists():
        return HookRefresh(
            site.config_dir, False, f"the new install has no {script}", agent=site.agent
        )
    argv = [str(script), *refresh_hooks_argv(site.agent), "--config-dir", str(site.config_dir)]
    before = _definition(site)
    answer = install_route.run_captured(argv, timeout=HOOK_REFRESH_TIMEOUT_SECONDS)
    if answer.error is not None:
        return HookRefresh(site.config_dir, False, answer.error, agent=site.agent)
    if answer.returncode != 0:
        said = _reason_line(answer.stderr, answer.stdout) or f"exit {answer.returncode}"
        return HookRefresh(site.config_dir, False, said, agent=site.agent)
    after = _definition(site) if before is not None else None
    return HookRefresh(
        site.config_dir,
        True,
        hooks_off=site.hooks_off,
        agent=site.agent,
        review=after is not None and after != before and not _trusted(site),
    )


def _trusted(site: HookSite) -> bool:
    """Whether the agent's own record trusts the hooks the new install's refresh wrote in
    ``site``, which its ``install_hooks`` records (``agents.hook_trust_recorded``, read-only):
    ``False`` where it could not, or a refresh from before it did not, and the agent asks
    again (SMOKE12 O3 of #113)."""
    return agent_core.hook_trust_recorded(site.agent, site.config_dir)


# --- uninstall ---------------------------------------------------------------------------
#
# The ORDER is the design, and every step that can go wrong stops the ones after
# it from removing the means to retry:
#
#   1. refuse while the fleet has live agents — their sessions would keep firing
#      hooks at a program that is about to vanish;
#   2. remove aisquare's hook groups from every Claude Code directory, one
#      directory at a time, each failure recorded and the rest still attempted;
#   3. only when the home STAYS, record in agents.json that nothing is connected;
#   4. with --purge only, delete the home — behind a guard, never through a link;
#   5. LAST, and only when 2-4 all succeeded, hand the process to the package
#      manager. A failure anywhere above keeps the package, so `aisquare
#      uninstall` is still there to run again.
#
# Nothing here goes through `agents_service.disconnect`: it calls set_connected,
# which calls `paths.ensure_home()`, and an uninstall that recreated the home it
# was keeping out of — or had just purged — would be the one place that broke the
# promise that the plan never creates ~/.rlx.

#: Files that make a directory an aisquare home: at least one must be there
#: before --purge deletes anything.
HOME_MARKERS = ("config.toml", "rlx.db", "context.db", "agents.json")


def fleet_shutdown() -> str:
    return f"{prog.word()} fleet shutdown --all --yes"


def fleet_forget() -> str:
    return f"{fleet_shutdown()} --forget"


def remote_off() -> str:
    """How a Remote that is on in another process is turned off (:func:`running_remote`)."""
    return (
        prog.shell_advice(f"press Ctrl-C where `{prog.word()} remote serve` runs, or ")
        + "turn Remote off in that rlx's R panel"
    )


class UninstallRefused(RuntimeError):
    """Uninstall will not start; ``error`` is the machine-readable reason."""

    def __init__(self, message: str, error: str) -> None:
        super().__init__(message)
        self.error = error


@dataclass(frozen=True)
class UninstallPlan:
    """What ``aisquare uninstall`` would do, read before anything is touched.

    Read-only, and it never creates ``~/.rlx``: the store is opened only when
    ``context.db`` already exists, and every other read is a file that is there
    or is not.
    """

    route: install_route.InstallRoute
    hooks: tuple[HookSite, ...]
    """Every agent's config dir holding aisquare hooks, with what they run
    (:attr:`HookSite.agent` says whose)."""
    unreadable: tuple[HookSite, ...]
    """Directories whose hooks cannot be taken out: a settings.json that could not be
    read, which may hold some, or one holding ours that this user may not write."""
    mcp: tuple[LastingInstall, ...]
    """The MCP servers that run aisquare in the agents' own files (each adapter's
    ``lasting_installs``), which uninstall lists and never edits: the agent owns the file,
    and each names the agent's command that removes it."""
    package_argv: tuple[str, ...]
    package_env: dict[str, str]
    package_reason: str | None
    """Why the package step is printed rather than run; ``None`` when it runs."""
    home: Path
    home_exists: bool
    home_entries: tuple[str, ...]
    accounts: tuple[str, ...]
    """The Claude Code logins kept in the home's account slots, described."""
    keychain: bool
    """Whether those logins' tokens live in the macOS Keychain, which a purge leaves."""
    purge: bool
    purge_refusal: str | None
    """Why --purge may not delete the home: it refuses a run with ``purge`` set, and a
    plan without it does not offer --purge for this home."""
    live_agents: tuple[str, ...]
    """Live fleet rows that may still be running: started since this machine last booted,
    on a socket a server may still listen on."""
    unlistened: int
    """Live rows that do not block: no server on their socket, or started before the last
    boot."""
    fleet_error: str | None
    """Why the fleet's live agents could not be counted, when they could not."""
    tmux_unusable: str | None = None
    """Why tmux cannot be used here while :attr:`live_agents` may run (:func:`_tmux_unusable`):
    ``fleet shutdown`` can then stop none of them, and only its ``--forget`` ends their rows
    (round 27 of #257)."""
    unreached: tuple[str, ...] = ()
    """Those of :attr:`live_agents` whose server's socket is gone or could not be asked, or
    has another server on it than the one they were started on: no tmux client reaches
    them, so ``fleet shutdown`` leaves them live, and only its ``--forget`` ends their rows
    (round 27 of #257; follow-up)."""
    taken: tuple[str, ...] = ()
    """Those of :attr:`unreached` whose socket has another server on it: the way back to
    their own server, ``SIGUSR1``, waits until no server answers there, as tmux's handler
    takes the path from whatever listens on it (review of #259, round 3)."""
    listening: tuple[str, ...] = ()
    """The rest of :attr:`live_agents`: a server answers on their socket, so ``--forget``
    leaves them live. Sorted per row, never by subtracting :attr:`unreached` from
    :attr:`live_agents`: a label names its project's folder, and two folders share a name
    (``~/work/api``, ``~/oss/api``), so one ``manager (api)`` unreached hid the other that
    answers (round 29 of #257)."""
    plugins: tuple[LastingInstall, ...] = ()
    """Where an agent enables the aisquare plugin: in a config dir (user scope) or in a
    repository (project and local scope). Uninstall leaves it, as the agent owns it, and
    it keeps running aisquare there: through uvx once the package is gone, which makes the
    home again (review of #257)."""
    plugin_answers: tuple[Path, ...] = ()
    """The files the plugin's launcher keeps its answers about uv and PyPI in
    (:func:`plugin_answers`), each where it or what a launcher cut short left beside it is
    there (:func:`_plugin_answers_there`): outside the home, so named beside it, and
    deleted with --purge (:attr:`deletes_answers`)."""
    app_entry_record: Path | None = None
    """rlx's record of its app entries (AE1, ``app_entry.LEDGER``), where it holds what a purge
    would take (``app_entry.record_held``): outside the home, so named beside it, as the
    plugin's answers are. A plain uninstall keeps it, as it keeps ``config.toml``, so an entry
    the person removed stays removed after a reinstall; --purge takes it
    (:attr:`takes_the_app_entry_record`): the file for a machine-wide run, this home's record
    in it for a named home's (the manager's ruling on #8844)."""
    leads: home_place.Leads | None = None
    """Where the home is, when ``~/.rlx`` leads to a folder the person chose: what a purge takes
    of it, and what it leaves."""
    folders_left: tuple[Path, ...] = ()
    """The homes a move to another folder left behind (``home_place.folders_left``): named, and
    never deleted here."""
    account_homes: tuple[tuple[str, Path], ...] = ()
    """``(agent, home)`` for every account home inside the home whose login :attr:`accounts`
    does not describe (:func:`_account_homes`: a Codex slot's), each with its sign-in: a
    purge deletes them with it."""
    remote: str | None = None
    """The Remote that is on for this home in another process, named (:func:`running_remote`);
    ``None`` when none is. It refuses the run, as a running fleet agent does."""
    asqs: tuple[str, ...] = ()
    """The asq UIs live on this home, named (:func:`running_asqs`). One refuses the run, as a
    Remote on does."""
    launchers: tuple[str, ...] = ()
    """The sessions started with ``aisquare launch`` that wait on their agents, named
    (:func:`running_launchers`). One refuses the run, as an asq does: it holds the program's
    files open, which Windows will not let the uninstall remove."""
    commands_taken: tuple[Path, ...] = ()
    """Another program's ``rlx`` or ``relax`` where uv put this tool's own
    (``install_route.taken_commands``): ``uv tool uninstall`` would delete it with the
    package, so one refuses the run (:func:`taken_refusal`)."""
    key_rules: tuple[Path, ...] = ()
    """The settings files outside the home that a purge takes rlx's rules about an Amazon Ergo
    key out of (``services.key_denies``): the key goes with the home."""
    statuslines: tuple[Path, ...] = ()
    """The config directories whose ``statusLine`` aisquare set (``accounts statusline``,
    #287): removed with the hooks, a wrapped one put back as the user had it, so no status
    line is left naming ``asq-statusline`` once the package is gone."""
    app_entry: tuple[Path, ...] = ()
    """This home's app entry (AE1, ``services.app_entry``): the files rlx wrote that are there,
    each carrying rlx's marker. Taken away with the rest; a later install adds it again."""
    only_home: Path | None = None
    """The home this run keeps to: a home ``RLX_HOME`` or ``AISQUARE_HOME`` names, run without
    ``--all`` (RB3 of 0.10.2, the owner's ruling). It takes away that home's own login item and
    rlx's hooks in the config dirs that home holds (its account slots) or connected (its
    ``agents.json``), and leaves every other home's, the program (other homes may run it) and
    the plugin's answers outside it. ``None``: the whole machine, as the default home's run and
    ``--all`` have it."""
    login_items: tuple[Path, ...] = ()
    """The login items this run takes away, each named in the plan and the question
    (``service_login.items_in_place``)."""
    login_items_kept: tuple[Path, ...] = ()
    """Every other home's login item, which a run kept to :attr:`only_home` leaves."""
    hooks_kept: tuple[HookSite, ...] = ()
    """Directories with rlx's hooks (or a settings file that cannot be read, which may hold
    some) that a run kept to :attr:`only_home` leaves: neither inside that home nor connected
    by it, so another home's or the person's own; or connected by it AND by another home rlx
    found (:func:`_other_homes`), whose hooks they are too, which :attr:`HookSite.reason`
    names (the manager's refinement on RB3, #6110)."""
    shared_unseen: tuple[Path, ...] = ()
    """Directories outside :attr:`only_home` that a run kept to it takes rlx's hooks from: it
    connected them, and no other home rlx can find did, but a home it cannot find (a named one
    with no login item) may have, and would lose its hooks there. Warned of, by name."""

    @property
    def machine_wide(self) -> bool:
        """Whether this run removes rlx from the whole machine (:attr:`only_home`)."""
        return self.only_home is None

    @property
    def removes_package(self) -> bool:
        """Whether this run removes the package itself: a machine-wide run, of an install rlx
        removes (:attr:`package_reason`), with no site that keeps it (:attr:`blocked`)."""
        return self.machine_wide and self.package_reason is None and not self.blocked

    @property
    def package_command(self) -> str:
        return install_route.command_line(self.package_argv)

    @property
    def blocking(self) -> tuple[HookSite, ...]:
        """The ``unreadable`` sites whose hooks keep the package and the home: every one, unless
        this run purges (:attr:`purges`). Every one is then inside the home (an account slot, a
        retired one too), and the purge deletes their hooks with it, as it does a plugin there
        (:attr:`lasting_plugins`) (sweep of #257)."""
        return () if self.purges else self.unreadable

    @property
    def blocked(self) -> bool:
        """Whether some directory's hooks cannot be taken out (:attr:`blocking`). The run then
        keeps the package and the home, which those hooks still call, so the plan, its
        --json and the question say so too (review of #257)."""
        return bool(self.blocking)

    @property
    def purges(self) -> bool:
        """Whether this run deletes the home: --purge, a home the guard lets it delete
        (:attr:`purge_refusal`), and no site outside the home whose hooks cannot be taken
        out, as such a site stops the run before the purge. The plan, its --json, the
        question and :func:`uninstall` all follow this one rule (sweep of #257)."""
        return (
            self.purge
            and self.home_exists
            and self.purge_refusal is None
            and all(self.in_home(site.config_dir) for site in self.unreadable)
        )

    @property
    def deletes_answers(self) -> bool:
        """Whether this run deletes the plugin's answers (:attr:`plugin_answers`): with --purge
        on a home the guard lets it delete, unless a site whose hooks cannot be taken out keeps
        the package (:attr:`blocked`). Not tied to deleting the home: they are outside it, so
        a home already gone is no reason to keep them, and they hold uv's paths and the
        session's PATH (round 27 of #257)."""
        return self.purge and self.purge_refusal is None and not self.blocked and self.machine_wide

    @property
    def takes_the_app_entry_record(self) -> bool:
        """Whether this run takes :attr:`app_entry_record`: with --purge on a home the guard
        lets it delete, unless a site whose hooks cannot be taken out keeps the package
        (:attr:`blocked`), as the plugin's answers (:attr:`deletes_answers`)."""
        return (
            self.app_entry_record is not None
            and self.purge
            and self.purge_refusal is None
            and not self.blocked
        )

    def in_home(self, path: Path) -> bool:
        """Whether ``path`` is inside the home, so a purge deletes it with everything in it."""
        return agent_core.dir_identity(self.home) in agent_core.dir_identity(path).parents

    @property
    def lasting_plugins(self) -> tuple[LastingInstall, ...]:
        """The plugins still enabled after this run: when it purges, not those whose config
        dir is inside the home it deletes (the fleet's account slots, retired ones too),
        which go with it and can run nothing afterwards (review of #257)."""
        if not self.purges:
            return self.plugins
        return tuple(plugin for plugin in self.plugins if not self.in_home(plugin.home))

    @property
    def lasting_mcp(self) -> tuple[LastingInstall, ...]:
        """The MCP registrations still there after this run: when it purges, not those in a
        file inside the home (an account slot's ``.claude.json`` or ``config.toml``), which
        the purge deletes, as it does a plugin there (sweep 2 of #257). Nor a repository's
        own server (:attr:`LastingInstall.shared`) that only files inside the home start
        (:attr:`LastingInstall.asked_in`): the purge deletes them, and every config dir left
        declined it, so no session starts it, and its removal would edit the repository's
        committed file (round 27). ``file`` is the file itself, so the answer is the same
        after the purge as before it."""
        if not self.purges:
            return self.mcp
        return tuple(
            entry
            for entry in self.mcp
            if not self.in_home(entry.file)
            and not (entry.shared and all(self.in_home(path) for path in entry.asked_in))
        )

    @property
    def refusal(self) -> UninstallRefused | None:
        """The reason nothing may start, or ``None``."""
        if self.live_agents:
            count = len(self.live_agents)
            running = (
                f"{count} fleet agent{'s are' if count != 1 else ' is'} running "
                f"({', '.join(self.live_agents)}) — their sessions would keep calling hooks "
                f"that no longer exist."
            )
            if self.tmux_unusable is not None:
                # Not "no tmux, so no server": a server outlives its program leaving PATH.
                # The way out is the operator's word (round 27 of #257), but for a row whose
                # socket answers, which `--forget` leaves live (round 28).
                held = ""
                if self.listening:
                    one = len(self.listening) == 1
                    held = (
                        f" A server answers on the socket of {', '.join(self.listening)}, so "
                        f"{'it is' if one else 'they are'} likely running, and --forget "
                        f"leaves {'its row' if one else 'their rows'} live."
                    )
                forget = ""
                if self.unreached:
                    one = len(self.unreached) == 1
                    forget = (
                        f", or, if {', '.join(self.unreached)} {'is' if one else 'are'} not "
                        f"running, end {'its row' if one else 'their rows'} on your word: "
                        f"{fleet_forget()}"
                    )
                return UninstallRefused(
                    f"{running} tmux is not usable here ({self.tmux_unusable}), so nothing can "
                    f"stop them.{held} Once tmux is usable, run {fleet_shutdown()}{forget}",
                    error="fleet_running",
                )
            unreached = ""
            if self.unreached:
                # `fleet shutdown` cannot reach them, and leaves them live: said, with the
                # two ways on (round 27 of #257). tmux's SIGUSR1 handler unlinks whatever is
                # at the path and binds it, so sent while another server listens there it
                # hands that server's path to the old one, and every agent on it is the one
                # no client reaches: only once no server answers (review of #259, round 3),
                # as `stop`, `shutdown`, `reap` and the doctor say.
                one = len(self.unreached) == 1
                once = ""
                if self.taken:
                    once = (
                        " once no server answers on that socket"
                        if len(self.taken) == len(self.unreached)
                        else f" (for {', '.join(self.taken)}, once no server answers on its socket)"
                    )
                unreached = (
                    f"; it cannot reach {', '.join(self.unreached)}, as the socket "
                    f"{'its' if one else 'their'} tmux server listened on is gone, could not "
                    f"be asked, or has another server on it. If {'it is' if one else 'they are'} "
                    f"still running, send that server SIGUSR1{once}, which makes tmux create "
                    f"its socket again, and run it again; if not, end "
                    f"{'its row' if one else 'their rows'} on your word: {fleet_forget()}"
                )
            return UninstallRefused(
                f"{running} Stop them first: {fleet_shutdown()}{unreached}", error="fleet_running"
            )
        if self.remote is not None:
            # Refused as the fleet is: with the package gone, nothing is left to turn it off,
            # sign its phones out or switch its writes off, and its link and passphrase work
            # for as long as it runs (follow-up of #259).
            return UninstallRefused(
                f"Remote is on ({self.remote}): with rlx gone, nothing could turn it off, "
                f"sign its phones out or switch its writes off, and its link and passphrase "
                f"would work for as long as it runs. Turn it off first: {remote_off()}",
                error="remote_on",
            )
        refused_for_asqs = asqs_refusal("uninstall", self.asqs)
        if refused_for_asqs is not None:
            return UninstallRefused(refused_for_asqs, error="asq_running")
        refused_for_launchers = launchers_refusal("uninstall", self.launchers)
        if refused_for_launchers is not None:
            return UninstallRefused(refused_for_launchers, error="launcher_running")
        # Another program's rlx is at risk only from the package's removal: a run kept to one
        # home leaves the package.
        taken = self.commands_taken if self.machine_wide else ()
        refused_for_taken = taken_refusal("uninstall", taken)
        if refused_for_taken is not None:
            return UninstallRefused(refused_for_taken, error="command_taken")
        if self.purge and self.purge_refusal is not None:
            return UninstallRefused(
                f"--purge will not delete {self.home}: {self.purge_refusal}",
                error="purge_refused",
            )
        lasting = self.lasting_plugins
        fetching = tuple(entry for entry in self.lasting_mcp if entry.fetches)
        # A purge deletes the home, or with the home already gone still the plugin's answers
        # (round 27 of #257); the next session undoing either is the same (round 28).
        purging = self.purges or self.deletes_answers
        if purging and fetching:
            # As a plugin below: the agent's next session starts the server, uvx fetches
            # aisquare, and `aisquare serve` makes the home again (review of #257). One
            # naming the installed program can only fail once the package is gone.
            where = ", ".join(f"{entry.name} in {mcp_place(entry)}" for entry in fetching)
            who = " or ".join(dict.fromkeys(agent_label(entry.agent) for entry in fetching))
            return UninstallRefused(
                f"--purge would not last: the MCP server {where} runs rlx through a "
                f"runner that fetches it, so {who}'s next session starts it and makes "
                f"{self.home} again. Remove it first: "
                f"{'; '.join(entry.remove for entry in fetching)}",
                error="mcp_registered",
            )
        if purging and lasting:
            # A purge the next session undoes is not one: refused like the fleet, with
            # the command that clears the way. A plain uninstall only says so.
            where = ", ".join(plugin_place(plugin) for plugin in lasting)
            who = " or ".join(dict.fromkeys(agent_label(plugin.agent) for plugin in lasting))
            return UninstallRefused(
                f"--purge would not last: the aisquare plugin is enabled in {where}, so "
                f"{who}'s next session there runs rlx and makes {self.home} again. "
                f"Remove the plugin first: {'; '.join(plugin.remove for plugin in lasting)}",
                error="plugin_enabled",
            )
        return None


def plugin_place(plugin: LastingInstall) -> str:
    """Where the aisquare plugin runs: its config dir, or the repository that enables it."""
    if plugin.project is None:
        return str(plugin.home)
    return f"{plugin.project} ({plugin.scope} scope)"


@dataclass(frozen=True)
class HookRemoval:
    """One directory's hooks, removed — or why not."""

    config_dir: Path
    ok: bool
    error: str | None = None
    agent: str = HOOK_AGENT


@dataclass(frozen=True)
class UninstallReport:
    """What uninstall did. ``package_runs`` means the package step comes next, by exec."""

    plan: UninstallPlan
    hooks: tuple[HookRemoval, ...] = ()
    record_error: str | None = None
    """Why agents.json could not be updated, when it could not."""
    purged: bool = False
    purge_error: str | None = None
    answers_deleted: bool = False
    """Whether the plan's answers files were deleted (:attr:`UninstallPlan.deletes_answers`),
    each but those in :attr:`plugin_answers_errors`."""
    plugin_answers_errors: tuple[tuple[Path, str], ...] = ()
    """Each answers file of the plan's that could not be deleted, and why. A cache: said,
    and it fails nothing."""
    app_entry_record_taken: bool = False
    """Whether the plan's :attr:`UninstallPlan.app_entry_record` was taken, unless
    :attr:`app_entry_record_error` says why not (said, and it fails nothing)."""
    app_entry_record_error: str | None = None
    app_entry_removed: tuple[Path, ...] = ()
    """The plan's :attr:`UninstallPlan.app_entry` files taken away."""
    app_entry_left: tuple[tuple[Path, str], ...] = ()
    """Each entry file that could not be taken, and why: said as a note, and it fails nothing
    (the entry stays rlx's, so the next run takes it; RR1's MINOR 1)."""
    key_rules_taken: tuple[Path, ...] = ()
    """Those of the plan's :attr:`UninstallPlan.key_rules` the rules were taken out of."""
    notes: tuple[str, ...] = ()

    @property
    def failed(self) -> bool:
        return any(not hook.ok for hook in self.hooks) or self.purge_error is not None

    @property
    def package_runs(self) -> bool:
        return not self.failed and self.plan.package_reason is None and self.plan.machine_wide


def _user_home() -> Path:
    """The user's home directory (an indirection so tests can name one)."""
    return Path.home()


def _is_link(path: Path) -> bool:
    """A symlink, or on Windows a junction — anything a delete could be led through.

    By its own ``lstat`` (:func:`paths.is_link_or_junction`): a junction by its reparse tag,
    which Python 3.11's ``lstat`` has too, where ``os.path.isjunction`` is 3.12's (JF1).
    Never raises, as ``os.path.islink`` never did: ``Path.is_symlink`` raised
    PermissionError on 3.11 to 3.13 under a folder this user cannot enter (round 19 of #257).
    """
    try:
        return paths.is_link_or_junction(os.lstat(path))
    except (OSError, ValueError):
        return False


def _home_there(home: Path) -> tuple[bool, str | None]:
    """Whether ``home`` is there (a link counts), and why it could not be looked at.

    ``os.lstat`` where ``Path.exists`` and ``is_symlink`` raised PermissionError on 3.11 to
    3.13 under a folder this user cannot enter, and ESTALE or EIO on a network mount, so
    ``uninstall`` ended in a traceback, ``--dry-run`` and ``--json`` too (round 19 of
    #257). A home that cannot be looked at counts as there: nothing says it is gone, so
    the plan keeps it and ``--purge`` refuses it rather than calling it deleted.
    """
    try:
        os.lstat(home)
    except (FileNotFoundError, NotADirectoryError):
        return False, None
    except OSError as exc:
        return True, exc.strerror or str(exc)
    return True, None


def custom_home(home: Path) -> bool:
    """Whether ``$RLX_HOME`` (or ``$AISQUARE_HOME``) moved the home away from where it is by
    default (``~/.rlx``, or an existing ``~/.aisquare``)."""
    if paths.named_home() is None:
        return False
    user = _user_home()
    defaults = {
        agent_core.dir_identity(user / name) for name in (paths.HOME_NAME, paths.OLD_HOME_NAME)
    }
    return agent_core.dir_identity(home) not in defaults


def purge_refusal(home: Path, *, custom: bool) -> str | None:
    """Why ``home`` must not be deleted, or ``None`` when ``--purge`` may delete it.

    Every check is about the one mistake that cannot be undone, a recursive
    delete of the wrong directory:
    - a link (#198 plans links between account slots and ~/.claude, and a
      delete led through one would take the target), unless it is rlx's own, to the folder the
      person keeps the home in: then that folder is asked about, or the link goes alone
      (``home_place.to_delete``);
    - the user's home, or anything above it, or a filesystem root;
    - a directory with none of aisquare's markers;
    - ANY home AISQUARE_HOME moved elsewhere. A directory someone chose can hold
      their own things under names aisquare also uses (``projects/``,
      ``screenshots/``), and no name tells the two apart (review of #253), so
      only ``~/.rlx`` (or ``~/.aisquare``, a home from before 0.10.2) — rlx's by name — is
      ever deleted.
    """
    there, unreachable = _home_there(home)
    if unreachable is not None:
        return f"{home} cannot be looked at ({unreachable})"
    if _is_link(home):
        leads = home_place.to_delete(home)
        if leads is None:
            return f"{home} is a link — delete what it points at by hand if that is what you mean"
        if leads.folder is None:
            return None
        home = leads.folder
    if not there:
        return None
    if not os.path.isdir(home):
        return f"{home} is not a directory"
    resolved = agent_core.dir_identity(home)
    user_home = agent_core.dir_identity(_user_home())
    if resolved == user_home:
        return f"{home} is your home directory"
    if resolved == Path(resolved.anchor):
        return f"{home} is the root of a filesystem"
    if resolved in user_home.parents:
        return f"{home} contains your home directory"
    if not any(os.path.isfile(home / marker) for marker in (*HOME_MARKERS, paths.MARK)):
        return f"{home} holds none of {', '.join(HOME_MARKERS)}, so it is not an rlx home"
    if custom:
        return (
            f"RLX_HOME (or AISQUARE_HOME) moved the home to {home}, and --purge deletes only "
            "~/.rlx or ~/.aisquare: a "
            "directory you chose may hold your own files under names rlx also uses — "
            "delete it by hand"
        )
    return None


def _slot_dirs(root: Path) -> list[Path]:
    """Every directory under an account root: the slots and the removed ones.

    Asked one entry at a time with ``os.path.isdir``, which never raises. ``Path.is_dir``
    raised PermissionError on 3.11 to 3.13 for a slot linked into a folder this user
    cannot enter, and inside one ``except`` that cost the plan every slot, a linked-out
    one whose hooks hold the purge up included. That slot is skipped, as agent_core's
    scan skips such a directory: no session of this user can read hooks there.
    """
    if not os.path.isdir(root):
        return []
    try:
        children = sorted(root.iterdir())
    except OSError:
        return []
    return [child for child in children if os.path.isdir(child)]


def _retired(slot: Path) -> bool:
    """Whether ``slot`` is a removed account's directory (``<n>.removed-<stamp>``)."""
    return ".removed-" in slot.name


def _account_homes(adapter: AgentAdapter) -> list[tuple[Path, Path]]:
    """``(slot, config dir)`` for each of the agent's account slots under this home, removed
    ones too, with the config dir its agent reads there (``AgentAccounts.config_dir``):
    homes only aisquare makes. None for an agent without account slots."""
    accounts = adapter.accounts
    if accounts is None:
        return []
    root = accounts_core.accounts_root(adapter.id)
    return [(slot, accounts.config_dir(slot)) for slot in _slot_dirs(root)]


def _siblings(adapter: AgentAdapter) -> list[Path]:
    """Every ``~/<home_name>*`` directory, sorted, hooked or not (``~/.claude``,
    ``~/.claude-account1``, ``~/.codex-work``): ``agent_core.claude_dir_siblings``' listing,
    for any agent. Each asked with ``os.path.isdir``, which never raises; only the listing
    itself is guarded."""
    try:
        found = sorted(agent_core.home().glob(f"{adapter.home_name}*"))
    except OSError:
        return []
    return [path for path in found if os.path.isdir(path)]


def _once(directories: Iterable[Path]) -> list[Path]:
    """``directories`` with each directory once (``agent_core.dir_identity``), in order."""
    seen: set[Path] = set()
    kept: list[Path] = []
    for directory in directories:
        key = agent_core.dir_identity(directory)
        if key not in seen:
            seen.add(key)
            kept.append(directory)
    return kept


def _agent_homes(adapter: AgentAdapter) -> list[Path]:
    """Every config dir of the agent's that aisquare may have written into or the agent may
    read, each once: the doctor's (``agent_core.hook_dirs``: those this home connected, the
    one a session from this shell reads, siblings holding our hooks), the agent's default
    whether or not it is there (Claude Code keeps ``~/.claude.json`` beside a ``~/.claude``
    an npm install never made), every ``~/<home_name>*`` directory hooked or not
    (:func:`_siblings`), and each account home under this home (:func:`_account_homes`).
    Reading a few small files there is cheap next to telling nobody about a server that
    will fail to start once the package is gone."""
    return _once(
        [
            *agent_core.hook_dirs(adapter.id),
            adapter.config_dir(agent_core.home(), {}),
            *_siblings(adapter),
            *(home for _slot, home in _account_homes(adapter)),
        ]
    )


def _accounts_kept() -> tuple[str, ...]:
    """The logins the home keeps in its account slots, as a person reads them.

    Each slot's ``.claude.json`` is read through ``agent_core.read_json``, which the plan
    (inside ``agent_core.reads_once``) has already parsed for its MCP servers: such a file
    can reach tens of MB, and read again here for an email, the plan parsed each twice
    (round 23 of #257).
    """
    described: list[str] = []
    for account in accounts_core.managed_accounts():
        data = agent_core.read_json(
            agent_core.dir_identity(accounts_core.claude_json_path(account))
        )
        identity = accounts_core.identity_in(data)
        who = identity.email if identity is not None else "not signed in"
        described.append(f"slot {account.slot}: {who}")
    retired = [d for d in _slot_dirs(accounts_core.accounts_root()) if _retired(d)]
    if retired:
        described.append(f"{len(retired)} removed slot{'s' if len(retired) != 1 else ''}")
    return tuple(described)


def _lasting_installs() -> tuple[tuple[LastingInstall, ...], tuple[LastingInstall, ...]]:
    """Every agent's MCP servers and plugin of aisquare's (each adapter's
    ``lasting_installs``, asked of each of its homes: :func:`_agent_homes`), read only.

    One file reached through two homes is one entry, the first home's. A project's own
    server (``LastingInstall.shared``, a repository's ``.mcp.json``) is one entry however
    many homes list the project, keeping every file that starts it (``asked_in``); an
    agent's are listed after its homes' own."""
    mcp: list[LastingInstall] = []
    plugins: list[LastingInstall] = []
    for adapter in adapters():
        own: dict[tuple[object, ...], LastingInstall] = {}
        shared: dict[tuple[object, ...], LastingInstall] = {}
        for home in _agent_homes(adapter):
            for found in adapter.lasting_installs(home):
                if not found.shared:
                    own.setdefault((found.kind, found.file, found.name, found.project), found)
                    continue
                key = (found.kind, found.file, found.name)
                first = shared.get(key)
                if first is None:
                    shared[key] = found
                else:
                    asked = tuple(dict.fromkeys((*first.asked_in, *found.asked_in)))
                    shared[key] = replace(first, asked_in=asked)
        for entry in (*own.values(), *shared.values()):
            (mcp if entry.kind == "mcp" else plugins).append(entry)
    return tuple(mcp), tuple(plugins)


def mcp_place(entry: LastingInstall) -> str:
    """Where an MCP registration is: the agent's file that holds it, and the project it
    belongs to; a project's own (a ``.mcp.json``), which names the project itself."""
    if entry.shared:
        return str(entry.file)
    return str(entry.file) + (f", project {entry.project}" if entry.project else "")


def mcp_note(entry: LastingInstall) -> str:
    """What an uninstall leaves registered: one MCP server that runs aisquare, and its removal."""
    return (
        f"the MCP server {entry.name} is still registered in {mcp_place(entry)}, and "
        f"{agent_label(entry.agent)} owns that file — remove it: {entry.remove}"
    )


def plugin_note(plugin: LastingInstall) -> str:
    """What an uninstall leaves running where an agent enables the aisquare plugin."""
    return (
        f"the aisquare plugin is still enabled in {plugin_place(plugin)}, so "
        f"{agent_label(plugin.agent)} keeps running rlx there (through uvx once the "
        f"package is gone) — remove it: {plugin.remove}"
    )


_LIVE_ROWS = (
    "SELECT f.label, f.tmux_socket, p.root, f.created_at, {recorded} FROM fleet_agent AS f "
    "LEFT JOIN project AS p ON p.id = f.project_id WHERE f.ended_at IS NULL"
)
#: The facts a row has recorded since v26 (``FleetAgent.socket_path``, ``.boot_id``,
#: ``.server_started_at``), then what a v25 store answers in their place, then a store from
#: before them: nothing recorded. Tried in that order, so a store this plan does not migrate
#: answers with everything it has (round 25 of #257; follow-up).
_RECORDED = (
    "f.socket_path, f.boot_id, f.server_started_at",
    "f.socket_path, f.boot_id, NULL",
    "NULL, NULL, NULL",
)
#: One live fleet row: ``(label (project), socket, created, socket path, boot id, server
#: started)``, the last three what its spawn recorded of where its server listened, in which
#: boot, and when that server started, else ``None``.
_LiveRow = tuple[str, str, datetime | None, Path | None, str | None, datetime | None]


def _siblings_hiding_hooks(adapter: AgentAdapter) -> list[Path]:
    """``~/<home_name>*`` directories whose aisquare hooks only show without strict parsing.

    The on-disk scan behind :func:`agent_core.hook_dirs` reads leniently since
    #247, so a sibling whose hooks file is Latin-1 or not valid JSON reads as
    having no hooks there, though the agent may still run them. Those are found
    here, and the plan then names them as sites it cannot clean, which keeps the
    package (review of #254). A sibling this user cannot read at all stays
    skipped, as the scan's own docstring rules: it cannot be shown to carry our
    hooks, and another account's backup must not block an uninstall forever.
    """
    found: list[Path] = []
    for directory in _siblings(adapter):
        try:
            raw = regular_files.read_regular(directory / adapter.settings_name)
        except OSError:
            continue
        if lenient_hook_commands(lenient_text(raw)):
            found.append(directory)
    return found


def _live_fleet_agents() -> tuple[tuple[_LiveRow, ...], str | None]:
    """The fleet's live rows (:class:`_LiveRow`), or why they could not be read
    (:func:`_live_fleet_rows`, its projects' roots left out)."""
    rows, _roots, error = _live_fleet_rows()
    return rows, error


def _live_fleet_rows() -> tuple[tuple[_LiveRow, ...], tuple[str | None, ...], str | None]:
    """The fleet's live rows (:class:`_LiveRow`), each one's project root beside it in a
    tuple of its own, or why they could not be read.

    Read with a plain ``query_only`` connection, never through ``store_session``:
    that runs ``ensure_home`` (recreating ``cache/`` and ``log/``) and migrates
    the schema, and the plan writes nothing (review of #253). As the last
    connection, its close leaves no ``-wal``/``-shm`` behind; a ``mode=ro`` one
    would (measured). Opened only when ``context.db`` exists and is not empty. A
    store from before the fleet has no rows to count, and one from before v25 has
    rows with nothing recorded; any other store that cannot answer is reported,
    never raised — a damaged board is no reason to keep a user from removing the tool.
    """
    database = paths.db_path()
    try:
        if not database.is_file() or database.stat().st_size == 0:
            return (), (), None
    except OSError as exc:
        return (), (), str(exc)
    try:
        connection = sqlite3.connect(str(database), timeout=2.0)
    except sqlite3.Error as exc:
        return (), (), str(exc) or type(exc).__name__
    try:
        connection.execute("PRAGMA query_only = ON")
        for recorded in _RECORDED:
            try:
                rows = connection.execute(_LIVE_ROWS.format(recorded=recorded)).fetchall()
            except sqlite3.OperationalError as exc:
                if "no such column" not in str(exc) or recorded == _RECORDED[-1]:
                    raise
                continue
            break
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return (), (), None  # a store from before the fleet: nothing can be live
        return (), (), str(exc) or type(exc).__name__
    except sqlite3.Error as exc:
        return (), (), str(exc) or type(exc).__name__
    finally:
        connection.close()
    shown = _shown_as(tuple((label, root) for label, _, root, *_ in rows))
    return (
        tuple(
            (
                shown[label, root],
                socket_name or "asq",
                _created(created),
                Path(path) if path else None,
                booted or None,
                _created(started) if started else None,
            )
            for label, socket_name, root, created, path, booted, started in rows
        ),
        tuple(root for _, _, root, *_ in rows),
        None,
    )


def _shown_as(rows: Sequence[tuple[str, str | None]]) -> dict[tuple[str, str | None], str]:
    """How each live row ``(label, project root)`` is named in the plan: ``<label>
    (<folder>)``, as the refusal reads at a glance, or ``<label> (<root path>)`` where
    that would collide.

    A label names only its project's folder, and two projects can sit in folders of one
    name (``~/work/api``, ``~/oss/api``): with a live manager each, the refusal printed
    ``manager (api)`` twice, and ``--json``'s ``live_agents`` could not tell them apart
    either (round 29 of #257; follow-up). A row with no project is ``unknown project``,
    which has no root to show.
    """
    folders: dict[tuple[str, str], set[str]] = {}
    for label, root in rows:
        if root:
            folders.setdefault((label, Path(root).name), set()).add(root)
    shown: dict[tuple[str, str | None], str] = {}
    for label, root in rows:
        if not root:
            shown[label, root] = f"{label} (unknown project)"
        elif len(folders[label, Path(root).name]) > 1:
            shown[label, root] = f"{label} ({root})"
        else:
            shown[label, root] = f"{label} ({Path(root).name})"
    return shown


def _created(value: object) -> datetime | None:
    """A row's ``created_at`` as the store wrote it (ISO 8601, UTC), or ``None`` unread."""
    try:
        when = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return when if when.tzinfo is not None else when.replace(tzinfo=UTC)


def _tmux_unusable() -> str | None:
    """Why ``fleet shutdown`` would refuse the tmux here, or ``None``: its own test
    (``fleet._require_usable_tmux``), a tmux missing or too old, or one whose ``tmux -V``
    did not answer. Asking only whether it is on PATH named the shutdown for a tmux it then
    refused (round 28 of #257)."""
    try:
        TmuxServer().require()
    except TmuxError as exc:  # TmuxUnavailable included
        return str(exc)
    return None


def _may_run(row: _LiveRow, reads: SocketReads | None = None) -> SocketAnswer | None:
    """Whether the agent of live ``row`` may still be running, and why; ``None`` when it
    cannot be. :func:`~aisquare.core.tmux.server_may_run`, the rule ``fleet shutdown`` asks
    too, so a row counted here is never one it ends as gone (round 27 of #257): one whose
    socket is gone counts until ``fleet shutdown --forget`` ends it on the operator's word,
    unless it recorded no boot and predates this one (round 28). ``reads`` is the plan's,
    so rows on one server ask it once. Asked through :func:`~aisquare.core.tmux.asking_server`,
    which writes nothing and waits seconds, not 30, for a server that does not answer.
    """
    _label, socket_name, created, recorded, booted, started = row
    return server_may_run(
        asking_server(socket_name), recorded, booted, created, started, reads=reads
    )


def _fleet_answers() -> tuple[tuple[tuple[str, SocketAnswer], ...], int, str | None]:
    """:func:`running_fleet`, with what each live row's socket said (:func:`_may_run`)."""
    rows, fleet_error = _live_fleet_agents()
    reads = SocketReads()  # one per server, and the boot once, for every row
    live = tuple((row[0], answer) for row in rows if (answer := _may_run(row, reads)) is not None)
    return live, len(rows) - len(live), fleet_error


def running_fleet() -> tuple[tuple[str, ...], int, str | None]:
    """``(live, unlistened, error)``: the fleet agents that may be running, the live rows
    that cannot be (:func:`_may_run`), and why the fleet could not be read. The one count
    upgrade and uninstall both act on.
    """
    live, unlistened, fleet_error = _fleet_answers()
    return tuple(label for label, _ in live), unlistened, fleet_error


def running_fleet_tally() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """:func:`running_fleet`'s agents, and the project root of each beside it: what the menu
    bar's *Quit rlx and stop agents* and *Restart agents* count in their question (QR1). The
    same read and the same rule: a fleet that cannot be read counts none."""
    rows, roots, _error = _live_fleet_rows()
    reads = SocketReads()
    live = [
        (row[0], root)
        for row, root in zip(rows, roots, strict=True)
        if _may_run(row, reads) is not None
    ]
    return tuple(label for label, _ in live), tuple(root or "" for _, root in live)


def running_remote() -> str | None:
    """The Remote on for this home in another process, named, or ``None``: an ``aisquare
    remote serve`` in another shell or another asq's R panel, which upgrade warns about and
    uninstall refuses for (``services.remote_server.remote_served_by``). Asked of the lock
    the Remote holds while it is on, so it creates nothing, as the plans promise.

    Imported here, not at the top: ``aisquare``'s import must not load the server
    (tests/test_remote_stays_off_the_hook_path.py), and the plans ask once. asq's own Remote
    is off by the time its Update or Uninstall runs this, as it stops it before handing over.
    """
    from aisquare.services import remote_server

    return remote_server.remote_served_by()


def running_asqs() -> tuple[str, ...]:
    """The asq UIs live on this home but this process, named with their kind, host and pid
    (``core.instances``): ``asq 0.9.2 (ssh on mini, pid 4242)``. Read from the registry
    without pruning it: a plan writes nothing to the home, a dry run's least of all (review
    of #462). Inside an asq, that asq is not one."""
    from aisquare.core import instances

    return tuple(
        instance.label
        for instance in instances.other_instances(prune=False)
        if instance.kind != "service"  # stopped and started again by the command itself (#32)
    )


def running_launchers() -> tuple[str, ...]:
    """The sessions started with ``aisquare launch`` that wait on their agents on this home,
    named (``core.launchers``): ``aisquare launch of claude (pid 4242)``. Only where the
    platform has no exec (Windows) does a launcher wait, holding this install's python, its
    ``.pyd`` files and ``aisquare.exe`` open for the session (review r40 of #113, finding 7).
    Read only, as :func:`running_asqs` is."""
    from aisquare.core import launchers

    return tuple(launcher.label for launcher in launchers.waiting_launchers())


_LAUNCHER_COST = {
    "upgrade": "{they} {holds} this install's files open, so replacing them fails on files in use",
    "uninstall": "{they} {holds} the program's files open, so removing them fails on files in use",
}
"""What each command would meet beside a launcher that waits (:func:`launchers_refusal`)."""


def launchers_refusal(
    command: str, launchers: Sequence[str], *, again: str | None = None
) -> str | None:
    """Why ``aisquare <command>`` (``upgrade`` or ``uninstall``) will not run while
    ``launchers`` wait (:func:`running_launchers`), naming them and saying to end them first,
    as :func:`asqs_refusal` says of an asq; ``None`` when none does."""
    if not launchers:
        return None
    one = len(launchers) == 1
    they = "it" if one else "they"
    cost = _LAUNCHER_COST.get(command, "{they} would be left running").format(
        they=they, holds="holds" if one else "hold"
    )
    waiting = (
        prog.shell_advice(
            f"a session started with `{prog.word()} launch` is",
            app="a session rlx started in a terminal is",
        )
        if one
        else prog.shell_advice(
            f"{len(launchers)} sessions started with `{prog.word()} launch` are",
            app=f"{len(launchers)} sessions rlx started in terminals are",
        )
    )
    again = again or prog.shell_advice(f"run `{prog.words(command)}` again", app="try again")
    named = ", ".join(launchers)
    return (
        f"{waiting} waiting on {'its agent' if one else 'their agents'} on this home "
        f"({named}): {cost}. End {'it' if one else 'them'} first (leave the agent), then "
        f"{again}."
    )


_ASQ_COST = {
    "upgrade": (
        "the install would be replaced under {it}, and {they} would go on running the old "
        "release over the new one's files: two releases on one home"
    ),
    "uninstall": (
        "it would remove the program {they} {runs}, with nothing left to quit {it} cleanly"
    ),
}
"""What each command would do to an asq left running (:func:`asqs_refusal`)."""


def asqs_refusal(command: str, asqs: Sequence[str], *, again: str | None = None) -> str | None:
    """Why ``aisquare <command>`` (``upgrade`` or ``uninstall``) will not run while ``asqs``
    run (:func:`running_asqs`), naming them, or ``None`` when none does; ``again`` is what to
    do once they have quit. Asq's own Update and Uninstall refuse with it before quitting
    (#17)."""
    if not asqs:
        return None
    one = len(asqs) == 1
    it = "it" if one else "them"
    they = "it" if one else "they"
    cost = _ASQ_COST.get(command, "{they} would be left running").format(
        it=it, they=they, runs="runs" if one else "run"
    )
    running = "another rlx runs" if one else f"{len(asqs)} other rlx run"
    each = "it" if one else "each"
    again = again or prog.shell_advice(f"run `{prog.words(command)}` again", app="try again")
    named = ", ".join(asqs)
    return f"{running} on this home ({named}): {cost}. Quit {it} first (q in {each}), then {again}."


_TAKEN_COST = {
    "upgrade": "which the reinstall would replace without a word",
    "uninstall": "which uv would delete with the package",
}
"""What each command would do to another program's ``rlx`` or ``relax`` (:func:`taken_refusal`)."""

_TAKEN_REMEDY = {
    "upgrade": "rename or move {it} first, then {again}",
    "uninstall": "move {it} aside first, {again}, then put {it} back",
}
"""What to do about one, for each command."""


def taken_refusal(command: str, taken: Sequence[Path], *, again: str | None = None) -> str | None:
    """Why ``rlx <command>`` (``upgrade`` or ``uninstall``) will not run while another
    program's ``rlx`` or ``relax`` is where uv puts this tool's executables
    (``install_route.taken_commands``, #133), naming each, or ``None`` when none is: never
    replaced or deleted unasked, and said in one line with what to do."""
    if not taken:
        return None
    one = len(taken) == 1
    it = "it" if one else "them"
    cost = _TAKEN_COST.get(command, "which it would change")
    # While the one taken is `rlx`, typing it again would run that program, not this one.
    word = prog.FALLBACK if any(path.stem == prog.COMMAND for path in taken) else prog.word()
    remedy = _TAKEN_REMEDY.get(command, _TAKEN_REMEDY["upgrade"]).format(
        it=it, again=again or f"run `{word} {command}` again"
    )
    named = " and ".join(str(path) for path in taken)
    return f"{named} {'is another program' if one else 'are other programs'}, {cost}: {remedy}."


def plugin_answers(cache: str | None = None) -> Path:
    """The file the plugins' launcher keeps its answers about uv and PyPI in.

    ``${XDG_CACHE_HOME:-~/.cache}/aisquare/plugin-tested-python``, as
    plugins/claude-code/scripts/aisquare-hook names it (plugins/codex's is the same file),
    ``cache`` standing for ``XDG_CACHE_HOME`` (this shell's when ``None``;
    :func:`agent_core.xdg_cache_home`). Two kinds of answer, one line each: whether uv has
    a Python aisquare is tested on, per uv and its settings (``ranged`` or ``plain``), the
    kind the file is named for; and whether uvx can get the release the plugin pins, per
    uvx, release and the uv settings that choose the index (``served`` or ``unserved``,
    PL16). The one file aisquare writes outside the home, so ``--purge`` would have left
    it, holding a uv path (round 20 of #257).
    """
    return agent_core.xdg_cache_home(cache) / "aisquare" / "plugin-tested-python"


#: Where a purge looks for the plugin's answers, and what it cannot see: said with every
#: purge, in its plan and its report (round 27 of #257).
ANSWERS_LOOKED_FOR = (
    "the plugin's answers about uv and PyPI are looked for under $XDG_CACHE_HOME, ~/.cache "
    "and each Flatpak app's cache (~/.var/app/*/cache); a Claude Code run under any other "
    "XDG_CACHE_HOME keeps them in aisquare/plugin-tested-python there, to delete by hand"
)


def _flatpak_caches() -> list[Path]:
    """Each Flatpak app's cache, ``~/.var/app/<app id>/cache``: the ``XDG_CACHE_HOME`` a
    Flatpak sets for the app it runs, an IDE whose terminal runs Claude Code among them."""
    apps = agent_core.home() / ".var" / "app"
    try:
        names = sorted(os.listdir(apps))
    except OSError:
        return []
    return [apps / name / "cache" for name in names]


def _plugin_answers_there() -> tuple[Path, ...]:
    """Each place :func:`plugin_answers` may be holding something of the launcher's: the
    file (or a link by its name), or what a launcher cut short left beside it
    (:func:`_answers_cut_short`), with or without the file (round 26 of #257).

    Asked under this shell's ``XDG_CACHE_HOME``, under ``~/.cache``, and under each
    Flatpak app's cache (:func:`_flatpak_caches`). The launcher runs with the variables
    Claude Code started with, which this shell cannot read: a Claude Code started from a
    desktop launcher or an IDE often has none of the shell's, and one in a Flatpak IDE's
    terminal has that app's own (round 27). Any other is past what this can see, which
    every purge says (:data:`ANSWERS_LOOKED_FOR`).
    """
    places: dict[str, Path] = {}
    caches = (plugin_answers(str(cache)) for cache in _flatpak_caches())
    for answers in (plugin_answers(), plugin_answers(""), *caches):
        places.setdefault(os.path.realpath(answers.parent), answers)  # one folder, asked once
    found: list[Path] = []
    for answers in places.values():
        there = os.path.lexists(answers) and not os.path.isdir(answers)
        if there or _answers_cut_short(answers):
            found.append(answers)
    return tuple(found)


def _app_entry_record(*, every_home: bool, taking: Sequence[Path]) -> Path | None:
    """The plan's :attr:`UninstallPlan.app_entry_record`, a record that outlives the run's
    forget of the entry files it takes (``taking``); ``None`` when it cannot be read."""
    from aisquare.services import app_entry

    try:
        return app_entry.record_held(every_home=every_home, taking=taking)
    except Exception:  # a plan reads only, and never fails over the entry
        return None


def _app_entry_files(*, every_home: bool) -> list[Path]:
    """The app entry files that are rlx's (AE1), for the plan: every home's for a run that
    takes every home's login item (from the default home, or ``--all``), else this home's;
    none when they cannot be read."""
    from aisquare.services import app_entry

    try:
        return app_entry.ours_everywhere() if every_home else app_entry.ours_in_place()
    except Exception:  # a plan reads only, and never fails over the entry
        return []


def uninstall_plan(*, purge: bool = False, every: bool = False) -> UninstallPlan:
    """Decide what ``aisquare uninstall`` would do. Reads only; never creates the home.

    ``every`` (``--all``): the whole machine even from a named home, which otherwise keeps to
    its own items (:attr:`UninstallPlan.only_home`). Every file is parsed once however many
    answers it gives (``agent_core.reads_once``).
    """
    with agent_core.reads_once():
        return _uninstall_plan(purge, every=every)


def hooks_looked_for() -> str:
    """Where a machine-wide uninstall looks for rlx's hooks, for its plan and its question to
    say exactly (the reviewer's MINOR 2 on #91): each hook agent's ``~/<home_name>*`` folders
    and the one its variable names, and this home's connections and account slots
    (:func:`_hook_candidates`). Another home's slots, and folders only it connected, are not
    looked at; a sweep of every home is 0.10.3's.

    An agent whose experimental switch is off is looked for all the same (the hooks it was
    connected with while it was on go too: ``agent_adapters.every_agent``), but named only where
    one of its folders is here (:func:`_agent_homes`), so a machine that never had it is not
    asked about it (m2 of the review of #993)."""
    places: list[str] = []
    for agent in hook_agents():
        adapter = get_adapter(agent)
        if not switched_on(adapter) and not any(map(os.path.isdir, _agent_homes(adapter))):
            continue
        places += [f"~/{adapter.home_name}*", f"${adapter.home_env}"]
    return (
        f"it looks for rlx's hooks in {', '.join(places)}, and in this home's connections and "
        "account slots, not in another home's"
    )


def _named_home_run() -> bool:
    """Whether this run is for a home ``RLX_HOME`` or ``AISQUARE_HOME`` names, not the default
    home's own path (``service_login.named_home``, the rule its login item's label follows):
    without ``--all`` it keeps to that home (RB3 of 0.10.2). The suite runs every test in a
    named home, so ``tests/conftest.py::machine_wide_uninstall`` answers ``False`` but where a
    test asks for the named home's run."""
    from aisquare.services import service_login

    return service_login.named_home() is not None


def _other_homes(home: Path) -> dict[Path, dict[str, Any]]:
    """Every other home rlx can find from ``home``, with its ``agents.json``: the default home,
    when it is there, and each home a login item names (``service_login.
    homes_named_by_items``). A named home with no login item cannot be found: no list of homes
    is kept anywhere, so the plan warns of what such a home may share
    (:attr:`UninstallPlan.shared_unseen`)."""
    from aisquare.services import service_login

    unnamed = {
        name: value
        for name, value in os.environ.items()
        if name not in (paths.RLX_HOME_ENV, paths.HOME_ENV_VAR)
    }
    default, _layout = paths.home_of(unnamed)
    mine = agent_core.dir_identity(home)
    found: dict[Path, dict[str, Any]] = {}
    seen = {mine}
    for candidate in (default, *service_login.homes_named_by_items()):
        key = agent_core.dir_identity(candidate)
        if key in seen or not os.path.isdir(candidate):
            continue
        seen.add(key)
        found[candidate] = agent_core.read_json(candidate / "agents.json")
    return found


def _also_connected_from(
    directory: Path, agent: str, others: Mapping[Path, Mapping[str, Any]]
) -> Path | None:
    """The first of ``others`` (:func:`_other_homes`) that connected ``directory`` for
    ``agent`` too, whose hooks they then are as much as this home's; ``None`` when none did."""
    found = agent_core.dir_identity(directory)
    for other, registry in others.items():
        connected = agent_core.connected_dirs(agent, dict(registry))
        if any(agent_core.dir_identity(one) == found for one in connected):
            return other
    return None


def _homes_own(directory: Path, agent: str, home: Path, registry: Mapping[str, Any]) -> bool:
    """Whether ``directory`` is ``home``'s own: inside it (an account slot, a retired one too)
    or connected by it for ``agent`` (its ``agents.json``: ``agent_core.connected_dirs``). A
    hook names a program, never a home, so the record is what says which home put it there."""
    found = agent_core.dir_identity(directory)
    if agent_core.dir_identity(home) in found.parents:
        return True
    return any(
        agent_core.dir_identity(connected) == found
        for connected in agent_core.connected_dirs(agent, dict(registry))
    )


def _hook_candidates(adapter: AgentAdapter) -> list[Path]:
    """The directories whose ``adapter`` hooks uninstall takes out: the doctor's
    (``agent_core.hook_dirs``), each account home under this home, removed ones too
    (:func:`_account_homes`), and the siblings whose hooks only a lenient reading finds
    (:func:`_siblings_hiding_hooks`)."""
    return [
        *agent_core.hook_dirs(adapter.id),
        *(home for _slot, home in _account_homes(adapter)),
        *_siblings_hiding_hooks(adapter),
    ]


def _uninstall_plan(purge: bool, *, every: bool) -> UninstallPlan:
    from aisquare.services import service_login

    route = install_route.detect()
    home = paths.aisquare_home()
    only = None if every or not _named_home_run() else home
    registry = agent_core.read_json(paths.agents_registry_path()) if only is not None else {}
    others = _other_homes(home) if only is not None else {}
    shared_unseen: list[Path] = []
    sites = [
        (agent, directory)
        for agent in hook_agents()
        for directory in _hook_candidates(get_adapter(agent))
    ]
    hooks: list[HookSite] = []
    unreadable: list[HookSite] = []
    kept: list[HookSite] = []
    statuslines: list[Path] = []
    seen: set[tuple[str, Path]] = set()
    for agent, directory in sites:
        key = (agent, agent_core.dir_identity(directory))
        if key in seen:
            continue
        seen.add(key)
        # Another home's, or the person's own: a run kept to one home leaves it (RB3).
        own = only is None or _homes_own(directory, agent, only, registry)
        outside = only is not None and own and not _inside(directory, only)
        # Connected from another home too: its hooks as much as this one's (#6110).
        shared = _also_connected_from(directory, agent, others) if outside else None
        own = own and shared is None
        also = None if shared is None else f"also connected from {shared}"
        # Hooks of ours that cannot be taken out: the run would fail on the write, so the
        # plan says so first and keeps the package (review of #257). The rule
        # `agents disconnect` asks too.
        binaries, error = hooks_stuck(directory, agent)
        if error is not None:
            site = HookSite(directory, reason=also or error, agent=agent)
            (unreadable if own else kept).append(site)
        elif binaries:
            programs = tuple(str(b.program) for b in binaries)
            (hooks if own else kept).append(HookSite(directory, programs, also, agent=agent))
        if outside and own and (error is not None or binaries):
            shared_unseen.append(directory)
        if (
            own
            and agent_core.statusline_entry(directory).kind in {"ours", "wrapped"}
            and directory not in statuslines
        ):
            statuslines.append(directory)
    login_items, login_items_kept = service_login.items_in_place(every=only is None)
    try:
        entries = tuple(sorted(c.name for c in home.iterdir())) if home.is_dir() else ()
    except OSError:
        entries = ()
    answers, unlistened, fleet_error = _fleet_answers()
    live = tuple(label for label, _ in answers)
    custom = custom_home(home)
    mcp, plugins = _lasting_installs()
    # The slots `accounts` describes by their logins (`accounts_root()`'s); every other
    # agent's account homes are counted.
    described = agent_core.dir_identity(accounts_core.accounts_root())
    account_homes = tuple(
        (adapter.id, slot)
        for adapter in adapters()
        if adapter.accounts is not None
        and agent_core.dir_identity(accounts_core.accounts_root(adapter.id)) != described
        for slot, _home in _account_homes(adapter)
    )
    entry_files = tuple(_app_entry_files(every_home=only is None))
    return UninstallPlan(
        route=route,
        hooks=tuple(hooks),
        unreadable=tuple(unreadable),
        statuslines=tuple(statuslines),
        key_rules=_key_rules_outside(home) if purge else (),
        app_entry=entry_files,
        mcp=mcp,
        package_argv=tuple(install_route.remove_argv(route)),
        package_env=install_route.installer_env(route),
        package_reason=install_route.not_removable(route),
        home=home,
        home_exists=_home_there(home)[0],
        leads=home_place.to_delete(home),
        folders_left=tuple(home_place.folders_left()) if only is None else (),
        home_entries=entries,
        accounts=_accounts_kept(),
        keychain=accounts_core.keychain_platform(),
        purge=purge,
        purge_refusal=purge_refusal(home, custom=custom),
        live_agents=live,
        unlistened=unlistened,
        fleet_error=fleet_error,
        tmux_unusable=_tmux_unusable() if live else None,
        unreached=tuple(label for label, answer in answers if answer != "answers"),
        taken=tuple(label for label, answer in answers if answer == "another"),
        listening=tuple(label for label, answer in answers if answer == "answers"),
        plugins=plugins,
        plugin_answers=_plugin_answers_there(),
        app_entry_record=_app_entry_record(every_home=only is None, taking=entry_files),
        account_homes=account_homes,
        remote=running_remote(),
        asqs=running_asqs(),
        launchers=running_launchers(),
        commands_taken=install_route.taken_commands(route),
        only_home=only,
        login_items=login_items,
        login_items_kept=login_items_kept,
        hooks_kept=tuple(kept),
        shared_unseen=tuple(shared_unseen),
    )


def _key_rules_outside(home: Path) -> tuple[Path, ...]:
    """The settings files outside ``home`` that hold rlx's rules about a key inside it."""
    from aisquare.services import key_denies

    try:
        found = key_denies.files_with(*key_denies.every_guard())
    except Exception:  # what a purge would also do is never what stops an uninstall
        return ()
    return tuple(path for path in found if not _inside(path, home))


def _stop_the_service_for_good(*, every: bool = True) -> None:
    """Stop the rlx service before the uninstall removes what it runs (#32), and take its
    login item away (#33), or the OS would start a program that is gone at every login: with
    ``every``, every home's, as the program other homes may run goes; else this home's alone
    (RB3).
    :class:`UninstallRefused` when either stays."""
    from aisquare.services import service_host, service_login

    try:
        service_host.stop_service()
    except service_host.ServiceError as exc:
        raise UninstallRefused(f"{exc}: nothing was removed", "service_running") from exc
    try:
        service_login.forget_at_login(every=every)
    except (service_login.LoginError, OSError) as exc:
        raise UninstallRefused(f"{exc}: nothing else was removed", "service_at_login") from exc


def uninstall(plan: UninstallPlan) -> UninstallReport:
    """Carry out the plan up to — not including — removing the package.

    Raises :class:`UninstallRefused` before touching anything when the plan
    refuses. Each directory's hooks are removed on their own: one that fails is
    recorded and the rest still go (fail open per directory). The package step
    is the caller's (:func:`remove_package`), and only when
    :attr:`UninstallReport.package_runs` says nothing failed.
    """
    refusal = plan.refusal
    if refusal is not None:
        raise refusal
    _stop_the_service_for_good(every=plan.machine_wide)
    key_rules_taken: tuple[Path, ...] = ()
    if plan.purges:
        # The keys go with the home, so the rules that guard them leave the person's own
        # settings too, before the hooks: a file rlx made is deleted only once it is empty.
        # A home that stays keeps its keys, and their rules.
        from aisquare.services import key_denies

        with contextlib.suppress(Exception):  # one left names a file that is gone: harmless
            taken_out = key_denies.take_denies_back(*key_denies.every_guard())
            key_rules_taken = tuple(path for path in taken_out if path in plan.key_rules)
    removals: list[HookRemoval] = []
    trust_notes: list[tuple[Path, str]] = []
    for site in plan.hooks:
        try:
            agent_core.remove_hooks(site.agent, site.config_dir)
            left = agent_core.hook_commands(site.agent, site.config_dir)
        except Exception as exc:  # fail open per directory; the report names it
            why = str(exc) or type(exc).__name__
            removals.append(HookRemoval(site.config_dir, False, why, agent=site.agent))
            continue
        trusted = agent_core.hook_trust_left(site.agent, site.config_dir)
        if trusted is not None:
            # The agent's record of aisquare's trust, which went with the hooks: where it
            # could not (a read-only config.toml), it stayed in silence (r37, finding 8). It
            # trusts hooks that are gone, so it is said, and stops nothing.
            trust_notes.append((site.config_dir, agent_core.hook_trust_left_note(trusted)))
        if left:
            why = f"{len(left)} aisquare hook(s) still there"
            removals.append(HookRemoval(site.config_dir, False, why, agent=site.agent))
        else:
            removals.append(HookRemoval(site.config_dir, True, agent=site.agent))
    entry_removed: tuple[Path, ...] = ()
    entry_left: tuple[tuple[Path, str], ...] = ()
    if plan.app_entry:
        # Only the files carrying rlx's marker; not remembered as the person's choice, so a
        # later install adds the entry again (AE1). Fail open, as each hook site: a file that
        # cannot be deleted (a folder rlx may not write) is said, and the rest goes on; the
        # service was stopped and the hooks taken already, so a raise here left every rerun
        # failing the same way (RR1's MINOR 1). The entry stays rlx's, for the next run.
        from aisquare.services import app_entry

        try:
            taken = app_entry.remove_files(plan.app_entry)
        except OSError as exc:  # remove_files says its own; anything else, here
            stuck = Path(exc.filename) if exc.filename else plan.app_entry[0]
            taken = app_entry.Report(not_removed=((stuck, str(exc.strerror or exc)),))
        entry_removed, entry_left = taken.files, taken.not_removed
        app_entry.forget(plan.app_entry)
    for directory in plan.statuslines:
        # Ours names asq-statusline, which goes with the package: a status line left on it
        # would fail on every message. Failed like a hook, so the package stays to try again.
        try:
            agent_core.remove_statusline(directory)
            still = agent_core.statusline_entry(directory).kind in {"ours", "wrapped"}
        except Exception as exc:
            removals.append(HookRemoval(directory, False, f"status line: {exc}"))
            continue
        if still:
            removals.append(HookRemoval(directory, False, "status line: still asq-statusline"))
    # A site that could not be read may still hold our hooks, and nothing here can
    # take them out: a failure like any other, so the package stays and the
    # command is still there to run again (review of #253). One inside the home
    # waits for the purge, which deletes it, hooks and all (sweep of #257).
    blocking = plan.blocking
    removals.extend(
        HookRemoval(site.config_dir, False, site.reason, agent=site.agent) for site in blocking
    )
    purged, purge_error = False, None
    hooks_failed = any(not removal.ok for removal in removals)
    if plan.purges and not hooks_failed:
        purged, purge_error = _purge(plan.home)
    elif plan.purge and plan.home_exists and hooks_failed:
        purge_error = "not attempted: hooks were left in a directory above"
    # Outside the home, so asked of --purge, not of the home's delete: a home already gone
    # left them otherwise (round 27 of #257).
    answers_deleted = plan.deletes_answers and not hooks_failed
    answers_errors: list[tuple[Path, str]] = []
    for answers in plan.plugin_answers if answers_deleted else ():
        error = _delete_plugin_answers(answers)
        if error is not None:
            answers_errors.append((answers, error))
    # rlx's record of its app entries, outside the home as the answers are: --purge only.
    record_taken = plan.takes_the_app_entry_record and not hooks_failed
    record_left: str | None = None
    if record_taken:
        from aisquare.services import app_entry

        record_left = app_entry.drop_record(every_home=plan.machine_wide)
    if not purged:
        # The purge that would have taken them did not happen: they are still there.
        removals.extend(
            HookRemoval(site.config_dir, False, site.reason, agent=site.agent)
            for site in plan.unreadable
            if site not in blocking
        )
    record_error: str | None = None
    if not purged and os.path.isfile(paths.agents_registry_path()):
        # The home survives — no purge, or one not attempted or not finished — so
        # it must not claim a connection that is gone: any recorded site with no
        # aisquare hook left, whether this run removed them or they were already
        # gone. Only when agents.json exists: set_connected creates the home. Asked with
        # os.path, which never raises: a home this user cannot enter has none to read.
        try:
            _unrecord_hookless()
        except Exception as exc:  # a record, not the hooks: reported, never a stop
            record_error = str(exc) or type(exc).__name__
    # As UninstallReport.package_runs reads it: once it goes, no rlx is left to run again.
    failed = any(not removal.ok for removal in removals) or purge_error is not None
    package_goes = not failed and plan.package_reason is None and plan.machine_wide
    return UninstallReport(
        plan,
        hooks=tuple(removals),
        record_error=record_error,
        purged=purged,
        purge_error=purge_error,
        answers_deleted=answers_deleted,
        plugin_answers_errors=tuple(answers_errors),
        app_entry_record_taken=record_taken,
        app_entry_record_error=record_left,
        app_entry_removed=entry_removed,
        app_entry_left=entry_left,
        key_rules_taken=key_rules_taken,
        notes=(
            *_entry_left_note(entry_left, package_goes=package_goes),
            *_uninstall_notes(plan, removals, purged=purged, answers_deleted=answers_deleted),
            # A home the purge deleted took its config.toml, and what it held, with it.
            *(note for where, note in trust_notes if not (purged and _inside(where, plan.home))),
        ),
    )


def _entry_left_note(left: tuple[tuple[Path, str], ...], *, package_goes: bool) -> tuple[str, ...]:
    """The uninstall's words for an app entry it could not take away (RR1's MINOR 1): which
    file, the OS's reason, and what the person can do once that folder can be changed: delete
    it, or, while rlx stays installed, uninstall again. Plain words, naming no command (R13)."""
    if not left:
        return ()
    from aisquare.services import app_entry

    report = app_entry.Report(not_removed=left)
    entry = app_entry.entries_left(report)
    then = (
        f"delete {entry} yourself once you can change that folder"
        if package_goes
        else f"once you can change that folder, uninstall again to take it, or delete {entry} "
        "yourself"
    )
    return (
        f"rlx's app entry was not removed: {app_entry.not_removed_words(report)}. The rest of "
        f"the uninstall went on; {then}",
    )


def _inside(path: Path, home: Path) -> bool:
    """Whether ``path`` is ``home`` or under it, each by its real path."""
    try:
        return Path(os.path.realpath(path)).is_relative_to(os.path.realpath(home))
    except (OSError, ValueError):
        return False


def _delete_plugin_answers(answers: Path) -> str | None:
    """Delete the plugin's answers about uv and PyPI, with any a launcher stopped while
    writing them left beside the file (:func:`_answers_cut_short`), and the folder its
    launcher made for them when nothing else is in it; why not, when it could not. A link
    is unlinked, never followed."""
    try:
        for found in (answers, *_answers_cut_short(answers)):
            found.unlink(missing_ok=True)
    except OSError as exc:
        return str(exc) or type(exc).__name__
    # Something else kept there, or the folder gone already: not ours to delete.
    with contextlib.suppress(OSError):
        answers.parent.rmdir()
    return None


def _answers_cut_short(answers: Path) -> list[Path]:
    """What a launcher stopped between writing its answers beside their file and moving them
    over it left there: ``<file>.<pid>`` (plugins/claude-code/scripts/aisquare-hook)."""
    try:
        names = os.listdir(answers.parent)
    except OSError:
        return []
    prefix = f"{answers.name}."
    return [
        answers.parent / name
        for name in names
        if name.startswith(prefix) and name.removeprefix(prefix).isdigit()
    ]


def _unrecord_hookless() -> None:
    """Drop every recorded agent site that carries no aisquare hook from agents.json.

    Every agent, not only those with hooks: 0.7.0's ``agents connect codex`` recorded a
    site that never had hooks, and an uninstalled aisquare connects nothing. A site
    whose settings file cannot be read keeps its record — it may still hold ours.
    """
    registry = agent_core.read_json(paths.agents_registry_path())
    names = set(registry.get("connected") or []) | set(registry.get("connections") or {})
    hooked = hook_agents()
    for name in sorted(str(n) for n in names):
        for directory in agent_core.connected_dirs(name, registry):
            binaries, error = hook_binaries(directory, name) if name in hooked else ([], None)
            if error is None and not binaries:
                agent_core.set_connected(name, False, directory)


def _purge(home: Path) -> tuple[bool, str | None]:
    """Delete the home, after asking the guard again right before the delete.

    ``shutil.rmtree`` never follows a link inside the tree — it removes the link —
    and refuses a link at the top; the guard has already refused that one. A home in a folder
    the person chose goes with that folder, never with what is beside it, and the link last.
    """
    refusal = purge_refusal(home, custom=custom_home(home))
    if refusal is not None:
        return False, refusal
    leads = home_place.to_delete(home)
    folder = home if leads is None else leads.folder
    last = (*HOME_MARKERS, paths.MARK)
    try:
        # The markers LAST: a delete that stops partway leaves them, so the retry
        # the report promises is still recognised as an aisquare home (review of
        # #253). A link is unlinked, never followed; rmtree inside does the same.
        if folder is not None:
            for child in sorted(
                folder.iterdir(), key=lambda e: last.index(e.name) if e.name in last else -1
            ):
                if _is_link(child) or not child.is_dir():
                    child.unlink()
                else:
                    shutil.rmtree(child)
            folder.rmdir()
        if leads is not None:
            home_place.drop_the_link(home)
    except OSError as exc:
        return False, f"{home} was only partly deleted ({exc})"
    return True, None


def _uninstall_notes(
    plan: UninstallPlan,
    removals: Iterable[HookRemoval],
    *,
    purged: bool = False,
    answers_deleted: bool = False,
) -> list[str]:
    notes: list[str] = []
    removed = [removal for removal in removals if removal.ok]
    for agent in dict.fromkeys(removal.agent for removal in removed):
        notes.append(
            f"open {agent_label(agent)} sessions keep the hooks they started with — restart them"
        )
    if answers_deleted:
        notes.append(ANSWERS_LOOKED_FOR)
    for entry in plan.lasting_mcp if purged else plan.mcp:
        notes.append(mcp_note(entry))
    for plugin in plan.lasting_plugins if purged else plan.plugins:
        notes.append(plugin_note(plugin))
    notes.append(
        f"a running `{prog.word()} serve` keeps running until you stop it; "
        f"{stays_installed(plan)} stay installed"
    )
    return notes


def touched_agents(plan: UninstallPlan) -> tuple[str, ...]:
    """The agents the plan names anything of (hooks, an MCP server, the plugin), in the
    registry's order."""
    named = {site.agent for site in (*plan.hooks, *plan.unreadable)}
    named |= {install.agent for install in (*plan.mcp, *plan.plugins)}
    return tuple(adapter.id for adapter in adapters() if adapter.id in named)


def stays_installed(plan: UninstallPlan) -> str:
    """What an uninstall leaves installed: the tools beside aisquare, and the coding agents,
    the default one and each other the plan names anything of (:func:`touched_agents`)."""
    agents = dict.fromkeys((DEFAULT_AGENT, *touched_agents(plan)))
    tools = ["uv", "tmux", "Node", "gh", *(agent_label(agent) for agent in agents)]
    return ", ".join(tools[:-1]) + " and " + tools[-1]


def remove_package(plan: UninstallPlan, *, stdout_to_stderr: bool) -> None:
    """Hand this process to the package manager. Returns only if it could not start.

    The LAST step on purpose: the hooks are already gone, so no session can fire
    one at the program while it disappears (and if any were left, uninstall
    stopped before this).
    """
    if plan.package_reason is not None or not plan.machine_wide:
        return
    install_route.exec_replace(
        plan.package_argv, env=plan.package_env, stdout_to_stderr=stdout_to_stderr
    )
