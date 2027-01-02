"""User-facing configuration commands, backed by ``core.config``."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from aisquare.core import config as core_config
from aisquare.core import paths, role_names
from aisquare.core import program as prog
from aisquare.core.agent_adapters import recorded_adapter
from aisquare.core.config import (
    DONT_ASK_STOP,
    ICON_STYLES,
    MANAGER_LINES,
    POWER_SAVER_RANGES,
    AccountsSettings,
    AppConfig,
    Key,
    OneModelSettings,
    OwnNames,
    PowerSaverSettings,
    RoleLaunchProfile,
    UiSettings,
    key_path,
    load_config,
    save_config,
    written_whole_for_old_builds,
)
from aisquare.core.role_names import RoleNames
from aisquare.models import ClaudeAccount, RedactionLevel


def list_values() -> AppConfig:
    """Return the fully-resolved configuration: the system defaults with your changes on top,
    and ``[experimental] remote`` while undecided as it reads (#46: the home's own Remote,
    ``core.experimental.remote_set_up``), so ``config list`` and ``get`` always show it."""
    config = load_config()
    if config.experimental.remote is None:
        from aisquare.core import experimental

        config.experimental.remote = experimental.remote_set_up()
    return config


def overrides() -> dict[str, Any]:
    """The settings the user's file sets, nested as it holds them: yours. Every value that
    differs from the system default, and a key set at the default's own value (CF1); every
    other setting follows the system default (``core.config.yours``)."""
    return core_config.yours()


def held_keys() -> frozenset[Key] | None:
    """The settings the user's file holds, by path (``core.config.held_keys``), read before a
    change so that its Undo can take a key it added back out (:func:`added_since`). ``None``
    when the file cannot be read: nothing is then known to be added."""
    try:
        return core_config.held_keys()
    except Exception:
        return None


def added_since(held: frozenset[Key] | None) -> frozenset[Key]:
    """The keys the user's file holds now and did not hold at ``held`` (:func:`held_keys`): what
    a change in between set for the first time ever, which its ctrl+z takes back to not set
    (CF1). Nothing when either read failed: an Undo then puts the old value back, as before."""
    now = held_keys()
    if held is None or now is None:
        return frozenset()
    return now - held


def reset_settings() -> Path | None:
    """Every setting back to its system default; returns where the user's file was moved.

    ``None`` when there was nothing to reset — no file, or one that holds no setting —
    and nothing moved: every setting is at its default already. See
    ``core.config.reset_config``, which keeps ``[service]``: the person's choice about the
    rlx service's login item (the manager's decision on #33), read from the file's text when
    it does not parse. When nothing of it could be read, the choice is recorded as the OS has
    it for the default home, so no later init adds an item the person had turned off (review
    of #33, round 3), as ``init --reinit --yes`` does.
    """
    try:
        load_config()
        unreadable = False
    except Exception:  # what reset_config is the repair of
        unreadable = True
    backup = core_config.reset_config(by_an_agent=reset_keeps_the_owners())
    if backup is not None and unreadable:
        from aisquare.services import service_login

        service_login.record_from_the_item()
    return backup


POWER_SAVER_KEPT = (
    "[power_saver] is kept as it was: power saver is the owner's switch, and this ran from a "
    "fleet agent's environment"
)
"""What a reset or ``init --reinit`` from an agent's environment says it left alone."""


ONE_MODEL_KEPT = (
    "[agents.one_model] is kept as it was: one model for every agent is the owner's switch, and "
    "this ran from a fleet agent's environment"
)
"""The same, of the one model for every agent (UM1)."""


NAMES_KEPT = (
    "[ui] names is kept as it was: what the roles are called is the owner's to say, and this ran "
    "from a fleet agent's environment"
)
""":data:`POWER_SAVER_KEPT`, for the names a person calls their agents by (NT1)."""


def reset_keeps_the_owners() -> bool:
    """Whether a reset here leaves ``[power_saver]``, ``[agents.one_model]`` and what the roles are
    called as they are: run from a fleet agent's environment, where they are not this process's to
    change (``fleet.from_the_owner``), as ``rlx power-saver`` and ``config set`` refuse them (PS1,
    UM1, NT1)."""
    from aisquare.services import fleet as fleet_service

    return not fleet_service.from_the_owner()


def kept_by_a_reset() -> tuple[str, ...]:
    """What a reset here says it keeps (:data:`POWER_SAVER_KEPT`, :data:`ONE_MODEL_KEPT`,
    :data:`NAMES_KEPT`): from an agent's environment (:func:`reset_keeps_the_owners`), what the
    file holds a key of, one at the default's own value included (CF1: the person's). One that
    will not read keeps nothing: all three read as their defaults there already."""
    if not reset_keeps_the_owners():
        return ()
    try:
        held = core_config.held_keys()
    except Exception:  # unreadable: what a reset repairs, all at their defaults
        return ()
    return tuple(
        said
        for said, keys in (
            (POWER_SAVER_KEPT, power_saver_held(held)),
            (ONE_MODEL_KEPT, one_model_held(held)),
            (NAMES_KEPT, role_names_held(held)),
        )
        if keys
    )


def power_saver_held(held: Collection[Key] | None) -> list[Key]:
    """The ``[power_saver]`` keys of ``held`` (:func:`held_keys`): what an agent's reset or
    ``init --reinit`` keeps as the person's."""
    return sorted(key for key in held or () if key[:1] == ("power_saver",))


def one_model_held(held: Collection[Key] | None) -> list[Key]:
    """The ``[agents.one_model]`` keys of ``held``, kept the same way (UM1)."""
    return sorted(key for key in held or () if key[:2] == ONE_MODEL)


def role_names_held(held: Collection[Key] | None) -> list[Key]:
    """The keys of ``held`` that say what the roles are called (``core.config.OWNERS_NAMES``)."""
    return sorted(key for key in held or () if _is_a_role_name(key))


def _is_a_role_name(key: Key) -> bool:
    return key[:1] == ("ui",) and key[1:2] in [(name,) for name in core_config.OWNERS_NAMES]


def ui_settings() -> UiSettings:
    """The ``[ui]`` section; defaults when the config is unreadable (fail-open), as
    ``fleet.settings`` reads ``[fleet]``: a broken file costs a display preference, never
    the UI."""
    try:
        return load_config().ui
    except Exception:
        return UiSettings()


SilenceSetting = tuple[bool, bool]
"""``[ui] bell`` and ``[ui] critical_while_silenced``, as :func:`silence_setting` read them."""


def silence_setting() -> SilenceSetting | None:
    """``[ui] bell`` and ``[ui] critical_while_silenced`` as the file holds them now, for a
    running app that follows a switch turned elsewhere: silence mode (OA2), or its critical-only
    choice (SM1), turned in another asq, or in ``board -w``'s asq, reaches it with its next fleet
    read. ``None`` when the file cannot be read: the app keeps what it shows, rather than fall
    back to the defaults halfway through a run (a file being edited is no click on the
    toggle)."""
    try:
        ui = load_config().ui
    except Exception:
        return None
    return ui.bell, ui.critical_while_silenced


def asks_first(kind: str) -> bool:
    """Whether the ``kind`` action (``stop``, ``pause``, ``restart``, or one added later) asks
    before it acts: not when its box was ticked *Don't ask again* (``[ui] dont_ask``).

    Read from the file at each press, never held: a tick in one asq is the other's answer at
    its next press. An unreadable file asks (:func:`ui_settings` fails open to the defaults):
    a box too many costs a click, a stop too many costs an agent."""
    return kind not in ui_settings().dont_ask


def stop_asking_first(kind: str) -> UiSettings:
    """A box's *Don't ask again*, ticked at its verb: ``kind`` joins ``[ui] dont_ask`` (Stop's
    in ``confirm_stop`` too, for older releases), and ``[ui]`` is returned as the file now
    holds it.

    Raises what ``load_config`` raises on an unreadable file, having written nothing: a
    default config saved over a broken one would lose every setting it held for one
    preference.
    """
    config = load_config()
    if kind not in config.ui.dont_ask:
        config.ui.dont_ask.append(kind)
    config.ui.confirm_stop = DONT_ASK_STOP not in config.ui.dont_ask
    save_config(config)
    return config.ui


def ask_first_again() -> UiSettings:
    """*Ask again before every action*: ``[ui] dont_ask`` emptied, every kind in it, those a
    later release added included, and Stop's ``confirm_stop`` back on. Returns ``[ui]`` as the
    file now holds it; raises, having written nothing, as :func:`stop_asking_first` does."""
    config = load_config()
    config.ui.dont_ask = []
    config.ui.confirm_stop = True
    save_config(config)
    return config.ui


DISPLAY_KEYS = (
    "show_usage",
    "show_agent_marks",
    "show_live_count",
    "fade_unfocused",
    "bell",
    "critical_while_silenced",
    "board_autoscroll",
    "always_show_project_path",
    "ask_for_star",
    "offer_your_week",
    "show_power_saver_toggle",
)
"""The ``[ui]`` switches App settings' Display tab saves as each is toggled."""


def set_display_choice(key: str, on: bool, *, unset: Collection[Key] = ()) -> UiSettings:
    """One Display switch, saved alone at its toggle, and ``[ui]`` as the file now holds it:
    written even at the default, the person's choice (CF1). ``unset``: the keys this takes
    back out of the file, its Undo of a first change (:func:`added_since`).

    ``KeyError`` for a key that is not one of :data:`DISPLAY_KEYS`; raises, having written
    nothing, on an unreadable file, as :func:`stop_asking_first` does."""
    if key not in DISPLAY_KEYS:
        raise KeyError(key)
    config = load_config()
    setattr(config.ui, key, on)
    save_config(config, chosen=[("ui", key)], unset=unset)
    return config.ui


def set_auto_usage(on: bool, *, unset: Collection[Key] = ()) -> AccountsSettings:
    """Automatic usage management (OA10), ticked on the Accounts page: saved alone at its
    toggle, even at the default, and ``[accounts]`` as the file now holds it. ``pick`` and
    ``prefer`` stay as they are: while it is on, launches pick by room in its order
    (``AccountsSettings.by_room``, ``AccountsSettings.order``), and off, they apply again.
    ``unset``, and what it raises, as :func:`set_display_choice`."""
    config = load_config()
    config.accounts.auto_usage = on
    save_config(config, chosen=[("accounts", "auto_usage")], unset=unset)
    return config.accounts


def set_one_model(
    agent: str,
    *,
    on: bool,
    model: str,
    effort: str | None,
    unset: Collection[Key] = (),
) -> OneModelSettings:
    """One model and effort for every agent of one kind (``[agents.one_model.<agent>]``, UM1),
    set on the Accounts page: saved alone, and as the file now holds it. ``effort`` ``None`` is
    the model's own default. The roles' own models stay as they are: off, they apply again.
    ``ValueError`` for a name that is no model's; :class:`NotTheOwners` from a fleet agent's
    environment; ``unset``, and what else it raises, as :func:`set_display_choice`."""
    from aisquare.services.one_model import clean_name

    _owners_one_model()
    config = load_config()
    held = OneModelSettings(on=on, model=clean_name(model), effort=effort)
    config.agents.one_model[agent] = held
    at = ("agents", "one_model", agent)
    gone = [(*at, "effort")] if effort is None else []
    chosen = [(*at, "on"), (*at, "model"), *([(*at, "effort")] if effort is not None else [])]
    save_config(config, chosen=[key for key in chosen if key not in unset], unset=[*unset, *gone])
    return held


def try_one_model_again(agent: str, slot: int) -> None:
    """*Try again* on the Accounts page: have ``slot``'s account of ``agent``, which could not run
    the one model for every agent, asked for it once more (``one_model.try_again``). A choice of
    the person's as the tick is: :class:`NotTheOwners` from a fleet agent's environment."""
    from aisquare.services.one_model import try_again

    _owners_one_model()
    try_again(agent, slot)


def set_icon_style(style: str, *, unset: Collection[Key] = ()) -> UiSettings:
    """Display's *Icons* (``[ui] icons``, IC1), saved alone as it is chosen, as a Display switch
    is (:func:`set_display_choice`), even the default's own set, and ``[ui]`` as the file now
    holds it. ``ValueError`` for a style that is not one of ``ICON_STYLES``; raises, having
    written nothing, on an unreadable file."""
    if style not in ICON_STYLES:
        raise ValueError(f"no such icon style: {style!r}")
    config = load_config()
    config.ui.icons = style
    save_config(config, chosen=[("ui", "icons")], unset=unset)
    return config.ui


def set_manager_line(line: str, *, unset: Collection[Key] = ()) -> UiSettings:
    """Display's *Managers' line* (``[ui] manager_line``, MM2), saved as :func:`set_icon_style`
    saves *Icons*. ``ValueError`` for a line that is not one of ``MANAGER_LINES``."""
    if line not in MANAGER_LINES:
        raise ValueError(f"no such line: {line!r}")
    config = load_config()
    config.ui.manager_line = line
    save_config(config, chosen=[("ui", "manager_line")], unset=unset)
    return config.ui


def set_names(
    theme: str, own: Mapping[str, str] | None = None, *, unset: Collection[Key] = ()
) -> UiSettings:
    """Display's *Names* (``[ui] names``, NT1), saved as :func:`set_icon_style` saves *Icons*;
    ``own``, the person's own names, role by role, are saved with it (``[ui.own_names]``).
    ``ValueError`` for a theme there is not, or a name that cannot be one, and
    :class:`NotTheOwners` from a fleet agent's environment: the names are the person's to pick."""
    if theme not in role_names.CHOICES:
        raise ValueError(f"no such names: {theme!r}")
    _owners_names()
    config = load_config()
    wrong = role_names.refused(own, config.fleet.roles) if own is not None else None
    if wrong is not None:
        raise ValueError(wrong[1])
    config.ui.names = theme
    chosen: list[Key] = [("ui", "names")]
    if own is not None:
        before = config.ui.own_names.model_dump()
        config.ui.own_names = OwnNames.model_validate(dict(own))
        after = config.ui.own_names.model_dump()
        chosen += [("ui", "own_names", role) for role in after if after[role] != before[role]]
    save_config(config, chosen=chosen, unset=unset)
    return config.ui


def called_now() -> RoleNames:
    """What the roles are called as the file has it now (NT1); the plain names where it cannot be
    read (fail-open, as :func:`ui_settings`)."""
    try:
        return load_config(copy=False).called
    except Exception:
        return RoleNames()


def wrong_name(typed: Mapping[str, str]) -> tuple[str, str] | None:
    """``role_names.refused`` beside the roles there are: what the form of a person's own names
    says before it saves them."""
    return role_names.refused(typed, fleet_roles())


def fleet_roles() -> tuple[str, ...]:
    """The roles ``[fleet.roles]`` has, none where the file cannot be read."""
    try:
        return tuple(load_config(copy=False).fleet.roles)
    except Exception:
        return ()


def power_saver_settings() -> PowerSaverSettings:
    """``[power_saver]`` (PS1); the defaults, power saver off, when the config is unreadable
    (fail-open, as :func:`ui_settings`): a broken file never holds an agent back."""
    try:
        return load_config(copy=False).power_saver.model_copy()
    except Exception:
        return PowerSaverSettings()


def power_saver_setting() -> PowerSaverSettings | None:
    """``[power_saver]`` as the file holds it now, for a running app's sidebar mark and its
    tick (PS1), read with each fleet frame. ``None`` when the file cannot be read: the app keeps
    what it shows, as :func:`silence_setting`, rather than drop the mark halfway through."""
    try:
        return load_config(copy=False).power_saver.model_copy()
    except Exception:
        return None


class NotTheOwners(Exception):
    """A change to power saver asked for from a fleet agent's environment (PS1): its switch and
    its limits are the owner's, as ending a pause is (``fleet._paused_by_the_owner``); or to the
    kill guard's switch (``fleet.kill_guard``), which no agent turns off; or to the one model for
    every agent (UM1). Nothing
    was written; the message says whom to ask and how they do it: at a shell, an agent's, the
    command the owner runs; in asq (an asq started from an agent's shell), rlx's own places,
    never a command (R13, ``program.shell_advice``)."""


OUTSIDE_AN_AGENT = "in rlx opened outside the agents' sessions"
"""Where asq says power saver is changed when its own process may not (R13): the owner's rlx."""


def _owners_alone(
    change: str, how: str, *, whose: str = "power saver is the owner's switch"
) -> None:
    """Refuse, having written nothing, a change this process may not make to what ``whose``
    says: one asked for from a fleet agent's environment, other than the captain's own call path
    (``fleet.from_the_owner``). ``change`` is what was asked, ``how`` the owner's way to it,
    a command at a shell and rlx's own places in asq (each caller's ``shell_advice``). asq
    says why this rlx may not, rather than "ask the owner": the person reading it opened rlx
    from an agent's shell, and is likely the owner (R13; tester of QT1)."""
    from aisquare.services import fleet as fleet_service

    if fleet_service.from_the_owner():
        return
    raise NotTheOwners(
        prog.shell_advice(
            f"{whose}, and only the owner {change} — ask the owner: "
            f"their {how}; nothing was changed",
            f"{whose}, and this rlx runs in an agent's session, so nothing was changed: {how}",
        )
    )


ONE_MODEL: Key = ("agents", "one_model")
"""Where the one model for every agent is kept, a table for each kind of agent (UM1)."""


def _owners_one_model() -> None:
    """The one model for every agent is the person's to choose: it decides what every agent
    runs, the one that asks among them, over what each role is set to."""
    _owners_alone(
        "chooses it",
        prog.shell_advice(
            "tick and lists on the Accounts page of rlx choose it",
            f"the Accounts page, {OUTSIDE_AN_AGENT}, chooses it",
        ),
        whose="the one model for every agent is the owner's switch",
    )


def _owners_switch(on: bool) -> None:
    word = "on" if on else "off"
    _owners_alone(
        f"turns it {word}",
        prog.shell_advice(
            f"`{prog.word()} power-saver {word}` (or Power saver in rlx's settings, or the "
            f"tray's menu) turns it {word}",
            f"the tray's menu, or Power saver {OUTSIDE_AN_AGENT}, turns it {word}",
        ),
    )


def _owners_names() -> None:
    """What a person calls their roles (NT1). Other agents read the names as their person's own
    words, so none of them may write one."""
    _owners_alone(
        "picks them",
        prog.shell_advice(
            f"`{prog.word()} config set ui.names <theme>` (or Names in rlx's settings, under "
            "Display) does it",
            f"Names under Display, {OUTSIDE_AN_AGENT}, does it",
        ),
        whose="the names of the roles are the owner's",
    )


def _owners_limits() -> None:
    _owners_alone(
        "moves its limits",
        prog.shell_advice(
            f"`{prog.word()} power-saver on --cpu <percent> --memory <percent>` (or the sliders "
            "under Power saver in rlx's settings) moves them",
            f"the sliders under Power saver, {OUTSIDE_AN_AGENT}, move them",
        ),
    )


def set_power_saver(on: bool) -> PowerSaverSettings:
    """Power saver's switch (``[power_saver] enabled``), saved alone: what App settings' switch,
    the tray's item and ``rlx power-saver on|off`` all write. ``[power_saver]`` as the file now
    holds it; raises, having written nothing, on an unreadable file, as
    :func:`stop_asking_first` does, and :class:`NotTheOwners` from a fleet agent's
    environment: the switch is the owner's."""
    _owners_switch(on)
    config = load_config()
    config.power_saver.enabled = on
    save_config(config, chosen=[("power_saver", "enabled")])  # even off: the person's (CF1)
    return config.power_saver


def set_power_saver_limit(key: str, percent: float) -> PowerSaverSettings:
    """One of power saver's limits (``cpu_percent`` or ``memory_percent``), saved alone, put on
    its range's nearest step first (``core.config.POWER_SAVER_RANGES``). ``[power_saver]`` as
    the file now holds it, whose :attr:`~aisquare.core.config.PowerSaverSettings.clamped` says
    when the value given was moved. ``KeyError`` for another key; raises, having written
    nothing, on an unreadable file, and :class:`NotTheOwners` from a fleet agent's
    environment."""
    if key not in POWER_SAVER_RANGES:
        raise KeyError(key)
    _owners_limits()
    config = load_config()
    data = config.power_saver.model_dump()
    data[key] = percent
    config.power_saver = PowerSaverSettings.model_validate(data)
    save_config(config, chosen=[("power_saver", key)])  # even at the default: the person's
    return config.power_saver


def put_power_saver_back(
    before: PowerSaverSettings, *, unset: Collection[Key] = ()
) -> PowerSaverSettings:
    """App settings' ctrl+z: ``[power_saver]`` as it was before a change, in one save that names
    no key as set. A key the file held keeps its value; the keys the change set for the first
    time ever (``unset``, :func:`added_since`) leave the file, so each follows the system
    default again (CF1). Not through the setters: each writes the key it touches as the
    person's, so an Undo of the switch would have set both limits. The owner's alone, as the
    change was; raises, having written nothing, on an unreadable file."""
    _owners_alone(
        "puts it back",
        prog.shell_advice(
            "ctrl+z under Power saver in rlx's settings puts it back",
            f"ctrl+z under Power saver, {OUTSIDE_AN_AGENT}, puts it back",
        ),
    )
    config = load_config()
    config.power_saver = PowerSaverSettings(
        enabled=before.enabled,
        cpu_percent=before.cpu_percent,
        memory_percent=before.memory_percent,
    )
    save_config(config, unset=unset)
    return config.power_saver


def clamped_on_set(key: str, given: str, stored: str) -> str | None:
    """What ``config set`` says when a power saver limit it set was moved onto its range
    (PS1: a clamp is said, never silent), else ``None``."""
    section, _, name = key.partition(".")
    span = POWER_SAVER_RANGES.get(name) if section == "power_saver" else None
    if span is None or given.strip() == stored:
        return None
    return (
        f"{name} is {span.low} to {span.high} in steps of {span.step}: {given.strip()} "
        f"was moved to {stored}"
    )


def anything_to_reset() -> bool:
    """Whether the user's file holds a setting a reset would undo.

    See ``core.config.holds_a_setting``.
    """
    return core_config.holds_a_setting()


def get_value(key: str) -> str:
    """Return one configuration value as a string. Raises ``KeyError`` if unknown."""
    return _format(_navigate(_with_its_choice(list_values().model_dump(mode="json"), key), key))


def _with_its_choice(data: dict[str, Any], key: str) -> dict[str, Any]:
    """``data`` with the one model for every agent (UM1) as it is until somebody chooses one,
    where ``key`` is of an agent that takes part in it and the file says nothing of it yet: off,
    and so a setting that ``config get`` and ``config set`` know."""
    path = key_path(key)
    if path[:2] == ONE_MODEL and len(path) > 2:
        kind = recorded_adapter(path[2])
        if kind is not None and kind.id == path[2] and kind.model_list is not None:
            held = data["agents"]["one_model"]
            held.setdefault(kind.id, OneModelSettings().model_dump(mode="json"))
    return data


def set_value(key: str, value: str) -> str:
    """Set one configuration value, save, and return the stored value. The key is written even
    when the value is the system default's: the person set it, so a later release's new
    default does not move it (CF1).

    Raises ``KeyError`` for an unknown key and ``ValueError`` for an invalid value; a
    ``power_saver`` key, ``fleet.kill_guard``, ``agents.one_model`` and a name of the roles
    (:func:`_is_a_role_name`) raise :class:`NotTheOwners` from a fleet agent's environment (PS1,
    UM1, NT1). A name that cannot be one is refused as the form refuses it: kept, it would read
    back and never show.
    """
    _owners_key(key)
    config = load_config()
    data = _with_its_choice(config.model_dump(mode="json"), key)
    _assign(data, key, value)
    _own_name_holds(config, key_path(key), value)
    _stop_set_in_step(data, key)
    try:
        config = AppConfig.model_validate(data)
    except ValidationError as exc:
        raise ValueError(f"invalid value for {key!r}: {value!r}") from exc
    save_config(config, chosen=[key])
    return get_value(key)


def _own_name_holds(config: AppConfig, key: Key, value: str) -> None:
    """``ValueError`` where ``key`` is a role's own name (``ui.own_names.coder``) and ``value``
    cannot be it, beside the names the other roles have."""
    if key == ("ui", "own_names"):
        raise ValueError("ui.own_names holds a name for each role: set ui.own_names.coder, say")
    if key[:2] != ("ui", "own_names"):
        return
    typed = {**config.ui.own_names.model_dump(), key[2]: ""}
    held = role_names.names_of(role_names.OWN, typed, config.fleet.roles).names
    wrong = role_names.refused({**held, key[2]: value}, config.fleet.roles)
    if wrong is not None:
        raise ValueError(wrong[1])


KILL_GUARD = "fleet.kill_guard"
"""The kill guard's switch (``core.kill_guard.SWITCH``): no agent turns it off. A reset from an
agent's environment, which keeps power saver's, puts this one back on."""


def _owners_key(key: str) -> None:
    """``config set`` or ``config unset`` of a ``power_saver`` key (PS1), of the kill guard's
    switch, of the one model for every agent (UM1) or of what the roles are called (NT1): the
    owner's alone, refused before anything is read or written."""
    if _is_a_role_name(key_path(key)):
        _owners_names()
    if key == KILL_GUARD:
        _owners_alone(
            "sets it",
            prog.shell_advice(
                f"`{prog.word()} config set {key} true|false` does it",
                "it is changed in a terminal outside the agents' sessions",
            ),
            whose="the kill guard is the owner's switch",
        )
    if key.partition(".")[0] == "power_saver":
        _owners_alone(
            "turns it on or off or moves its limits",
            prog.shell_advice(
                f"`{prog.word()} power-saver on|off` (or Power saver in rlx's settings) does it",
                f"Power saver, {OUTSIDE_AN_AGENT}, does it",
            ),
        )
    if key_path(key)[:2] == ONE_MODEL:
        _owners_one_model()


def unset_value(key: str) -> str:
    """``config unset``: ``key`` taken out of the user's file, so it follows the system default
    from now on, a later release's new one included; returns the value it now reads. A key
    the file does not hold is left as it is.

    Stop's choice is said in two keys (``ui.confirm_stop`` and ``ui.dont_ask``'s ``stop``,
    :func:`_stop_set_in_step`), and the one left would say it again, so the unset key would
    not read back as the default. ``ui.dont_ask`` unset takes both out. ``ui.confirm_stop``
    unset takes ``stop`` out of ``dont_ask`` and keeps the other kinds there, each another
    action's "don't ask" the person chose; ``dont_ask`` goes too when nothing else is left
    in it (tester of CF1).

    ``KeyError`` for a key that is not a setting with a system default (a role binding's
    field has ``team bind --unset`` and ``--clear``). ``ValueError`` for a key of a role's
    table (``fleet.roles.coder.worktree``): every save writes those tables whole for older
    builds, so the key would stay in the file at today's value, not follow the default
    (review of CF1). Raises, having written nothing, on an unreadable file, and
    :class:`NotTheOwners` for a ``power_saver`` key, ``fleet.kill_guard``, ``agents.one_model`` or
    a name of the roles from a fleet agent's environment (PS1, UM1, NT1)."""
    _owners_key(key)
    defaults = _with_its_choice(AppConfig().model_dump(mode="json"), key)
    _navigate(defaults, key)
    if written_whole_for_old_builds(key_path(key)):
        raise ValueError(
            f"{key} is in a role's table, which every save writes whole: it cannot be unset; "
            f"`config set {key} <value>` sets it"
        )
    data = _with_its_choice(load_config().model_dump(mode="json"), key)
    _navigate(data, key)
    keys: tuple[str, ...] = (key,)
    if key == "ui.dont_ask":
        keys = _STOP_PAIR
    elif key == "ui.confirm_stop":
        others = [kind for kind in data["ui"]["dont_ask"] if kind != DONT_ASK_STOP]
        data["ui"]["dont_ask"] = others
        if others == defaults["ui"]["dont_ask"]:
            keys = _STOP_PAIR
    for each in keys:
        *parents, last = each.split(".")
        node, default = data, defaults
        for part in parents:
            node, default = node[part], default[part]
        node[last] = default[last]
    save_config(AppConfig.model_validate(data), unset=keys)
    return get_value(key)


def picked_by(key: str) -> list[ClaudeAccount]:
    """The accounts that rlx picks by itself only because the switch ``key``
    (``core.experimental.OUTGROWN``) is on in the user's file: an earlier rlx enabled them
    (``claude_accounts.enabled_before``)."""
    from aisquare.core.claude_accounts import auto_selectable
    from aisquare.services import claude_accounts

    return [
        account
        for account in claude_accounts.enabled_before()
        if key == f"experimental.{account.agent}" and auto_selectable(account)
    ]


def drop_outgrown(key: str) -> None:
    """``config unset`` of a switch no release from this one on has
    (``core.experimental.OUTGROWN``): out of the user's file, where it holds one."""
    save_config(load_config(), unset=[key])


_STOP_PAIR = ("ui.confirm_stop", "ui.dont_ask")
"""Stop's choice, said in two keys for the releases before ``dont_ask`` (R17): unset together."""


def reads_the_default(key: str) -> bool:
    """Whether ``key`` reads as its system default now, as loaded (``experimental.remote``
    undecided, before ``list_values`` resolves it): what ``config unset`` checks before it
    says the key follows the default. ``KeyError`` for a key that is not a setting."""
    defaults = _with_its_choice(AppConfig().model_dump(mode="json"), key)
    now = _with_its_choice(load_config().model_dump(mode="json"), key)
    return bool(_navigate(now, key) == _navigate(defaults, key))


TURNED_OFF = {
    "fleet.revive_killed": "An agent that something outside rlx kills now stays down until you "
    "restart it.",
    "fleet.continue_after_outage": "An agent whose turn failed because the network was down now "
    "waits at its prompt until you tell it to go on.",
    KILL_GUARD: "Agents that start from now on may stop processes by name or pattern, so one "
    "agent's mistake can end the others.",
    "fleet.close_teach_auto_mode": "Claude Code's question about teaching auto mode now stays up "
    "in an agent's window until you answer it.",
}
"""What turning each of these switches off means, in one line."""

KILL_GUARD_ON = "Agents already running without it get it when they restart."
"""What turning the kill guard back on does not do by itself, in one line."""


def what_it_changes(key: str, stored: str) -> str | None:
    """One line on what a change does, for a key whose name says less than it means:
    ``capture.enabled`` off stops storing prompts but not the board or the CI experiment
    (#268); ``redaction.level`` off sends a pasted key with the text it was pasted into,
    everywhere the level governs: shipping, the CI experiment and a hand-over's brief to
    another agent (SH2: it was set in silence, and said only by a doctor row nobody had a
    reason to read); ``fleet.busy_hold_minutes``, whatever it is set to, no longer makes an
    agent wait longer than 15 s on a busy machine (AD1): it sets how long a burst of new
    agents counts, so nobody sets 5 minutes to hold agents for 5; and each switch of
    :data:`TURNED_OFF`, off, and the kill guard's, on. ``None`` for every other key."""
    if stored == "false" and key in TURNED_OFF:
        return TURNED_OFF[key]
    if stored == "true" and key == KILL_GUARD:
        return KILL_GUARD_ON
    if key == "capture.enabled" and stored == "false":
        return (
            "Prompts are no longer stored or spooled; turn metrics (no text), teammate "
            "updates and the CI experiment, if you turned it on, carry on."
        )
    if key == "redaction.level" and stored == RedactionLevel.off.value:
        from aisquare.services.explainability import redaction_off_said

        return (
            f"{redaction_off_said(RedactionLevel.off)} What is kept on this machine is unchanged."
        )
    if key == "fleet.busy_hold_minutes":
        from aisquare.services.fleet import span_said

        minutes = float(stored)
        if minutes <= 0:
            return (
                "Agents held while the machine is busy may try again at once, and each try "
                "reads the machine again; with 0, no burst of new agents is counted, so the "
                "burst guard is off."
            )
        return (
            "Agents held while the machine is busy still wait 15 s at most; this sets how long "
            f"a burst of new agents counts ({span_said(minutes)}), and can make a hold shorter, "
            "never longer."
        )
    return None


def set_redaction(level: RedactionLevel) -> str:
    """Set the capture redaction level and return it."""
    config = load_config()
    config.redaction.level = level
    save_config(config, chosen=[("redaction", "level")])
    return level.value


# ─── Role launch bindings (`aisquare team bind`) ─────────────────────────────
#
# Config mutation lives here rather than in `cli/team.py` so the CLI layer stays
# presentation-only: parse flags, call one function, render the result. The
# merge rules below are domain decisions, and a decision buried in a command
# body can only be tested through a CliRunner.


def role_bindings() -> dict[str, RoleLaunchProfile]:
    """Every role's launch binding, keyed by role."""
    return load_config().team.profiles


def bind_role(
    role: str,
    *,
    agent_bin: str | None = None,
    agent: str | None = None,
    env: dict[str, str] | None = None,
    env_files: dict[str, str] | None = None,
    unset: Sequence[str] = (),
    args: Sequence[str] = (),
    account: str | None = None,
    clear_account: bool = False,
) -> RoleLaunchProfile:
    """Merge a launch binding into ``role`` and persist it (:func:`merge_binding`).

    ``team bind`` resolves the binding this would store before calling this, as the
    role's launch will read it (#100's reopen 5, B5)."""
    config = load_config()
    profile = merge_binding(
        config,
        role,
        agent_bin=agent_bin,
        agent=agent,
        env=env,
        env_files=env_files,
        unset=unset,
        args=args,
        account=account,
        clear_account=clear_account,
    )
    save_config(config)
    return profile


def merge_binding(
    config: AppConfig,
    role: str,
    *,
    agent_bin: str | None = None,
    agent: str | None = None,
    env: dict[str, str] | None = None,
    env_files: dict[str, str] | None = None,
    unset: Sequence[str] = (),
    args: Sequence[str] = (),
    account: str | None = None,
    clear_account: bool = False,
) -> RoleLaunchProfile:
    """Merge a launch binding into ``role`` in ``config``, saving nothing: the complete binding
    :func:`bind_role` stores, which ``team bind`` resolves first (``config.as_if``).

    Env merges **per key** and args **append**, so a second call adds to the
    binding rather than replacing it — otherwise setting a second variable
    would silently drop the first, and the operator would not find out until a
    launch came up on the wrong install. ``unset`` is applied after the merge,
    which makes "replace this one key" a single call. ``env_files`` merges the same
    way, and a key lives in one of the two maps: bound to a file, it leaves ``env``, and
    bound to a value, it leaves ``env_files``. ``unset`` takes a key out of both.

    ``account`` REPLACES rather than merges — a role runs under one account —
    and ``clear_account`` removes it, leaving the rest of the binding alone.
    The reference is stored as typed (slot, alias or email) and resolved at
    launch, so renaming an alias or re-adding a slot changes what it means the
    way the operator would expect; validation that it names a real account is
    the caller's (``team bind`` resolves it before calling this).
    """
    profile = config.team.profiles.setdefault(role, RoleLaunchProfile())
    if agent is not None:
        from aisquare.core.agent_adapters import requested_adapter

        requested_adapter(agent)  # unknown, or one whose experimental switch is off: refused
        profile.agent = agent
    if agent_bin is not None:
        profile.bin = agent_bin
    for key, value in (env or {}).items():
        profile.env[key] = value
        profile.env_files.pop(key, None)
    for key, path in (env_files or {}).items():
        profile.env_files[key] = path
        profile.env.pop(key, None)
    for key in unset:
        profile.env.pop(key, None)
        profile.env_files.pop(key, None)
    profile.args.extend(args)
    if clear_account:
        profile.account = None
    if account is not None:
        # After the clear, never instead of it: an if/elif that read the clear
        # first discarded the account and reported success (review of #205,
        # finding 13). Both CLIs refuse the pair; this order keeps the service
        # honest for any caller that does not.
        profile.account = account
    if clear_account and account is None and not profile.carries_launch:
        # Clearing the only thing bound leaves no binding: the table goes, as
        # `--clear` would take it, rather than an empty `[team.profiles.<role>]`
        # that `launch._declared_roles` would read as an operator-declared role.
        config.team.profiles.pop(role, None)
    return profile


def replace_role_binding(
    role: str,
    *,
    agent_bin: str | None,
    env: dict[str, str],
    args: Sequence[str],
    agent: str | None = None,
) -> RoleLaunchProfile:
    """``role``'s binary, environment and args as an edit form shows them, written whole.

    What ``team bind <role> --clear`` followed by ``team bind <role> --bin … --env …
    --arg …`` leaves: App settings' *Edit* (#98). Through :func:`bind_role`, which merges
    env per key and APPENDS args, an edit that kept an argument wrote it twice. The
    variables bound to a file (``env_files``, secrets the form never shows) and the
    account (which has its own select) stay as they were. ``agent`` is the form's Agent
    field, written whole as the others are: ``None`` (the binary's) clears a pick.
    """
    if agent is not None:
        from aisquare.core.agent_adapters import requested_adapter

        # An unknown agent is refused here, as `bind_role` refuses it, and so is one whose
        # experimental switch is off.
        requested_adapter(agent)
    config = load_config()
    kept = config.team.profiles.get(role, RoleLaunchProfile())
    # A copy, not a new profile: whatever else a binding holds stays, a field added later too.
    profile = kept.model_copy(
        update={
            "bin": agent_bin,
            "agent": agent,
            "env": {key: value for key, value in env.items() if key not in kept.env_files},
            "args": list(args),
        },
        deep=True,
    )
    config.team.profiles[role] = profile
    save_config(config)
    return profile


def role_account_bindings(config: AppConfig | None = None) -> dict[str, str]:
    """Role → the account reference its binding names, for every role that names one.

    ``config`` is a caller's own read of the file, so a surface that needs other
    sections too — App settings — reads it once.
    """
    return {
        role: profile.account
        for role, profile in (config or load_config()).team.profiles.items()
        if profile.account
    }


def clear_role_binding(role: str) -> None:
    """Remove ``role``'s binding — bin, env and args — and persist that.

    One map means one pop: `team.profiles` is the only home a role's launch
    spec has, so a `--clear` cannot leave a second entry behind still steering
    the binary while the operator believes the binding is gone.
    """
    config = load_config()
    config.team.profiles.pop(role, None)
    save_config(config)


def config_path() -> Path:
    """Where bindings are persisted — shown so the operator can hand-edit."""
    return paths.config_path()


def _navigate(data: dict[str, Any], key: str) -> Any:
    node: Any = data
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node:
            raise KeyError(key)
        node = node[part]
    if isinstance(node, dict):
        raise KeyError(key)  # not a leaf value
    return node


def _assign(data: dict[str, Any], key: str, value: str) -> None:
    parts = key.split(".")
    node: Any = data
    for part in parts[:-1]:
        if not isinstance(node, dict) or part not in node:
            raise KeyError(key)
        node = node[part]
    if not isinstance(node, dict) or parts[-1] not in node:
        raise KeyError(key)
    # A list-valued key takes its items comma-separated — the shape `config get`
    # prints for it — so a list can be set from a shell at all; pydantic would
    # refuse the bare string.
    node[parts[-1]] = _split_list(value) if isinstance(node[parts[-1]], list) else value


def _stop_set_in_step(data: dict[str, Any], key: str) -> None:
    """``config set`` of Stop's choice in either key says it in both: the one set wins.

    ``UiSettings`` believes whichever of ``confirm_stop`` and ``dont_ask`` says Stop does
    not ask, so ``confirm_stop true`` beside a ``dont_ask`` that names ``stop`` would have
    read back false; the other key is made to agree before the two are validated."""
    ui = data.get("ui")
    if not isinstance(ui, dict):
        return
    if key == "ui.confirm_stop":
        ui["dont_ask"] = [kind for kind in ui.get("dont_ask", []) if kind != DONT_ASK_STOP]
    elif key == "ui.dont_ask":
        ui["confirm_stop"] = True


def _split_list(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def _format(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return ",".join(str(item) for item in value)
    return str(value)
