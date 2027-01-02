"""The model provider behind a Claude Code slot: Anthropic's, or another provider's.

A provider-backed account is an ordinary managed Claude Code slot (``core.claude_accounts``)
whose model backend is another provider's, authenticated by a key of that provider's: Kimi
Code's Anthropic-compatible endpoint on a Kimi Code Console key, or Amazon Ergo on Amazon
Bedrock on a Bedrock API key, through rlx's own local bridge (``services.bedrock_bridge``:
Bedrock serves no Anthropic Messages API for Ergo). Everything rlx does for a Claude Code slot
(hooks, folder trust, resume, the fleet) holds for it, because the agent is still Claude Code.
This module is the one place that says whether an account is such a slot, and what its
provider is: every other module asks :func:`provider_of` (or :func:`is_provided`, and
:func:`is_kimi` / :func:`is_ergo` for what is one provider's alone) and never reads the
marker's ``provider`` field or the slot's key itself.

**The table.** :data:`PROVIDERS` holds one :class:`Provider` row per provider: its name, label
and identity words, its hosts (Kimi's regions; Bedrock's regions for Ergo), its models and
their context windows, its key file, its default effort and any extra environment, whether a
local bridge stands between Claude Code and it (Ergo's), and whether its tokens are priced
(Ergo: pay per token) or included in a plan (Kimi). Kimi is the first row, unchanged; Amazon
Ergo the second.

**The record.** The slot's marker (``core.claude_accounts.MARKER``) carries a ``provider``
object (:data:`MARKER_FIELD`)::

    "provider": {"name": "kimi", "region": "global",
                 "base_url": "https://api.kimi.ai/coding/", "model": "k3.1-pro",
                 "key_file": "kimi-code.key"}
    "provider": {"name": "ergo", "region": "us-west-2",
                 "base_url": "https://bedrock-runtime.us-west-2.amazonaws.com",
                 "model": "global.amazon.ergo-1.0", "key_file": "ergo-bedrock.key"}

``key_file`` is relative to the slot's directory. A marker without the field is an
Anthropic-backed slot, as every slot made before this module is.

**The key** sits in the slot alone, in a 0600 file, and nowhere else. A Kimi slot's
``settings.json`` names it through ``apiKeyHelper`` (``cat <that file>``), so the key is in no
settings file, no environment rlx builds and no log. An Ergo slot's ``apiKeyHelper`` is the
bridge's, which prints the bridge's LOCAL token: the Bedrock key is read by the bridge alone,
and never reaches Claude Code. :func:`read_key` is the one reader; nothing prints what it
returns.

**The settings** (:func:`settings_env`) are the provider's own Claude Code configuration: its
base URL (Kimi's region's; for Ergo the bridge's loopback URL), the model pinned in
``ANTHROPIC_MODEL``, every ``ANTHROPIC_DEFAULT_*_MODEL`` and the subagents', the default
effort, and the context window. Only the provider's ids are ever written: an id Kimi does not
know falls back, silently, to another model without thinking, and K3.1 Pro refuses a request
with thinking off; the bridge sends every Ergo request to the slot's inference profile.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path, PurePath, PureWindowsPath
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Final, Literal
from urllib.parse import urlparse

from aisquare.core import atomic, locking, parsed_files
from aisquare.core.key_rule import KeyFlaw as KeyFlaw
from aisquare.core.key_rule import key_flaw as key_flaw
from aisquare.models import AccountProvider, ClaudeAccount

if TYPE_CHECKING:
    from aisquare.core.agent_adapters.types import ReleaseStage

KIMI: Final = "kimi"
"""The provider name of a Kimi Code-backed slot (``AccountProvider.name``)."""

MARKER_FIELD: Final = "provider"
"""The marker's field that records a slot's provider; absent on an Anthropic-backed slot."""

KEY_FILE: Final = "kimi-code.key"
"""The slot's key file, beside its marker, mode 0600."""

Region = Literal["global", "china"]

REGIONS: Mapping[str, str] = MappingProxyType(
    {
        "global": "https://api.kimi.ai/coding/",
        "china": "https://api.kimi.com/coding/",
    }
)
"""Kimi Code's Anthropic-compatible base URL by region (``ANTHROPIC_BASE_URL``): kimi.ai's for
the global region, kimi.com's for mainland China. Tried in this order when no region is named."""

REGION_LABELS: Mapping[str, str] = MappingProxyType(
    {"global": "Kimi · global (kimi.ai)", "china": "Kimi · China (kimi.com)"}
)

LABEL: Final = "Claude Code on Kimi"
"""A Kimi-backed slot's kind, wherever a person reads one. Never ``Kimi Code``: that is an agent's
name, with accounts of its own beside these (``core.kimi_accounts``). rlx offers no new one since
0.10.8; those there are run, are picked and are re-keyed as before."""

SERVICE: Final = "Kimi"
"""Whose servers a Kimi-backed slot's requests go to, in a sentence (``account 8 runs on
Kimi``), and what its plan reads while its tier is not known."""

IDENTITY: Final = LABEL
"""What a Kimi slot reads as where an Anthropic slot shows its email (``ClaudeIdentity.email``):
it is signed in by a key, not by a person's login."""

IDENTITY_BEFORE: Final = "Kimi Code key"
"""What it read as up to 0.10.7. Named so, in a role binding or a flag, it is found still
(``services.claude_accounts``)."""

DEFAULT_MODEL: Final = "k3.1-pro"
LONG_CONTEXT_MODEL: Final = "k3.1-pro[1m]"

CONTEXT_WINDOWS: Mapping[str, int] = MappingProxyType(
    {DEFAULT_MODEL: 262_144, LONG_CONTEXT_MODEL: 1_048_576}
)
"""The models a slot may pin, with the context window Kimi documents for each: K3.1 Pro at
256K, or its 1M variant (Pro plans and up)."""

KIMI_MODELS: tuple[str, ...] = tuple(CONTEXT_WINDOWS)

RETIRED_SOURCE: Final = "https://www.kimi.com/code/docs/en/kimi-code/models.html"
"""Kimi's notice of the ids it retired (:data:`RETIRED_MODELS`), read 2026-12-17."""

RETIRED_ON: Final = "2026-12-18"
"""When Kimi retired :data:`RETIRED_MODELS` from the Kimi Code plan (20:00 UTC+8)."""

RETIRED_MODELS: Mapping[str, str] = MappingProxyType(
    {"k3": DEFAULT_MODEL, "k3-256k": DEFAULT_MODEL}
)
"""Kimi Code ids Kimi has retired, each to the id that runs in its place: K3 and K3 256K left
the Kimi Code plan on :data:`RETIRED_ON`, and Kimi's notice (:data:`RETIRED_SOURCE`) says to
move to K3.1 Pro. Never offered (no picker lists them, no refusal names them), and never sent:
a slot, a setting or a launch that still names one runs its replacement, and says so."""

MODEL_VARS: tuple[str, ...] = (
    "ANTHROPIC_MODEL",
    "ANTHROPIC_DEFAULT_FABLE_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "CLAUDE_CODE_SUBAGENT_MODEL",
)
"""Every variable that names a model a Claude Code session asks for: each pinned to the slot's
Kimi model, so no Anthropic id ever reaches Kimi."""

BASE_URL_VAR: Final = "ANTHROPIC_BASE_URL"
EFFORT_VAR: Final = "CLAUDE_CODE_EFFORT_LEVEL"
EFFORT: Final = "high"
WINDOW_VARS: tuple[str, ...] = ("CLAUDE_CODE_AUTO_COMPACT_WINDOW", "CLAUDE_CODE_MAX_CONTEXT_TOKENS")
KEY_HELPER: Final = "apiKeyHelper"
SETTINGS_NAME: Final = "settings.json"
"""A slot's own settings file, in its home (``core.claude_sharing.SETTINGS_FILE``)."""

BOARD_COMMANDS: tuple[str, ...] = (
    "task add",
    "task list",
    "task show",
    "task claim",
    "task next",
    "task review",
    "task done",
    "task block",
    "task release",
    "task reopen",
    "note",
    "board",
    "team show",
    "team status",
    "team log",
    "team verify",
    "team focus",
    "team signals",
)
"""rlx's commands a fleet agent runs to take part in its team: add, claim, show, review and finish a
task, leave a note, read the board and a teammate's update. A provider-backed (Kimi, Ergo) slot's
own ``settings.json`` allows them (:func:`board_rules`), under every name a printed command starts
with: its sessions run in acceptEdits, with no reviewer to approve a command (Claude Code's auto
mode is Anthropic's), so the kickoff's first ``aisquare task claim`` waited for a person, and the
plain claude's rules may allow nothing (the owner's: board #31290). Narrowly these: a test run, a
commit or any other real work is not allowed by rlx (board #31291). Written at the add and a re-key,
and made sure of at every launch onto the slot and at ``accounts settings --sync``, so a slot made
before they were (the owner's slot 8) has them too (board #31421).

Each by its subcommand, never a whole group (:data:`RETIRED_BOARD_COMMANDS`): ``team`` also
holds ``team spawn --bin <program> --exec``, which runs any program, and ``team bind --bin
<program> --arg --dangerously-skip-permissions``, which writes a role's launch into rlx's
config for the owner's next one. Allowed as ``aisquare team:*``, a Kimi agent ran both with no
dialog (the H3 tester's B3, board #31501). ``task drop`` asks too."""

RETIRED_BOARD_COMMANDS: tuple[str, ...] = ("task", "team")
"""The groups rlx allowed whole before :data:`BOARD_COMMANDS` named each subcommand: their
rules (:func:`retired_board_rules`) are taken out of a Kimi slot's allow at its next launch,
at ``accounts settings --sync``, at a re-key and at a merge of the plain claude's
permissions, and are never merged in from the plain claude's (``claude_sharing``)."""

LOGIN_OVERRIDES: tuple[str, ...] = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_CUSTOM_HEADERS",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
)
"""Variables a launching shell may carry that would reach the provider (Kimi, the bridge) in
the slot's stead or beside
its key (a key, a token, a header, a cloud provider): Claude Code sends a shell's
``ANTHROPIC_API_KEY`` as ``x-api-key`` over the key helper's, and a shell's custom headers to
whatever base URL the settings name (measured with 2.1.335 by coder-kimi-fleet, board seq
31220). A launch onto a provider-backed slot drops them (:func:`launch_drops`, applied in
``core.claude_accounts.apply_launch_env``, so every launch path gets it)."""

# --- Amazon Ergo, on Amazon Bedrock through rlx's own bridge ----------------------------------

ERGO: Final = "ergo"
"""The provider name of an Amazon Ergo slot (``AccountProvider.name``)."""

ERGO_LABEL: Final = "Amazon Ergo"

ERGO_IDENTITY: Final = "Amazon Bedrock key"
"""What an Ergo slot reads as where an Anthropic slot shows its email: it is signed in by a
Bedrock API key (long-term, from the Bedrock console), not by a person's login."""

ERGO_KEY_FILE: Final = "ergo-bedrock.key"
"""The slot's Bedrock API key file, beside its marker, mode 0600: read by the bridge alone."""

ERGO_DEFAULT_REGION: Final = "us-west-2"
"""The AWS Region an Ergo slot calls when none is named. A Bedrock API key works only in the
Region it was made in, so the person names theirs."""

ERGO_PROFILES: Mapping[str, str] = MappingProxyType(
    {"global": "global.amazon.ergo-1.0", "us": "us.amazon.ergo-1.0"}
)
"""Ergo's inference profiles by the person's choice: ``global`` (served from any commercial
Region, the cheaper) or ``us`` (kept in US Regions). The bare ``amazon.ergo-1.0`` is refused
by Bedrock, so a slot pins a profile id, which is also the model id every request asks for."""

ERGO_DEFAULT_PROFILE: Final = "global"

ERGO_WINDOW: Final = 1_000_000
"""The context window an Ergo slot tells Claude Code, in tokens: the model card's 1M, as AWS's
own Ergo launcher sets it. Not 1,048,568: Claude Code compacts at the window less its output
reserve, which past 1,000,000 would make a long session's first overflow a refused request
instead of a compaction (the accepted bridge spec, ER2, section 4)."""

ERGO_CONTEXT_WINDOWS: Mapping[str, int] = MappingProxyType(
    dict.fromkeys(ERGO_PROFILES.values(), ERGO_WINDOW)
)

ERGO_EFFORT: Final = "medium"
"""An Ergo slot's default effort: medium, Ergo's own (Bedrock's ``reasoning_config`` default,
and AWS's sample setting). Ergo always reasons (effort none is refused) and takes low, medium,
high, xhigh and max, Claude Code's five one for one, and every level above medium bills more
output tokens at Ergo's output price on every turn. Pinning none is not enough: Claude Code
names an effort on every request (:data:`ALWAYS_EFFORT_VAR`), ``high`` when nothing names one
(measured on 2.1.346, the tester's T1 on #146). So the slot's ``settings.json`` starts at
medium (:attr:`Provider.default_effort`), written only where the file names none. Never the
env's ``CLAUDE_CODE_EFFORT_LEVEL``, which would override ``/effort`` and take the choice from
the person: ``/effort`` and a launch's ``--effort`` still change it."""

EFFORT_SETTING: Final = "effortLevel"
"""The ``settings.json`` key Claude Code reads a session's effort from when neither a launch's
``--effort`` nor :data:`EFFORT_VAR` names one."""

ALWAYS_EFFORT_VAR: Final = "CLAUDE_CODE_ALWAYS_ENABLE_EFFORT"
"""Claude Code sends an effort for a model id it does not know only with this set (its env
vars page): without it an Ergo slot's effort would never reach the bridge."""

ERGO_ENV: Mapping[str, str] = MappingProxyType(
    {
        ALWAYS_EFFORT_VAR: "1",
        # Bedrock holds each request's whole output limit against the per-minute quota, so a
        # fixed one keeps that predictable; Ergo's longest answers seen stay well under it.
        "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "32000",
        # Claude Code's attribution block would otherwise ride in the prompt to another
        # provider (its gateway protocol page).
        "CLAUDE_CODE_ATTRIBUTION_HEADER": "0",
        # Beta request fields Ergo cannot take (context management, strict tools, tool search):
        # without it each new conversation pays a refusal and a retry.
        "CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS": "1",
    }
)
"""What else an Ergo slot's settings ``env`` carries (the accepted bridge spec, ER2, section 4)."""

BRIDGE_TTL_VAR: Final = "CLAUDE_CODE_API_KEY_HELPER_TTL_MS"
"""How often Claude Code runs a slot's key helper again: a bridged slot's settings set it (the
bridge's token helper also wakes a bridge that exited), so a session's children carry it."""

BRIDGE_TTL_MS: Final = 60_000
"""A bridged slot's :data:`BRIDGE_TTL_VAR`, in ms: the bridge's own ``HELPER_TTL_MS``. A bridge
that exited comes back within a minute, not at Claude Code's default of five. Set here, not by
the bridge: only this package spells a Claude Code variable."""

ERGO_DENIED: tuple[str, ...] = (
    "WebSearch",
    "Read({key})",
    "Edit({key})",
    "Read({slot}/bedrock-bridge/**)",
)
"""What an Ergo slot's settings deny (:func:`denied_rules` fills in ``{key}`` and ``{slot}``):
Claude Code's web search, a server tool Anthropic's API runs, which no other provider serves;
and Claude Code's file tools on the slot's Bedrock key file and on its bridge's folder
(``services.bedrock_bridge.slot_files.FOLDER``: its token, config and log). The key is long-term
and the bridge alone reads it: no agent's tool has a reason to. A ``Read`` rule also keeps the
Edit and Write tools off a path, and is the kind Claude Code applies to Grep and Glob, and to
commands in its sandbox (a path rule of Grep's own does nothing); ``Edit`` keeps NotebookEdit
off the key too. Every other Claude Code account denies those that name a file as well
(:func:`file_rules`)."""

_REGION = re.compile(r"[a-z]{2}(?:-gov)?-[a-z]+-\d{1,2}")
"""An AWS Region's spelling (``us-west-2``, ``eu-central-1``, ``ap-southeast-2``), matched
whole (``fullmatch``: a ``$`` would let ``us-east-1`` plus a newline through)."""
_SUFFIX = re.compile(r"\[[^\]]*\]$")
"""A context-window suffix Claude Code puts on a model id (``[1m]``)."""


def bedrock_url(region: str) -> str | None:
    """``https://bedrock-runtime.<region>.amazonaws.com``: Bedrock's runtime in ``region``, where
    the bridge sends an Ergo slot's requests; ``None`` for a spelling no AWS Region has."""
    if not _REGION.fullmatch(region):
        return None
    return f"https://bedrock-runtime.{region}.amazonaws.com"


def ergo_profile(model: str) -> str | None:
    """``global`` or ``us``: the profile choice ``model`` (a profile id) is, else ``None``."""
    return next((name for name, pinned in ERGO_PROFILES.items() if pinned == model), None)


def ergo_misfit(region: str, profile: str) -> str | None:
    """Why ``region`` cannot serve ``profile`` (:data:`ERGO_PROFILES`'s keys), else ``None``:
    a Region no AWS Region is spelled as, a profile Ergo has none of, or the US-only profile
    called from a Region outside the US (Bedrock serves it from US commercial Regions)."""
    if bedrock_url(region) is None:
        return f"{region!r} is not an AWS Region (e.g. {ERGO_DEFAULT_REGION})"
    if profile not in ERGO_PROFILES:
        return f"no Ergo profile {profile!r} — {' or '.join(ERGO_PROFILES)}"
    if profile == "us" and (not region.startswith("us-") or "-gov-" in region):
        return f"the US-only profile is served from US Regions, not {region}: pick a us- Region"
    return None


def is_ergo_model(model: str | None) -> bool:
    """Whether ``model`` is one of Ergo's ids (an inference profile's, any context suffix
    dropped), as a transcript, a launch or a pane's environment spells it."""
    if not model or not model.strip():
        return False
    lowered = _SUFFIX.sub("", model.strip().lower())
    return lowered in ERGO_CONTEXT_WINDOWS or lowered == "amazon.ergo-1.0"


# --- the provider table -----------------------------------------------------------------------


@dataclass(frozen=True)
class Provider:
    """One row of :data:`PROVIDERS`: what rlx knows of one model provider a Claude Code slot
    can run on, beside Anthropic."""

    name: str
    """``kimi``, ``ergo``: the marker's ``provider.name``."""
    label: str
    """``Kimi Code``, ``Amazon Ergo``: the provider as a person reads it."""
    identity: str
    """What a slot of it reads as where an email would be (``ClaudeIdentity.email``)."""
    key_file: str
    """The slot's key file's name."""
    models: Mapping[str, int]
    """The models a slot may pin, with the context window of each."""
    default_model: str
    effort: str | None
    """The effort a slot's settings pin Claude Code at (``CLAUDE_CODE_EFFORT_LEVEL``, which
    ``/effort`` cannot change); ``None`` pins none (Ergo's: its slot starts at
    :attr:`default_effort`)."""
    extra_env: Mapping[str, str]
    """What else the slot's settings ``env`` carries for this provider."""
    denied: tuple[str, ...]
    """What the slot's settings deny (``permissions.deny``): tools only Anthropic serves, and
    file-tool rules on the slot's own files, ``{key}`` and ``{slot}`` in them filled in with
    absolute paths (:func:`denied_rules`)."""
    bridged: bool
    """Whether rlx's own local bridge stands between Claude Code and the provider (Ergo on
    Bedrock): the slot's base URL is then the bridge's, and its key helper the bridge's."""
    priced: bool
    """Whether its tokens are paid for one by one (Ergo on Bedrock), shown in dollars, rather
    than included in a plan with windows of its own (Kimi Code's membership)."""
    key_source: str
    """Where a person makes the key, for the add's words."""
    short: str
    """``Kimi``, ``Ergo``: the provider in a short phrase (``Kimi slot 8``)."""
    key_noun: str
    """``Kimi key``, ``Bedrock key``: the slot's key as a short line names it."""
    service: str
    """``Kimi``, ``Amazon Ergo``: what a slot of it runs on, in a sentence (``account 8 runs on
    Kimi``), where :attr:`label` is the kind of account it is."""
    records_place: bool = False
    """Whether a launch's spec records the slot's route with the name (``ergo@us-west-2/global``,
    ``LaunchSpec.provider``), so a session written on one Region or profile stays that route's
    after a re-key moves its slot. Kimi's records its bare name, as every Kimi spec on disk
    says it; its sessions are read at their slot's place while the slot is Kimi's."""
    default_effort: str | None = None
    """The effort a slot's ``settings.json`` starts at (:data:`EFFORT_SETTING`), written only
    where the file names none, so one a person set there holds through every later launch and
    re-key; ``None`` writes none (Kimi's, whose effort is pinned). It pins nothing: ``/effort``
    and a launch's ``--effort`` still change it (Ergo's: :data:`ERGO_EFFORT`)."""
    retired: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    """Ids the provider has retired, each to the one that runs in its place (Kimi's
    :data:`RETIRED_MODELS`): a marker naming one reads as its replacement (:func:`provider_of`),
    and the marker's next write records the replacement (:func:`update_marker`)."""
    release_stage: ReleaseStage = "stable"
    """How far rlx's support for this kind of account has come, as an agent's
    (``types.ReleaseStage``): ``beta`` while it works, is new, and may change. A label only:
    a beta kind is added, picked and run as a stable one is. Where a person chooses or sees
    the kind, its name carries :attr:`stage_mark` (the owner, 2026-12-15: Kimi Code and Amazon
    Ergo ship as beta in 0.10.5)."""
    offered: bool = True
    """Whether rlx adds a new account of this kind. ``False`` for Claude Code on a Kimi key since
    0.10.8, whose place Kimi Code takes: one there is stays as it is, its key replaced in place."""

    @property
    def stage_mark(self) -> str:
        """``" (beta)"`` after a beta kind's name, ``""`` after a stable one's: the agents' own
        mark (``types.stage_mark``)."""
        from aisquare.core.agent_adapters.types import stage_mark

        return stage_mark(self)

    @property
    def shown(self) -> str:
        """``Amazon Ergo (beta)``, ``Claude Code on Kimi (beta)``: the kind with its mark; how a
        picker names a slot of it (Spawn's account list and default, the target picker,
        App settings' preset account), where an email would be."""
        return self.label + self.stage_mark

    def base_url(self, region: str) -> str | None:
        """Where this provider's requests for ``region`` go (Kimi: the region's own base URL;
        Ergo: Bedrock's runtime in that AWS Region), else ``None``: no host of this
        provider's."""
        if self.name == KIMI:
            return REGIONS.get(region)
        return bedrock_url(region)

    def place_label(self, region: str, model: str) -> str:
        """``Kimi · global (kimi.ai)``, ``Amazon Ergo · us-west-2 · global profile
        (Bedrock)``: where a slot of it runs, as a person reads it."""
        if self.name == KIMI:
            return region_label(region)
        profile = ergo_profile(model) or model
        return f"{self.label} · {region} · {profile} profile (Bedrock)"

    def place(self, region: str, model: str) -> str:
        """What two slots of this provider must share for a session to move between them
        (:func:`provider_key`): Kimi's region (kimi.ai's and kimi.com's are two
        deployments), Ergo's Region and profile (each its own Bedrock route)."""
        if self.name == KIMI:
            return region
        return f"{region}/{ergo_profile(model) or model}"


KIMI_ROW: Final = Provider(
    name=KIMI,
    label=LABEL,
    identity=IDENTITY,
    key_file=KEY_FILE,
    models=CONTEXT_WINDOWS,
    default_model=DEFAULT_MODEL,
    effort=EFFORT,
    extra_env=MappingProxyType({}),
    denied=(),
    bridged=False,
    priced=False,
    key_source="the Kimi Code Console",
    short="Kimi",
    key_noun="Kimi key",
    service=SERVICE,
    retired=RETIRED_MODELS,
    release_stage="beta",
    offered=False,
)

ERGO_ROW: Final = Provider(
    name=ERGO,
    label=ERGO_LABEL,
    identity=ERGO_IDENTITY,
    key_file=ERGO_KEY_FILE,
    models=ERGO_CONTEXT_WINDOWS,
    default_model=ERGO_PROFILES[ERGO_DEFAULT_PROFILE],
    effort=None,
    extra_env=ERGO_ENV,
    denied=ERGO_DENIED,
    bridged=True,
    priced=True,
    key_source="the Amazon Bedrock console (API keys, long-term)",
    short="Ergo",
    key_noun="Bedrock key",
    service=ERGO_LABEL,
    records_place=True,
    default_effort=ERGO_EFFORT,
    release_stage="beta",
)

PROVIDERS: Mapping[str, Provider] = MappingProxyType({KIMI: KIMI_ROW, ERGO: ERGO_ROW})
"""Every provider a Claude Code slot can run on beside Anthropic, by name: Kimi first."""


def provider_row(name: str) -> Provider | None:
    """The table's row for provider ``name``, else ``None``."""
    return PROVIDERS.get(name)


def provider_stage_mark(name: str | None) -> str:
    """The :attr:`Provider.stage_mark` of provider ``name`` (``" (beta)"``), ``""`` for no
    provider (an Anthropic-backed slot) and for a name the table has no row for."""
    row = PROVIDERS.get(name) if name is not None else None
    return row.stage_mark if row is not None else ""


def provider_named(recorded: str | None) -> str | None:
    """The provider's name in what a launch spec recorded (``LaunchSpec.provider``:
    ``ergo@us-west-2/global`` → ``ergo``, ``kimi`` → ``kimi``), ``None`` for none."""
    return recorded.partition("@")[0] if recorded is not None else None


def provider_key(name: str, place: str | None) -> str:
    """``kimi@global``, ``ergo@us-west-2/global``: a provider and its place, as THE crossing
    rule compares two slots (``services.account_provider``). A recorded name with no place
    (a session spawned before places were compared) is its name alone."""
    return name if place is None else f"{name}@{place}"


@dataclass(frozen=True)
class SlotProvider:
    """What a provider-backed slot's marker records, with its key file made absolute."""

    name: str
    region: str
    base_url: str
    model: str
    key_path: Path

    @property
    def spec(self) -> Provider:
        """Its row of :data:`PROVIDERS`."""
        return PROVIDERS[self.name]

    @property
    def api_base(self) -> str:
        """The region's OpenAI-style base (``…/coding/v1``): ``/models``, ``/usages``."""
        return api_base(self.base_url)

    @property
    def context_window(self) -> int:
        models = self.spec.models
        return models.get(self.model, models[self.spec.default_model])

    @property
    def label(self) -> str:
        """``Kimi Code``, ``Amazon Ergo``: the provider as a person reads it."""
        return self.spec.label

    @property
    def host(self) -> str:
        """``api.kimi.ai``, ``bedrock-runtime.us-west-2.amazonaws.com``: where its requests
        go, for a dim line."""
        return host(self.base_url)

    @property
    def place_label(self) -> str:
        """Where it runs, as a person reads it (:meth:`Provider.place_label`)."""
        return self.spec.place_label(self.region, self.model)

    @property
    def key(self) -> str:
        """THE crossing key of a session on it (:func:`provider_key`)."""
        return provider_key(self.name, self.spec.place(self.region, self.model))

    @property
    def profile(self) -> str | None:
        """An Ergo slot's profile choice (``global``, ``us``); ``None`` for any other."""
        return ergo_profile(self.model) if self.name == ERGO else None

    def public(self) -> AccountProvider:
        """What a listing shows (``ClaudeAccountStatus.provider``): never the key's path."""
        return AccountProvider(
            name=self.name, region=self.region, base_url=self.base_url, model=self.model
        )


def api_base(base_url: str) -> str:
    """A region's OpenAI-style base under its Claude-style ``base_url`` (``…/coding`` →
    ``…/coding/v1``): where ``/models`` and ``/usages`` are, for a slot and for a key no slot
    holds yet alike (``services.kimi_slots.check_key``)."""
    return base_url.rstrip("/") + "/v1"


def host(base_url: str) -> str:
    """``api.kimi.ai``: the host of ``base_url``, the one way a request's place is said."""
    return base_url.split("//", 1)[-1].split("/", 1)[0]


def _marker(account: ClaudeAccount) -> Path:
    """Where rlx keeps its word on ``account``: in the slot it made; for an agent's plain home,
    which is the person's own (``~/.kimi-code``), in rlx's (``PLAIN_MARKER``, where an earlier
    release asks only whether it is there). Claude Code's plain home has none of either."""
    from aisquare.core import claude_accounts as core  # it imports the adapters

    if account.managed or core.kind(account.agent).legacy_slots:
        return account.config_dir / core.MARKER
    return core.accounts_root(account.agent) / core.PLAIN_MARKER


@dataclass(frozen=True)
class _Kept:
    signature: parsed_files.Signature
    record: dict[str, Any] | None
    checked: int
    """When the marker last had :attr:`signature`, on ``parsed_files``' clock."""


_RECORDS: dict[str, _Kept] = {}
"""Each marker's ``provider`` record as last read, by the marker's path, under the stat
signature of the bytes it came from (``core.parsed_files.signature``: modification and
status-change times, size, inode); read again only when the marker changed. Kept only once
the marker has settled (``parsed_files.settled``: written :data:`parsed_files.RACY_NS` or more
before it was read, and unchanged while read), the rule the parse cache keeps: a write within
the filesystem's timestamp granularity at the same size is no change a stat can see, so a
fresh marker is read at every call (the A1 tester's note on #742, board #31249).

Its own, never ``core.parsed_files``' LRU, which every overview fills with the slots'
``.claude.json`` parses: a marker kept there doubled each Anthropic slot's share of it (the A1
tester's blocker on #742). Bounded by the slots there are, as it is keyed by their paths."""
_RECORDS_LOCK = threading.Lock()

NOT_KIMI_FRESH_NS: Final = 1_000_000_000
"""How long a settled marker's "no provider" answer is handed out without a stat: one second.
Asked by every account question (an identity, a sign-in, a token, a launch's drops), one
overview of Anthropic slots stat'ed each marker five times over (R1: 43 marker stats per
overview, choose, usage and launch before Kimi, 206 after); now once a second. Only that
answer: an existing slot is never made Kimi in place (``services.kimi_slots`` adds a new
slot, and refreshes only a Kimi one, then forgets what was kept of it), and a Kimi answer,
whose key and model a re-key changes, is checked at every call."""


_NOT_KIMI_THIS_LAUNCH: ContextVar[set[str] | None] = ContextVar(
    "_NOT_KIMI_THIS_LAUNCH", default=None
)
"""The markers read as "not Kimi" within the one launch :func:`one_answer_each` scopes, by
path; ``None`` outside one."""


@contextmanager
def one_answer_each() -> Iterator[None]:
    """One "not Kimi" answer a marker for what runs within: an ``rlx launch``
    (``account_provider.one_answer_each``). A fresh marker's answer is never kept
    (:data:`_RECORDS`'s racy guard), so on a slot made in the last two seconds each of a
    launch's 160-odd asks read its marker again (R2 S2: 376 marker stats against 50). Within
    the scope it is read once. It keeps only that answer, the one a slot is never changed out
    of in place but at its making (``services.kimi_slots`` writes a Kimi slot's marker through
    :func:`update_marker`, which forgets it here too). A Kimi answer, whose key and model a
    re-key changes, is checked at every ask, and outside a scope every rule is as it was."""
    token = _NOT_KIMI_THIS_LAUNCH.set(set())
    try:
        yield
    finally:
        _NOT_KIMI_THIS_LAUNCH.reset(token)


def _recorded(marker: Path) -> dict[str, Any] | None:
    """The marker's ``provider`` object, or ``None`` (no marker, no field, not JSON)."""
    key = str(marker)
    answered = _NOT_KIMI_THIS_LAUNCH.get()
    if answered is not None and key in answered:
        return None
    now = parsed_files.now_ns()
    with _RECORDS_LOCK:
        kept = _RECORDS.get(key)
    if kept is not None and kept.record is None and 0 <= now - kept.checked < NOT_KIMI_FRESH_NS:
        return None
    if kept is not None:  # a stat to compare with; with nothing kept, the read's own (R2 S2)
        try:
            current = parsed_files.signature(marker)
        except OSError:
            forget(marker)
            return None
        if kept.signature == current:
            with _RECORDS_LOCK:
                _RECORDS[key] = _Kept(current, kept.record, now)
            return kept.record
    try:
        read, body = parsed_files.read_signed(marker)
        found: Any = json.loads(body.decode("utf-8"))
        after = parsed_files.signature(marker)
    except (OSError, ValueError):
        forget(marker)
        return None
    field = found.get(MARKER_FIELD) if isinstance(found, dict) else None
    record = field if isinstance(field, dict) else None
    if record is None and answered is not None:
        answered.add(key)
    with _RECORDS_LOCK:
        if parsed_files.settled(read, after, now):
            _RECORDS[key] = _Kept(read, record, now)
        else:
            _RECORDS.pop(key, None)  # written while read, or too fresh: read at the next call
    return record


def forget(marker: Path) -> None:
    """Drop what is kept of ``marker``: its writer in this process, after writing it."""
    answered = _NOT_KIMI_THIS_LAUNCH.get()
    if answered is not None:
        answered.discard(str(marker))
    with _RECORDS_LOCK:
        _RECORDS.pop(str(marker), None)


def provider_of(account: ClaudeAccount) -> SlotProvider | None:
    """The provider a managed Claude Code slot's marker records; ``None`` for an
    Anthropic-backed slot (no ``provider`` field), the plain slot, another agent's slot, or a
    marker that cannot be read. Read again only when the marker's stat changes
    (:data:`_RECORDS`). The one answer to "is this slot another provider's" (the R1 fold):
    a stand-in that is no managed account (no ``managed``) is no slot of one."""
    if not getattr(account, "managed", False) or not _claude_code(account.agent):
        return None
    recorded = _recorded(_marker(account))
    name = recorded.get("name") if recorded is not None else None
    spec = provider_row(name) if isinstance(name, str) else None
    if recorded is None or spec is None:
        return None
    region = recorded.get("region")
    model = current_model(spec, recorded.get("model"))
    key_file = recorded.get("key_file") or spec.key_file
    base_url = spec.base_url(region) if isinstance(region, str) else None
    if not isinstance(region, str) or base_url is None:
        return None
    if not isinstance(model, str) or model not in spec.models:
        return None
    if spec.name == ERGO and ergo_misfit(region, ergo_profile(model) or "") is not None:
        return None
    if not isinstance(key_file, str):
        return None
    return SlotProvider(
        name=spec.name,
        region=region,
        # The region's own URL, whatever else the marker says: the key goes to its provider
        # alone (Kimi's region; for Ergo, Bedrock in the slot's Region, through the bridge).
        base_url=base_url,
        model=model,
        key_path=account.config_dir / Path(key_file).name,
    )


def current_model(spec: Provider, model: object) -> object:
    """``model`` as a slot of ``spec``'s records it, with an id the provider retired read as the
    one that runs in its place (:attr:`Provider.retired`), a context suffix kept (``k3[1m]``
    is ``k3.1-pro[1m]``); anything else as it is."""
    if not isinstance(model, str):
        return model
    base, bracket, size = model.strip().lower().partition("[")
    found = spec.retired.get(base)
    return model if found is None else found + bracket + size


def retired_pin(account: ClaudeAccount) -> str | None:
    """The retired id ``account``'s marker still records as its model (one of its provider's
    :attr:`Provider.retired`), which it runs as the replacement until the marker's next write;
    ``None`` for any other marker, or a slot that is no provider's."""
    if not getattr(account, "managed", False) or not _claude_code(account.agent):
        return None
    recorded = _recorded(_marker(account))
    name = recorded.get("name") if recorded is not None else None
    spec = provider_row(name) if isinstance(name, str) else None
    model = recorded.get("model") if recorded is not None else None
    if spec is None or not isinstance(model, str) or current_model(spec, model) == model:
        return None
    return model.strip()


def retired_pins(settings: Mapping[str, Any], provider: SlotProvider) -> dict[str, str]:
    """The model variables (:data:`MODEL_VARS`) a slot's parsed ``settings.json`` sets in its
    ``env`` to an id ``provider``'s retired, each with the id that runs in its place
    (:func:`current_model`): what a launch writes there (``services.account_provider``), so a
    subagent or a tier the session asks for runs it too. ``{}`` for none."""
    env = settings.get("env")
    if not isinstance(env, Mapping):
        return {}
    found: dict[str, str] = {}
    for name in MODEL_VARS:
        value = env.get(name)
        current = current_model(provider.spec, value)
        if isinstance(value, str) and isinstance(current, str) and current != value:
            found[name] = current
    return found


@dataclass(frozen=True)
class RetiredSettings:
    """What a slot's ``settings.json`` still names that its provider retired
    (:func:`retired_settings`)."""

    path: Path
    """The slot's own ``settings.json``."""
    linked: Path | None
    """Where it points when it is a link: a file that is not the slot's to write, so rlx says
    where it is and leaves it (``core.claude_sharing``'s rule); ``None`` for a file of its
    own."""
    pins: Mapping[str, str]
    """Each model variable naming a retired id (:func:`retired_pins`), with its replacement."""
    named: tuple[str, ...]
    """The retired ids those variables name, each once, as written."""

    @property
    def held_in(self) -> Path:
        """The file that holds them: the link's target, else the slot's own."""
        return self.path if self.linked is None else self.linked


def retired_settings(account: ClaudeAccount, provider: SlotProvider) -> RetiredSettings | None:
    """The model variables ``account``'s ``settings.json`` sets to an id ``provider``'s retired
    (:func:`retired_pins`), read through a link as Claude Code reads it, and whether it is one
    (what a launch rewrites, and what it and the Doctor name until then); ``None`` when it
    names none, is missing, or does not read as a JSON object."""
    path = account.config_dir / SETTINGS_NAME
    settings = parsed_files.parsed_or(path, parsed_files.json_object, None)
    pins = retired_pins(settings, provider) if settings is not None else {}
    if settings is None or not pins:
        return None
    env = settings["env"]
    named = tuple(dict.fromkeys(str(env[name]).strip() for name in pins))
    linked = Path(os.path.realpath(path)) if path.is_symlink() else None
    return RetiredSettings(path, linked, MappingProxyType(pins), named)


def _record_current(data: dict[str, Any]) -> None:
    """A marker's ``data`` with its provider record's model current (:func:`current_model`), in
    place: what every marker write records."""
    record = data.get(MARKER_FIELD)
    name = record.get("name") if isinstance(record, dict) else None
    spec = provider_row(name) if isinstance(name, str) else None
    if isinstance(record, dict) and spec is not None and "model" in record:
        record["model"] = current_model(spec, record["model"])


def kimi_region(url: str) -> str | None:
    """The Kimi Code region (:data:`REGIONS`) whose host ``url`` names, else ``None``: THE way a
    Kimi URL is recognised in a URL someone or something else wrote (an environment's
    ``ANTHROPIC_BASE_URL``, a settings file's), so the host is read as a URL's host is,
    lowercased and without its port, and any path is the region's. :func:`host` says where a
    request of ours goes; this matches one."""
    found = urlparse(url).hostname
    if not found:
        return None
    return next((name for name, base in REGIONS.items() if urlparse(base).hostname == found), None)


def region_label(region: str) -> str:
    """``Kimi · global (kimi.ai)``: the region as a person reads it."""
    return REGION_LABELS.get(region, f"{SERVICE} · {region}")


def names_kimi(name: str | None) -> bool:
    """Whether a provider's name (``AccountProvider.name``, a usage row's key) is Kimi's,
    :data:`KIMI`: asked here, since Kimi Code the agent goes by the same word, so a shared
    module's comparison with it would read as one with an agent's id."""
    return name == KIMI


def is_kimi(account: ClaudeAccount) -> bool:
    """Whether ``account`` is a Kimi Code-backed Claude Code slot: for what is Kimi's alone
    (its plan tier, its ``/usages``, its model ids). "Another provider's" is
    :func:`is_provided`."""
    found = provider_of(account)
    return found is not None and found.name == KIMI


def is_ergo(account: ClaudeAccount) -> bool:
    """Whether ``account`` is an Amazon Ergo slot (Bedrock, through rlx's bridge)."""
    found = provider_of(account)
    return found is not None and found.name == ERGO


def is_provided(account: ClaudeAccount) -> bool:
    """Whether ``account`` is a Claude Code slot whose model provider is not Anthropic (any
    row of :data:`PROVIDERS`): the refusals, the launch's drops, the key in place of a login,
    the opt-in to automatic selection all go by this."""
    return provider_of(account) is not None


def _claude_code(agent: str) -> bool:
    from aisquare.core.claude_accounts import AGENT

    return agent == AGENT


def hosts(agent: str) -> bool:
    """Whether a slot of ``agent`` can be provider-backed: Claude Code's alone."""
    return _claude_code(agent)


def host_agent() -> str:
    """The agent whose slots a provider backs (``accounts add --kimi`` makes one of its)."""
    from aisquare.core.claude_accounts import AGENT

    return AGENT


KEY_FLAW_WORDS: Final[dict[KeyFlaw, str]] = {
    "missing": "is missing or cannot be read",
    "empty": "is empty",
    "split": "is not one key: it has spaces, line breaks or control characters inside",
    "not_ascii": "is not a whole key: it has a character no key has",
}
"""How a key file with each flaw is said, after its name (never with any of its bytes)."""


def _key_text(provider: SlotProvider) -> str | None:
    try:
        return provider.key_path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None


def key_file_flaw(provider: SlotProvider) -> KeyFlaw | None:
    """Why the slot's key file holds no key :func:`read_key` would return, else ``None``. Says
    which flaw, never the key: for the doctor's row and the usage read's reason."""
    key = _key_text(provider)
    return "missing" if key is None else key_flaw(key)


def read_key(provider: SlotProvider) -> str | None:
    """The slot's key (a Kimi Code key, a Bedrock API key), stripped; ``None`` when its file is
    missing or holds no one key (:func:`key_flaw`: empty, or a hand-edited file with a line
    break inside), which is then never sent. The one reader of the key: what it returns is
    sent to the provider (an Ergo slot's by the bridge alone) and never printed, logged or
    stored."""
    key = _key_text(provider)
    return key if key is not None and key_flaw(key) is None else None


def marker_record(region: str, model: str, *, provider: str = KIMI) -> dict[str, str]:
    """The marker's ``provider`` object for a new slot of ``provider`` (Kimi's unless named):
    ``KeyError`` for a region no host of its answers to."""
    spec = PROVIDERS[provider]
    base_url = spec.base_url(region)
    if base_url is None:
        raise KeyError(region)
    return {
        "name": spec.name,
        "region": region,
        "base_url": base_url,
        "model": model,
        "key_file": spec.key_file,
    }


def key_helper(key_path: Path) -> str:
    """The ``apiKeyHelper`` command that prints the slot's key: ``cat '<file>'``. Claude Code
    runs it in a shell (Git Bash on Windows), so the path is POSIX-spelled and quoted."""
    return f"cat {shlex.quote(key_path.as_posix())}"


def stale_key_helper(helper: object, key_path: Path) -> str | None:
    """The ``apiKeyHelper`` a slot whose key file is ``key_path`` should hold in place of
    ``helper`` (what its settings.json holds), or ``None`` when ``helper`` is right:
    :func:`key_helper` of the file as spelled now, or as it really is (links resolved).

    The helper is an absolute path, written at the add and at a re-key only: a home moved or
    copied since left it naming the old place, a file gone (Claude Code then had no key) or the
    copy's (K1R of #824, MINOR 8). What it should hold is the file as it really is, never
    through a link that may go (the legacy ``~/.aisquare`` the home move leaves for one
    release), and so the same whatever spelling of the home a launch had."""
    real = Path(os.path.realpath(key_path))
    if helper in (key_helper(key_path), key_helper(real)):
        return None
    return key_helper(real)


def settings_env(model: str, base_url: str, *, provider: str = KIMI) -> dict[str, str]:
    """The ``env`` block of a provider-backed slot's ``settings.json`` (Kimi's unless named):
    the provider's Claude Code configuration. ``base_url`` is where Claude Code sends its
    requests: Kimi's region's, or the bridge's loopback URL for a bridged provider (Ergo)."""
    spec = PROVIDERS[provider]
    window = str(spec.models[model])
    env = {BASE_URL_VAR: base_url}
    env.update(dict.fromkeys(MODEL_VARS, model))
    if spec.effort is not None:
        env[EFFORT_VAR] = spec.effort
    env.update(dict.fromkeys(WINDOW_VARS, window))
    env.update(spec.extra_env)
    return env


def board_rules() -> list[str]:
    """``Bash(aisquare task claim:*)`` and the like: :data:`BOARD_COMMANDS` as Claude Code
    permission rules, for each word a printed command starts with (``core.program.PRINTED``)."""
    return _rules(BOARD_COMMANDS)


def retired_board_rules() -> list[str]:
    """``Bash(aisquare team:*)`` and the like: :data:`RETIRED_BOARD_COMMANDS`' rules, which no
    provider-backed slot keeps."""
    return _rules(RETIRED_BOARD_COMMANDS)


def _rules(commands: Sequence[str]) -> list[str]:
    from aisquare.core import program

    return [f"Bash({word} {command}:*)" for word in program.PRINTED for command in commands]


def board_commands_said(commands: Sequence[str] = BOARD_COMMANDS) -> str:
    """``commands`` as a person reads them, a group's subcommands together: ``task
    add/list/…, note, board, team show/…``."""
    groups: dict[str, list[str]] = {}
    for command in commands:
        group, _, sub = command.partition(" ")
        groups.setdefault(group, [])
        if sub:
            groups[group].append(sub)
    return ", ".join(
        f"{group} {'/'.join(subs)}" if subs else group for group, subs in groups.items()
    )


def apply_settings(
    settings: Mapping[str, Any],
    provider: SlotProvider,
    *,
    bridge: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """``settings`` (a slot's parsed ``settings.json``) with the provider's keys set over it:
    the key helper and :func:`settings_env`, rlx's board commands added to its own
    ``permissions.allow`` (:func:`board_rules`) where it lacks them, and the provider's starting
    effort where it names none (:attr:`Provider.default_effort`); everything else (rlx's hooks
    among it, its other rules, an effort a person set) kept. A ``permissions`` or ``allow``
    that is not what Claude Code reads is left as it is.

    A bridged provider's (Ergo's) base URL and key helper are the bridge's: ``bridge`` is what
    the running bridge says the slot's settings hold (``services.bedrock_bridge.settings_for``:
    ``apiKeyHelper``, and an ``env`` with its loopback ``ANTHROPIC_BASE_URL``), merged over
    the provider's own env and :data:`BRIDGE_TTL_VAR`. ``ValueError`` for a bridged provider
    given none: its settings
    never name the provider's own host, where Claude Code cannot talk."""
    merged = dict(settings)
    env = merged.get("env")
    spec = provider.spec
    if spec.bridged:
        bridge_env = bridge.get("env") if bridge is not None else None
        helper = bridge.get(KEY_HELPER) if bridge is not None else None
        if not isinstance(bridge_env, Mapping) or not isinstance(helper, str):
            raise ValueError(f"{spec.label}'s settings need its bridge's (none given)")
        base_url = str(bridge_env.get(BASE_URL_VAR, ""))
        if not base_url:
            raise ValueError(f"{spec.label}'s bridge gave no {BASE_URL_VAR}")
        merged["env"] = {
            **(env if isinstance(env, dict) else {}),
            **settings_env(provider.model, base_url, provider=spec.name),
            BRIDGE_TTL_VAR: str(BRIDGE_TTL_MS),
            **{str(name): str(value) for name, value in bridge_env.items()},
        }
        merged[KEY_HELPER] = helper
    else:
        merged["env"] = {
            **(env if isinstance(env, dict) else {}),
            **settings_env(provider.model, provider.base_url, provider=spec.name),
        }
        merged[KEY_HELPER] = key_helper(provider.key_path)
    if spec.default_effort is not None and EFFORT_SETTING not in merged:
        merged[EFFORT_SETTING] = spec.default_effort
    from aisquare.core.claude_sharing import with_allowed

    allowed = with_allowed(merged, board_rules(), retired=retired_board_rules())
    return with_denied(allowed, denied_rules(provider))


def denied_rules(provider: SlotProvider) -> list[str]:
    """The rules a slot of ``provider`` denies (:attr:`Provider.denied`), with ``{key}`` its key
    file and ``{slot}`` its directory as absolute paths (:func:`rule_path`): each spelled as
    the slot's directory is, and again as it really is (links resolved) where the two differ.
    Written at the add, at a re-key and at every launch, so a home moved since has them for
    its new place."""
    return _rules_filled(provider, provider.spec.denied)


def file_rules(provider: SlotProvider) -> list[str]:
    """Those of :func:`denied_rules` that name the slot's own files (its key, its bridge's
    folder), and no tool it has none of: the ones every other Claude Code account here denies
    too (``services.key_denies``)."""
    return _rules_filled(provider, [each for each in provider.spec.denied if "{" in each])


def _rules_filled(provider: SlotProvider, templates: Sequence[str]) -> list[str]:
    if not templates:
        return []
    key = provider.key_path.absolute()
    places = [(key, key.parent)]
    real = (Path(os.path.realpath(key)), Path(os.path.realpath(key.parent)))
    if real not in places:
        places.append(real)
    rules: list[str] = []
    for template in templates:
        for file, slot in places:
            rule = template.format(key=rule_path(file), slot=rule_path(slot))
            if rule not in rules:
                rules.append(rule)
    return rules


_RULE_GLOB = re.compile(r"([\\*?\[])")
"""What a permission rule's gitignore-style path reads as a pattern: escaped in a path rlx
names, so a home with ``[`` or ``*`` in it is matched as it is spelled."""


def rule_path(path: PurePath) -> str:
    """Absolute ``path`` as a Claude Code permission rule spells an absolute path: ``//`` then
    its POSIX form (a single ``/`` would anchor at the settings file's folder), a Windows
    drive as Claude Code normalizes it (``C:\\Users\\a`` is ``//c/Users/a``)."""
    posix = path.as_posix()
    if isinstance(path, PureWindowsPath) and path.drive.endswith(":"):
        posix = "/" + path.drive[:-1].lower() + posix[len(path.drive) :]
    return "/" + _RULE_GLOB.sub(r"\\\1", posix)


def with_denied(settings: dict[str, Any], rules: Sequence[str]) -> dict[str, Any]:
    """``settings`` with ``rules`` in its ``permissions.deny`` where it lacks them, its other
    rules kept, one naming a place the slot had before (a home moved) among them: a deny is
    never dropped, and the old home stays a link to the new for a release. A ``permissions``
    or ``deny`` Claude Code would not read is left as it is."""
    if not rules:
        return settings
    permissions = settings.get("permissions", {})
    if not isinstance(permissions, dict):
        return settings
    deny = permissions.get("deny", [])
    if not isinstance(deny, list):
        return settings
    missing = [rule for rule in rules if rule not in deny]
    if not missing:
        return settings
    return {**settings, "permissions": {**permissions, "deny": [*deny, *missing]}}


def launch_drops(account: ClaudeAccount) -> tuple[str, ...]:
    """The launching shell's variables a session on ``account`` must not inherit: for a slot
    of another provider (Kimi's, Ergo's), every login Claude Code would prefer to its key
    helper (:data:`LOGIN_OVERRIDES`)."""
    return LOGIN_OVERRIDES if is_provided(account) else ()


def write_key(path: Path, key: str) -> None:
    """Write ``key`` to ``path``, owner-only (0600; an owner-only DACL on Windows) from before
    the key is in it, replacing one there in one step (``core.atomic``). ``OSError`` when the
    file is not owner-only after all: a key is never left readable by others."""
    if not atomic.write_replacing(path, key + "\n", keep_mode=False, owner_only=True):
        path.unlink(missing_ok=True)
        raise OSError(f"{path} could not be made readable by its owner alone")
    if os.name != "nt":
        os.chmod(path, 0o600)


def forget_key(account: ClaudeAccount) -> bool:
    """Delete a provider-backed slot's key file: before its slot is retired (``accounts
    remove`` keeps the directory beside itself, and the key must not stay there). Whether one
    was deleted."""
    provider = provider_of(account)
    if provider is None:
        return False
    try:
        provider.key_path.unlink()
    except FileNotFoundError:
        return False
    return True


def dump(data: Mapping[str, Any]) -> str:
    return json.dumps(data, indent=2) + "\n"


MARKER_LOCK: Final = ".aisquare-account.lock"
"""The file a slot's marker writers lock (:func:`update_marker`), beside the marker in its
directory: never the marker itself, which a write replaces by rename (``core.locking``)."""
MARKER_LOCK_WAIT_SECONDS: Final = 5.0
"""How long a marker writer waits for another to finish: a write is one small file."""


def read_marker(path: Path) -> dict[str, Any]:
    """The marker at ``path`` as its JSON object: ``FileNotFoundError`` when there is none,
    ``ValueError`` when it is not a JSON object."""
    loaded: Any = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise ValueError(f"{path} holds no JSON object")
    return loaded


def update_marker(
    account: ClaudeAccount,
    change: Callable[[dict[str, Any]], bool],
    *,
    load: Callable[[Path], dict[str, Any]] = read_marker,
) -> bool:
    """THE read-modify-write of a Kimi slot's marker: under its lock (:data:`MARKER_LOCK`,
    ``core.locking.holding``), the marker read (``load``, :func:`read_marker` unless a writer
    reads it its own way), ``change`` applied to it in place, and the whole written back in one
    atomic replace, every other field kept. ``change`` says whether there is anything to write
    (``False``: nothing is). Whether it was written.

    Its writers are ``claude_kimi.set_auto`` (the opt-in) and ``services.kimi_slots.write_slot``
    (the provider a key's add or re-key records): one in the Accounts page and one in a shell
    can run at once, and each read the marker before the other wrote it, so a re-key racing an
    enable lost one of the two (R1 hard review, nits). Now the second waits for the first and
    reads what it wrote. What :func:`_recorded` kept of the marker is forgotten with the
    write. Every write records the provider's model current: a model its provider retired
    is written as the one that runs in its place (:func:`current_model`). ``TimeoutError``
    (an ``OSError``) past :data:`MARKER_LOCK_WAIT_SECONDS`; ``load``'s errors as it raises
    them."""
    marker = _marker(account)
    with locking.holding(marker.parent / MARKER_LOCK, wait_s=MARKER_LOCK_WAIT_SECONDS):
        data = load(marker)
        if not change(data):
            return False
        _record_current(data)
        atomic.write_replacing(marker, dump(data))
        forget(marker)  # this process's kept answer is the old bytes' (a number reused, too)
    return True


# --- models and effort at a launch (every provider's, by its rules) ---------------------------


class ModelRefused(ValueError):
    """A model a provider-backed slot cannot run, said plainly with what it can."""


@dataclass(frozen=True)
class ModelRules:
    """How one provider maps rlx's model and effort choices onto what its slot runs: its
    ``model_for(requested, provider, slot)`` (the slot's id, or :class:`ModelRefused`), its
    ``effort_for(requested)`` (onto its scale, ``None`` for the slot's own), and its scale as a
    launch's note names it (``claude_kimi.RULES``, ``claude_ergo.RULES``)."""

    label: str
    model_for: Callable[[str | None, SlotProvider, int | None], str]
    effort_for: Callable[[str | None], str | None]
    scale: str


@dataclass(frozen=True)
class LaunchModel:
    """A provider launch's model choice, mapped: the flags' new values and what was changed."""

    model: str
    effort: str | None
    notes: tuple[str, ...]


MODEL_FLAG: Final = "--model"
FALLBACK_FLAG: Final = "--fallback-model"
"""Claude Code's models to fall back to when the first is overloaded, comma-separated; it takes
them in any session (2.1.335). rlx never adds one, so only a typed one is here."""
EFFORT_FLAG: Final = "--effort"


def fallback_models(args: list[str]) -> list[str]:
    """Each model ``args`` names with :data:`FALLBACK_FLAG`, read as Claude Code reads its
    options (``types.option_occurrences``), every comma-separated one apart."""
    from aisquare.core.agent_adapters.types import option_occurrences

    return [
        part.strip()
        for item in option_occurrences(args, FALLBACK_FLAG)
        for part in item.value.split(",")
        if part.strip()
    ]


def _replaced(args: list[str], flag: str, value: str) -> list[str]:
    """``args`` with every ``flag``'s value ``value``, read as Claude Code reads them up to its
    own ``--`` (``types.option_occurrences``): ``--model X`` and ``--model=X`` alike."""
    from aisquare.core.agent_adapters.types import option_occurrences

    out = list(args)
    for item in option_occurrences(args, flag):
        out[item.value_index] = item.prefix + value
    return out


def map_launch_args(
    args: list[str], provider: SlotProvider, rules: ModelRules, *, slot: int | None = None
) -> tuple[list[str], LaunchModel]:
    """``args`` (a Claude Code launch's whole argv after the binary) as a provider-backed slot
    runs them, by its ``rules``: every ``--model`` the slot's id (``rules.model_for``;
    :class:`ModelRefused` for one it cannot run, before anything starts), each model of every
    ``--fallback-model`` likewise (an Anthropic one would fall back off the provider, hard
    reviewer's N1 on #744), every ``--effort`` on the provider's scale (``rules.effort_for``).
    ``--model`` is added when none is given, so the session asks for the slot's model whatever
    a settings file under it says."""
    from aisquare.core.agent_adapters.types import option_occurrences

    notes: list[str] = []
    models = [item.value for item in option_occurrences(args, MODEL_FLAG)]
    chosen = provider.model
    out = list(args)
    for value in models:
        chosen = rules.model_for(value, provider, slot)
        if chosen != value:
            notes.append(f"model {value!r} → {chosen!r} ({rules.label})")
    out = _replaced(out, MODEL_FLAG, chosen) if models else [MODEL_FLAG, chosen, *out]
    for item in option_occurrences(out, FALLBACK_FLAG):
        parts = fallback_models([FALLBACK_FLAG, item.value])
        value = ",".join(dict.fromkeys(rules.model_for(part, provider, slot) for part in parts))
        if parts and value != item.value:
            notes.append(f"fallback model {item.value!r} → {value!r} ({rules.label})")
            out[item.value_index] = item.prefix + value
    effort: str | None = None
    for item in option_occurrences(out, EFFORT_FLAG):
        mapped = rules.effort_for(item.value)
        if mapped is None:
            continue
        effort = mapped
        if mapped != item.value.strip().lower():
            notes.append(f"effort {item.value!r} → {mapped!r} ({rules.label}: {rules.scale})")
    if effort is not None:
        out = _replaced(out, EFFORT_FLAG, effort)
    return out, LaunchModel(chosen, effort, tuple(dict.fromkeys(notes)))
