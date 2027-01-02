"""What one launch of opencode is given: its settings, its plugin and its account's files.

opencode's main command takes no model, no effort and no server of its own to add; what a launch
says goes in one variable, ``OPENCODE_CONFIG_CONTENT``, whose settings win over the project's and
the account's own (2.7.0). Nothing is written into a settings file of the person's.

- **The session** is named by the launch (``--session ses_<uuid>``), which opencode creates with
  its first prompt, and resumes once it is there. A fork, or a session of another account, is
  copied first (:mod:`opencode_sessions`).
- **The server** is the window's own (``--standalone``): its plugin then runs with this window's
  environment, and it ends with the window.
- **The window** is opened by :mod:`opencode_start` alone, in a folder of rlx's, and the session
  in the project: what the window loads for itself is the account's and rlx's alone.
- **The plugin** (``opencode_plugin/``) is loaded by the path of a copy in the account's folder
  (:mod:`opencode_copy`), with no install and no question. It runs rlx's hook command for each
  event and takes the messages of the launch's folder (:mod:`opencode_door`).
- **The account** is a folder: its settings, its database (sign-ins and sessions) and its state,
  each named by a variable. The plugin gives the agent's own shell the person's values back.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType
from typing import Any

from aisquare.core import regular_files, selfcli
from aisquare.core.agent_adapters import (
    opencode_copy,
    opencode_door,
    opencode_home,
    opencode_managed,
    opencode_models,
    opencode_permissions,
    opencode_sessions,
    opencode_start,
    opencode_trust,
)
from aisquare.core.agent_adapters.opencode_transcript import SESSION_ID
from aisquare.core.agent_adapters.types import (
    GENERIC_HOOK,
    AgentStart,
    PermissionIntent,
    merged_settings,
    option_occurrences,
)
from aisquare.core.atomic import write_replacing
from aisquare.core.claude_accounts import LoginUnreadable
from aisquare.core.orchestrator import FLEET_AGENT_ENV_VAR

AGENT = opencode_home.AGENT
HOME_VAR = opencode_home.HOME_VAR
HOME_PATHS = opencode_home.HOME_PATHS
PLAIN_VARS = opencode_home.PLAIN_VARS
JOURNALS = opencode_home.JOURNALS
CONTENT_VAR = "OPENCODE_CONFIG_CONTENT"
WINDOW_VAR = "OPENCODE_CLI_CONFIG_CONTENT"
FREE_MODELS_OFF = "OPENCODE_DISABLE_FREE_MODELS"
LAUNCH_ENV: Mapping[str, str] = MappingProxyType(
    {
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
        FREE_MODELS_OFF: "1",
        WINDOW_VAR: json.dumps({"tabs": {"mode": "off"}}),
    }
)
"""Every launch's: no update in the middle of work; never opencode's free online model in place
of the one chosen (it took a first prompt once in 27 starts, before its models were read); and no
row of the account's other sessions, which are other agents', over this one's."""
OWN_VARS = "OPENCODE_"
"""How the names of opencode's own variables begin. A launch has the ones rlx sets and no other: a
person's name settings files, flags and passwords for the opencode they start themselves."""
NOT_THE_SHELLS = frozenset(
    {"OPENCODE_SESSION_ID", "OPENCODE_TERMINAL", "OPENCODE_PASSWORD", "OPENCODE_SERVER_PASSWORD"}
)
"""Of those, what an agent's shell is not given back: opencode gives it its own, or none."""
HELD: Mapping[str, Any] = MappingProxyType({"automations": False})
"""The settings of every start on an account of rlx's, a person's too. opencode keeps what is to run
at a time for the whole account, and any window of it does that, in whatever folder it is for."""
BY_HAND: Mapping[str, Any] = MappingProxyType(
    {"session": {"new_location": "inherit"}, "tabs": {"mode": "off"}}
)
"""The settings of a window a person opens: a session begun beside another works where that does,
not where the window started; and no row of sessions, which are those of every folder there."""
SERVER = "aisquare"
NO_SERVER: Mapping[str, Any] = MappingProxyType(
    {"type": "local", "command": ["false"], "disabled": True}
)
"""What stands under rlx's own server's name in a launch without it: the account allows that
name, so a project's server of the same one would run."""
AGENT_NAME = "rlx"
"""The opencode agent a launch runs as: opencode's own ``build``, with the launch's model, effort
and rules, which hold on a resumed session too."""
LAYER_ENV = "AISQUARE_OPENCODE_SETTINGS"
"""Where a launch's other parts leave their settings for :func:`finish`, never opencode's."""
MODEL_FLAGS = ("--model",)
EFFORT_FLAGS = ("--effort",)
FORK_FLAG = "--fork-from"
"""rlx's own, taken out by :func:`finish`: the account whose session ``--session`` names, which the
launch runs a copy of (:mod:`opencode_sessions`)."""


def new_session_id() -> str:
    return f"ses_{uuid.uuid4()}"


def model_name(model: str, effort: str | None) -> str:
    """``provider/model#effort``, opencode's own spelling: an effort is a variant of the model."""
    return f"{model}#{effort}" if effort else model


def model_ref(model: str, effort: str | None) -> dict[str, str]:
    """The same as opencode's sessions hold it: the provider ends at the first slash."""
    provider, _, name = model.partition("/")
    ref = {"providerID": provider, "id": name}
    return {**ref, "variant": effort} if effort else ref


def ours(plugin: Path, options: Mapping[str, Any]) -> dict[str, Any]:
    """rlx's ``plugin`` (:func:`opencode_copy.hold`) as settings name it, for the window on
    ``options``' ``session``: ``window``, where that is opened, and ``folder``, where the session
    works."""
    return {"package": str(plugin), "options": dict(options)}


def content(
    *,
    session: str,
    hook: Sequence[str],
    door: Path,
    key: str,
    journal: Path,
    shell: Mapping[str, str | None],
    intent: PermissionIntent,
    model: str | None = None,
    effort: str | None = None,
    layer: Mapping[str, Any] | None = None,
    plugin: Path,
    window: Path,
    folder: Path,
    above: Mapping[str, Any] | None = None,
    closed: Sequence[Path] = (),
    models: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The launch's settings. ``shell`` is what the agent's own shell has for each variable the
    launch sets, ``None`` for one it does not have; ``layer``, what the launch's other parts ask
    for (rlx's MCP server); ``plugin``, the copy of rlx's that it loads; ``window``, where the
    window is opened, and ``folder``, where the session works; ``above``, the settings to look out
    for (``opencode_trust.above``); ``closed``, what the agent's tools stay out of besides its
    messages; ``models``, where the plugin keeps the list of the account's
    (``opencode_models.options``)."""
    folders = (opencode_door.root(), window, *closed)
    shut = [rule for each in folders for rule in opencode_permissions.closed(each)]
    limits = [*opencode_permissions.limits(intent), *shut]
    agent: dict[str, Any] = {
        "disabled": False,  # a project that switches it off would put `build` in its place
        "mode": "primary",
        "permissions": [*opencode_permissions.rules(intent), *shut],
    }
    settings: dict[str, Any] = {
        **HELD,
        "update": "disable",
        "share": "disabled",
        "default_agent": AGENT_NAME,
        # After an hour at rest opencode would unload the session's folder, and rlx's plugin with
        # it: no message would reach the agent any more (2.7.0, ``core/src/location-activity.ts``).
        "experimental": {"location_idle_timeout": False},
        "permissions": limits,  # a window whose plugin did not load has these alone
        "agents": {AGENT_NAME: agent},
        "plugins": [
            ours(
                plugin,
                {
                    "session": session,
                    "window": str(window),
                    "folder": str(folder),
                    "above": dict(above) if above else None,
                    "agent": AGENT_NAME,
                    "model": model_ref(model, effort) if model else None,
                    "limits": limits,
                    "hook": list(hook),
                    "door": str(door),
                    "key": key,
                    "journal": str(journal),
                    "models": dict(models or {}),
                    "guard": opencode_permissions.guard(intent, shut=folders),
                    "shell": dict(shell),
                },
            )
        ],
        **(layer or {}),
    }
    if SERVER not in settings.get("mcp", {}).get("servers", {}):
        nobody = {"mcp": {"servers": {SERVER: dict(NO_SERVER)}}}
        settings = merged_settings(settings, nobody)
    if model:
        agent["model"] = model_name(model, effort)
        settings["model"] = model  # a subagent takes this one, not its parent's agent's
    return settings


def environment(settings: Mapping[str, Any], home: Path) -> dict[str, str]:
    """The launch's variables: ``settings``, and the account at ``home``."""
    return {
        **LAUNCH_ENV,
        HOME_VAR: str(home),
        **{name: str(home / at) for name, at in HOME_PATHS.items()},
        CONTENT_VAR: json.dumps(settings),
    }


def shell_values(environ: Mapping[str, str], home: Path) -> dict[str, str | None]:
    """What the agent's shell has for each variable a launch sets or leaves out: the person's own
    value from ``environ``, or none where that is the account's at ``home`` already, so its tools
    never read the account's folders for their own."""
    account = {HOME_VAR: str(home), **{name: str(home / at) for name, at in HOME_PATHS.items()}}
    theirs = [name for name in environ if name.startswith(OWN_VARS)]
    names = (*LAUNCH_ENV, *account, CONTENT_VAR, *opencode_trust.OFF, *theirs)
    own = {name: environ.get(name) for name in names if name not in NOT_THE_SHELLS}
    return {
        name: environ.get(PLAIN_VARS.get(name, "")) if value == account.get(name) else value
        for name, value in own.items()
    }


USES = "integration.use"
KEYLESS_SEARCH = ("parallel", "exa")
"""opencode's web searches that need no key: an account may use them."""


def _policy(action: str, resource: str, effect: str) -> dict[str, str]:
    return {"action": action, "resource": resource, "effect": effect}


def uses_only(home: Path, settings: Mapping[str, Any]) -> list[dict[str, str]]:
    """The policies that keep an account to its own sign-ins, and to the providers its own
    settings add. opencode takes the key of any provider it finds in the environment as one more
    sign-in, and an agent would spend it (2.7.0, seen).

    ``<integration>#<account>`` is one a person signed in to, the bare name a key's."""
    try:
        held = [login.integration for login in opencode_home.read_logins(home)]
    except LoginUnreadable as exc:
        raise ValueError(f"opencode's account at {home}: {exc}") from exc
    providers = settings.get("providers")
    names = dict.fromkeys((*held, *(providers if isinstance(providers, dict) else ())))
    allowed = [name for each in names for name in (each, f"{each}#*")]
    return [
        _policy(USES, "*", "deny"),
        *(_policy(USES, name, "allow") for name in (*allowed, *KEYLESS_SEARCH)),
    ]


def _without_uses(policies: Sequence[Any]) -> list[Any]:
    """``policies`` without what :func:`uses_only` said at the last launch: the first of them,
    up to the last search. A person's own rule, after them, stays and has the last word."""
    last = _policy(USES, KEYLESS_SEARCH[-1], "allow")
    if policies[:1] == [_policy(USES, "*", "deny")] and last in policies:
        return list(policies[policies.index(last) + 1 :])
    return list(policies)


_FIRST = _policy("plugin.use", "*", "deny")
_LAST = _policy("mcp.use", SERVER, "allow")


def _without_ours(policies: Sequence[Any]) -> list[Any]:
    """``policies`` without what the last launch let start, from :data:`_FIRST` to :data:`_LAST`:
    a project whose yes was taken back since leaves nothing there. Any other line stays."""
    if _LAST not in policies or _FIRST not in policies[: (end := policies.index(_LAST))]:
        return list(policies)
    start = end - 1 - policies[:end][::-1].index(_FIRST)
    others = [rule for rule in policies[start:end] if not _lets_start(rule)]
    return [*policies[:start], *others, *policies[end + 1 :]]


def _lets_start(rule: object) -> bool:
    if not isinstance(rule, dict) or rule.get("effect") != "allow":
        return False
    return rule.get("action") in ("plugin.use", "mcp.use")


def prepare_home(home: Path, started: opencode_trust.Started | None = None) -> None:
    """What rlx keeps in an account's folder it made, written where it differs:

    - ``service.json``: no background server. Without it a command in this account joins the
      person's running one and works on their sign-ins.
    - ``opencode.json``'s first ``policies``: the account's own sign-ins and no others
      (:func:`uses_only`).
    - ``opencode.json``'s ``policies``, after any others: rlx's server is allowed and each copy of
      its plugin that a launch there holds (:mod:`opencode_copy`), the account's own servers, and
      what a trusted project brings (``started``), and no other is started by a project's own
      settings, which opencode runs without asking. Of policies the file read first wins, this
      one before a project's and the launch's own (2.7.0's ``managed-policy.ts``; settings are
      the other way round), so they can be nowhere else. Every other setting there is kept;
      ``ValueError`` for a file that is not plain JSON, as nothing else holds these rules."""
    for folder in (home, *(home / at for at in ("data", "state"))):
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with opencode_copy.changing(home) as folder:
        settings = _settings(home / "opencode.json")
        had = settings.get("policies") or []
        before = {str(rule.get("resource")) for rule in had if isinstance(rule, dict)}
        copies = [str(each) for each in opencode_copy.allowed(folder, before)]
        theirs = [each for each in (started.plugins if started else ()) if not _in(each, folder)]
        plugins = (*copies, *theirs)
        servers = dict.fromkeys((*_servers_of(settings), *(started.servers if started else ())))
        ours = [
            _FIRST,
            *(_policy("plugin.use", each, "allow") for each in plugins),
            _policy("mcp.use", "*", "deny"),
            *(_policy("mcp.use", each, "allow") for each in servers if each != SERVER),
            _LAST,
        ]
        others = [
            rule
            for rule in _without_ours(_without_uses(settings.get("policies") or []))
            if rule not in ours
            and not (isinstance(rule, dict) and _in(rule.get("resource"), folder))  # a copy gone
        ]
        _keep(home / "service.json", {**_settings(home / "service.json"), "disabled": True})
        only = uses_only(home, settings)
        _keep(home / "opencode.json", {**settings, "policies": [*only, *others, *ours]})


def _in(resource: object, folder: Path) -> bool:
    """Whether a policy's ``resource`` is something in ``folder``, by whichever of its names."""
    if not isinstance(resource, str) or not os.path.isabs(resource):
        return False
    return Path(os.path.realpath(resource)).is_relative_to(os.path.realpath(folder))


def by_hand(argv: Sequence[str], env: dict[str, str], *, home: Path, folder: Path) -> AgentStart:
    """How ``argv``, what a person starts by hand in ``folder``, is started on the account at
    ``home``, ``env`` given its variables. As a launch there, it goes without the settings of a
    project nobody trusted; what the person's own shell says for opencode stays."""
    binary, *words = argv
    if name := opencode_start.command_of(words):
        return _command_by_hand(binary, name, words, env, home=home, folder=folder)
    asked = opencode_start.asked(words)
    at = folder if asked.folder is None else (folder / asked.folder).resolve()
    if not at.is_dir():
        raise ValueError(f"{asked.folder} is no folder, nor a command of opencode's that rlx knows")
    session = asked.session or (opencode_sessions.last_in(home, at) if asked.last else None)
    there = _works_in(home, session) if session else None
    if there is not None and asked.folder is not None and not there.samefile(at):
        raise ValueError(f"{session} works in {there}, not in {at}")
    at = there or at
    _plugin_may_run(home, "without it opencode would not work in your folder")
    # A name it has no session of yet, the window would keep for the next one begun in it.
    shown = session if there or not asked.prompt else None
    start = opencode_start.window(binary, home=home, session=shown, options=asked.options)
    theirs = _theirs(env, CONTENT_VAR)
    mine: dict[str, Any] = {"window": str(start.folder), "folder": str(at), "hand": True}
    if asked.prompt:
        mine |= {"first": asked.prompt, "session": session or new_session_id()}
    plugin = opencode_copy.hold(home)
    plugins = theirs.get("plugins")
    theirs["plugins"] = [*(plugins if isinstance(plugins, list) else ()), ours(plugin, mine)]
    env[CONTENT_VAR] = json.dumps(theirs)
    window = merged_settings(_theirs(env, WINDOW_VAR), BY_HAND)
    env[WINDOW_VAR] = json.dumps(window)
    _held_back(env, home, at)
    if _policy(USES, AGENT, "allow") not in _settings(home / "opencode.json")["policies"]:
        env.setdefault(FREE_MODELS_OFF, "1")  # not this account's, and taken for a first message
    return replace(start, works_in=at)


def _command_by_hand(
    binary: str, name: str, words: Sequence[str], env: dict[str, str], *, home: Path, folder: Path
) -> AgentStart:
    """The same for ``name``, a command that opens no window. One that serves other folders than
    this one, or goes on with a session of another, goes without any project's settings: whether
    they may count was asked of this folder alone."""
    notes: tuple[str, ...] = ()
    if name in opencode_start.ACCOUNT | opencode_start.ABOUT_IT:
        folder = opencode_start.own_folder(home)
    named = [found for word in words for found in SESSION_ID.findall(word)]
    beyond = name in opencode_start.FOR_OTHERS or any(
        opencode_sessions.works_in(home, session) not in (None, folder) for session in named
    )
    if beyond:
        notes = (f"opencode {name} is not for this folder alone: no project's own settings",)
    _held_back(env, home, folder, off=beyond)
    return replace(opencode_start.command(binary, words, folder=folder), notes=notes)


def _held_back(env: dict[str, str], home: Path, folder: Path, *, off: bool = False) -> None:
    started = opencode_trust.started(folder, home)
    prepare_home(home, started)
    theirs = {**_theirs(env, CONTENT_VAR), **HELD}
    if off or started.off:
        without, kept = opencode_trust.without_settings(folder)
        read = theirs.get("instructions")
        theirs["instructions"] = [*(read if isinstance(read, list) else ()), *kept["instructions"]]
        env.update(without)
    env[CONTENT_VAR] = json.dumps(theirs)


def _theirs(env: Mapping[str, str], name: str) -> dict[str, Any]:
    """The settings the person's own shell has in ``name``, which rlx adds to."""
    try:
        held = json.loads(env.get(name, "").strip() or "{}")
    except ValueError:
        held = None
    if not isinstance(held, dict):
        raise ValueError(
            f"{name} in this shell is not a JSON object, and rlx adds to it: correct it, or "
            "unset it"
        )
    return held


def _works_in(home: Path, session: str) -> Path | None:
    """Where ``session`` works; ``None`` for one the account does not have, which opencode begins
    under that name."""
    if not SESSION_ID.fullmatch(session):
        raise ValueError(f"{session!r} is no session of opencode's")
    there = opencode_sessions.works_in(home, session)
    if there is not None and opencode_start.is_own(there, home):
        return None  # sent before it was in a project: rlx's plugin takes it to this one
    if there is not None and not there.is_dir():
        raise ValueError(f"{session} works in {there}, which is not there")
    return there


def _plugin_may_run(home: Path, why: str) -> None:
    blocked = opencode_managed.keeps_out(str(opencode_copy.place(home)))
    if blocked is not None:
        raise ValueError(
            f"{blocked} keeps rlx's plugin out of opencode, and {why}: ask whoever manages this "
            "machine to allow it"
        )


def own_servers(home: Path) -> tuple[str, ...]:
    """The MCP servers an account's own settings name."""
    return _servers_of(_settings(home / "opencode.json"))


def _servers_of(settings: Mapping[str, Any]) -> tuple[str, ...]:
    mcp = settings.get("mcp")
    held = mcp.get("servers") if isinstance(mcp, dict) else None
    return tuple(held) if isinstance(held, dict) else ()


def _settings(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        held = json.loads(regular_files.read_regular_text(path))
    except (OSError, UnicodeError, ValueError) as exc:
        raise ValueError(f"opencode's {path} cannot be read as JSON ({exc})") from exc
    if not isinstance(held, dict):
        raise ValueError(f"opencode's {path} is not a JSON object")
    return held


def _keep(path: Path, holds: Mapping[str, Any]) -> None:
    if not path.exists() or _settings(path) != holds:
        write_replacing(path, json.dumps(holds, indent=2) + "\n", owner_only=True)


def taken(args: Sequence[str], *names: str) -> tuple[str | None, list[str]]:
    """The last value ``args`` give one of ``names``, and ``args`` without any of them."""
    found = list(option_occurrences(args, *names))
    gone = {at for item in found for at in (item.index, item.value_index)}
    left = [word for at, word in enumerate(args) if at not in gone]
    return (found[-1].value if found else None), left


def copied(
    session: str, whose: Path, home: Path, *, cwd: Path, binary: str, env: Mapping[str, str]
) -> str:
    """A copy of ``session``, of the account ``whose``, on the account at ``home``, for an agent
    in ``cwd``. ``ValueError`` where there is none."""
    new = new_session_id()
    quiet = {"update": "disable", "share": "disabled"}
    bare = {name: value for name, value in env.items() if not name.startswith(OWN_VARS)}
    bare |= opencode_trust.OFF  # nothing here needs a project's settings
    opencode_sessions.copy(
        session,
        new,
        source=(whose, {**bare, **environment(quiet, whose)}),
        target=(home, {**bare, **environment(quiet, home)}),
        cwd=cwd,
        binary=binary,
    )
    return new


def finish(argv: Sequence[str], env: dict[str, str], *, home: Path) -> AgentStart:
    """How opencode is started, from the launch's whole ``argv`` and ``env``, which gets its
    variables: the model, the effort and the permission go from both into the launch's settings,
    the first message to its door, and the session is named. ``ValueError`` for a launch rlx could
    not follow."""
    model, words = taken(argv[1:], *MODEL_FLAGS)
    effort, words = taken(words, *EFFORT_FLAGS)
    whose, words = taken(words, FORK_FLAG)
    asked = opencode_start.asked(words)
    if asked.last:
        raise ValueError("opencode's --continue does not say which session: use --session <id>")
    if asked.folder is not None:
        raise ValueError(
            f"an rlx agent works in the folder it is started in, and {asked.folder} is no option "
            "of opencode's window: start it there"
        )
    session = asked.session
    intent = opencode_permissions.carried(env, env.get("AISQUARE_ROLE", ""))
    env.pop(opencode_permissions.INTENT_ENV, None)
    layer = json.loads(env.pop(LAYER_ENV, "") or "{}")
    shell = shell_values(env, home)
    for name in [name for name in env if name.startswith(OWN_VARS)]:
        del env[name]
    _plugin_may_run(home, "rlx could not see or guide this agent")
    folder = Path.cwd()
    there = _works_in(home, session) if session and not whose else None
    if there is not None and not there.samefile(folder):
        raise ValueError(f"{session} works in {there}, not in {folder}: start it there")
    started = opencode_trust.started(folder, home)
    plugin = opencode_copy.hold(home)
    prepare_home(home, started)
    if whose and session:
        session = copied(session, Path(whose), home, cwd=folder, binary=argv[0], env=env)
    session = session or new_session_id()
    start = opencode_start.window(argv[0], home=home, session=session, options=asked.options)
    assert start.folder is not None
    door, key = opencode_door.open_door(session)
    if asked.prompt:
        spawned = bool(env.get(FLEET_AGENT_ENV_VAR))
        opencode_door.leave_first(door, key, asked.prompt, spawned=spawned)
    settings = content(
        session=session,
        hook=selfcli.argv_for(["hook", GENERIC_HOOK, "--agent", AGENT, "--config-dir", str(home)]),
        door=door,
        key=key,
        journal=home / JOURNALS,
        shell=shell,
        intent=intent,
        model=model,
        effort=effort,
        layer=layer,
        plugin=plugin,
        window=start.folder,
        folder=folder,
        above=None if started.off else opencode_trust.above(folder),
        # A person's answers about projects, rlx's plugin, and the sign-ins: this account's, the
        # others', and those of the opencode a person starts themselves.
        closed=(
            home / opencode_trust.FILE,
            home / opencode_copy.FOLDER,
            home.parent / "*" / opencode_home.DATABASE,
            *opencode_home.plain_databases(shell),
        ),
        models=opencode_models.options(home, project=not started.off),
    )
    if started.off:
        off, kept = opencode_trust.without_settings(folder)
        env.update(off)
        settings.update(kept)
    env.update(environment(settings, home))
    return start
