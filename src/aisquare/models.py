"""Domain models shared by the CLI and service layers.

Storage is not implemented yet, but these models pin down the shapes the
services will accept and return, so the CLI layer can be wired against them
from day one.
"""

from __future__ import annotations

import re
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    computed_field,
    field_serializer,
    model_validator,
)

_SIGNAL_TEXT = re.compile(r"^([a-z0-9][a-z0-9._-]*): (\S+)(?: \(was (\S+)\))?$")
"""The anchored serialization of a signal event's text: ``name: value`` with
an optional `` (was prev)`` tail. Names and values are validated single
tokens at set time, so the decode is exact — never substring matching."""

Pool = Literal["user", "project"]
"""Where context lives: the global user pool or the current project pool."""


def _is_none(value: object) -> bool:
    return value is None


def _default_binary() -> str:
    from aisquare.core.agent_adapters import default_binary  # lazy: the adapters import us

    return default_binary()


class ExportFormat(StrEnum):
    """Supported ``context export`` output formats."""

    md = "md"
    json = "json"


class RedactionLevel(StrEnum):
    """How aggressively captured data is scrubbed before storage."""

    off = "off"
    standard = "standard"
    strict = "strict"


class ContextEntry(BaseModel):
    """A single remembered fact, preference, or convention."""

    id: str
    pool: Pool
    project_id: str | None = None
    """Owning project for ``pool == "project"`` entries; ``None`` for the user pool."""
    text: str
    tags: list[str] = Field(default_factory=list)
    source: str = "manual"
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None = None
    """Set when the entry is soft-deleted; tombstones survive so deletes can sync."""


class DataEnvelope(BaseModel):
    """Payload exchanged over the capture pipe between agents and aisquare."""

    kind: str
    scope: Pool
    payload: dict[str, Any]
    source: str
    ts: datetime


class AgentHookSite(BaseModel):
    """One config directory aisquare installed an agent's hooks into.

    Parallel agent installs (``CLAUDE_CONFIG_DIR=~/.claude2 claude``, run for
    separate rate limits) each keep their own ``settings.json``, so "is this
    agent connected?" has one answer *per directory*, not one per agent.
    """

    config_dir: Path
    hooks_installed: bool = False
    hooks_off: Path | None = None
    """The directory's settings file, when it switches every hook off (``"disableAllHooks":
    true``): Claude Code runs none of them however complete they are, so ``hooks_installed``
    is False, and ``agents connect`` cannot change that. ``None`` otherwise."""
    refused: str | None = None
    """Why ``agents connect`` would refuse the directory, in its words, when its hooks are
    not installed and it would: a settings.json that is not a JSON object or that this
    user may not write, a CLAUDE.md it cannot read, or a recorded directory that no
    longer exists and that connect would not make ("<dir> does not exist"). Connect can
    only fail there, as the doctor and Welcome say. ``None`` otherwise."""
    remedies: list[str] = Field(default_factory=list)
    """What changes ``refused``, as Welcome and the doctor give it (``agents.remedies``)."""
    other_home: bool = Field(default=False, exclude=True)
    """``refused`` is that the directory is another rlx home's (``agents.other_home``, RB2):
    nothing in it cannot be written, and connect leaves it to that home. The table's alone:
    ``agents list --json`` keeps its shape, ``refused`` saying whose it is."""


class AgentInfo(BaseModel):
    """A coding agent aisquare knows how to integrate with."""

    name: str
    detected: bool = False
    config_paths: list[Path] = Field(default_factory=list)
    connected: bool = False
    readiness: str = "not_connected"
    detail: str = ""
    route: str | None = None
    """How aisquare reaches the sessions of the directory a session from this shell reads
    (``core.agents.hook_route``): ``hooks``, the agent's own hooks file; ``plugin``,
    aisquare's plugin for it; ``both``, the plugin standing down beside those hooks; or
    ``None``, neither."""
    sites: list[AgentHookSite] = Field(default_factory=list)
    """Every config dir this agent was connected in, with that dir's hook health."""


class ProjectInfo(BaseModel):
    """A project (workspace) tracked by aisquare."""

    id: str
    root: Path
    linked_repos: list[str] = Field(default_factory=list)
    codename: str | None = None
    """The fleet codename (``amber-otter``) — assigned the first time the project
    enters the fleet, never at ``init``; see ``core.codenames``."""
    onboarded_at: datetime | None = None
    """When the project was added ON PURPOSE (``init``, ``project onboard`` /
    ``link``, the sidebar's ``+``, ``team on``, a fleet spawn) — #139. ``None``
    is a directory a hooked session merely ran in: captured (prompt history and
    injection keep working there) but not shown in the sidebar or ``project
    list`` until something deliberate adds it."""
    group_id: str | None = None
    """The one :class:`ProjectGroup` this project sits in, like a browser tab (#140)."""
    position: int | None = None
    """Manual order inside its scope (its group, or the top level); ``None`` = never
    arranged, which sorts after every arranged project, by name."""
    pinned_at: datetime | None = None
    """Set when the project is pinned: it is listed at the top, with the other pinned rows, in
    pin order, a ★ after its name (PN1)."""
    nickname: str | None = None
    """What a person calls the project, free text like a browser tab's name; ``None``
    shows the directory's name. Unlike the codename it names nothing else, so it can
    hold any text — see ``services.project.set_nickname``."""


class InjectionRecord(BaseModel):
    """A record of the most recent context injection, surfaced by ``why``."""

    injected_at: datetime
    project_id: str | None = None
    user_count: int = 0
    project_count: int = 0
    entry_ids: list[str] = Field(default_factory=list)
    retrieved_chars: int = 0
    """Characters of CI-retrieved context injected this turn (the payload inside
    the frame, after the size cap); 0 when none was."""
    retrieved_items: list[str] = Field(default_factory=list)
    """The knowledge items the briefing carried, as ``item_id vN``, so ``why``
    can name what the agent was shown. Evidence ids stay on the metric row."""


class SetupReport(BaseModel):
    """What ``init`` did, for reporting back to the user."""

    home: Path
    already_initialized: bool
    project: ProjectInfo | None = None
    """The project registered; ``None`` under ``--no-project``, which registers nothing."""
    onboarded: int = 0
    notes: list[str] = Field(default_factory=list)
    first_run: bool = False
    """Whether the home's first open asks for its first repo (``services.first_run_mark``),
    after this run: the installer opens rlx without asking first then (ON1)."""


class ShippingStatus(BaseModel):
    """How the explainability client lane is doing, for ``status``.

    ``sent`` counts records handed to the SDK's durable inbox, which is where
    delivery guarantees live from that point on — not an acknowledgement from
    the gateway. ``dead`` is ours: records this CLI gave up on before the SDK
    ever saw them.
    """

    configured: bool
    queued: int
    sent: int
    dead: int
    reason: str


class StatusReport(BaseModel):
    """A snapshot of installation health for ``status``."""

    home: Path
    initialized: bool
    user_entries: int
    project_entries: int
    active_project: ProjectInfo
    project_count: int
    """The projects ``project list`` shows — added on purpose (#139)."""
    captured_count: int = 0
    """The directories hooked sessions captured that nothing added on purpose:
    registered but hidden, listed by ``project list --all`` (#139)."""
    agents_detected: list[str] = Field(default_factory=list)
    agents_connected: list[str] = Field(default_factory=list)
    shipping: ShippingStatus | None = None
    """Present only once shipping is configured, or while something is still
    buffered from when it was. An install that declined the step reports
    exactly what it reported before — that is acceptance clause one."""


class CheckStatus(StrEnum):
    """Severity of a ``doctor`` check: healthy, degraded-but-usable, or broken."""

    ok = "ok"
    warn = "warn"
    fail = "fail"


class DoctorCheck(BaseModel):
    """One diagnostic check result from ``doctor``."""

    name: str
    status: CheckStatus
    detail: str
    fix: str | None = None  # actionable guidance when not ok
    ui_fix: str | None = None
    """What asq's Doctor page says in place of ``fix``, where rlx itself has the way: the
    button, the page, the row to press (R13, #146). ``fix`` stays the shell's: the CLI prints
    it, its commands make the page's buttons, and a manager asked to fix the row is handed
    it. ``None``: the page says the button or the manager that fixes it, never a command."""
    offer: str | None = None
    """An ok row's optional improvement, as the shell would run it (``rlx accounts statusline
    --install``, ``gh auth login``): asq's Doctor makes it a quiet button in the folded passing
    section, which opens it in a pane. Never a problem, never counted (0.10.2, #15)."""
    notice: bool = False
    """An ok row worth seeing though nothing failed: both Doctors show it with its ``fix``,
    plain words here, and asq's keeps it above the fold of the passing ones. Never counted: the
    mark beside Doctor is for what failed and needs a person (FS1)."""


class PromptRecord(BaseModel):
    """A captured user prompt — how the user asked their agent, for replay."""

    id: str
    project_id: str | None = None
    text: str
    source: str = "claude-code"
    created_at: datetime


# --- Claude Code accounts (core.claude_accounts, services.claude_accounts) --------


class ClaudeAccount(BaseModel):
    """One coding-agent login the CLI can launch: a numbered slot over a home directory.

    Slot 1 is the machine's default — whatever a plain ``claude`` in this shell
    uses (``CLAUDE_CONFIG_DIR`` when set, ``~/.claude`` otherwise) — and is never
    a directory of ours. Every other slot is a directory the CLI created and
    owns, launched by pointing ``CLAUDE_CONFIG_DIR`` and ``CLAUDE_CODE_TMPDIR``
    at it.

    Codex logins are slots too (``agent="codex"``): slot 0 is the plain ``codex``
    (``CODEX_HOME``, else ``~/.codex``), and a managed one is a directory under
    ``codex-accounts`` launched with ``CODEX_HOME`` pointing at it. One ladder
    numbers the managed slots of both agents, so a number names one account.
    """

    slot: int
    config_dir: Path
    agent: str = "claude-code"
    """The coding agent whose login this is (``core.agent_adapters`` id)."""
    tmp_dir: Path | None = None
    """The account's own ``CLAUDE_CODE_TMPDIR``; ``None`` for the default slot."""
    managed: bool = False
    """True when the CLI created ``config_dir`` (every slot but the default)."""
    # --- what the REGISTRY says about the slot (``claude_account`` in the store) ---
    #
    # The directories stay the record of WHICH accounts exist and who is signed in
    # (core.claude_accounts). These three fields are the operator's ARRANGEMENT of
    # them — a name, an order, a veto — which no directory can carry, so they
    # live in SQLite and are folded onto the account by
    # ``services.claude_accounts.list_accounts``. A ``ClaudeAccount`` built by the
    # core alone has the defaults below, which read as "no arrangement": that is
    # deliberate, so nothing in the core has to open the store.
    alias: str | None = None
    """The operator's name for the slot (``work``, ``personal``), unique; ``None`` when unnamed."""
    position: int | None = None
    """Its rank in the priority order, 1 first; ``None`` before the registry has seen it."""
    disabled: bool = False
    """Never chosen automatically (priority, headroom); still usable by name."""


class ClaudeAccountRecord(BaseModel):
    """One row of the ``claude_account`` registry: the arrangement of a slot, not the slot.

    ``slot`` is the join to the directory; ``config_dir`` is recorded for the
    launch record's benefit and never used to decide anything — the directory
    is re-read from disk every time, so a row whose directory has gone is a
    row to drop, not a directory to trust.
    """

    slot: int
    config_dir: Path
    alias: str | None = None
    position: int
    is_default: bool = False
    """The retired machine-default flag: rank 1 is the default (#8 on the board), and the
    registry's read promotes a slot still flagged to rank 1 and clears it."""
    disabled: bool = False
    created_at: datetime


class PlanRefusal(BaseModel):
    """A login its agent's service will not serve on its plan or workspace
    (``core.agent_adapters.types.SlotProfile.refused``: a Kimi Code CLI login whose workspace
    has no Kimi Code): a few words for a cell, why, and the fix."""

    short: str
    why: str
    fix: str


class AccountProvider(BaseModel):
    """The model provider behind a Claude Code slot that is not Anthropic's: a Kimi Code-backed
    slot's, or an Amazon Ergo slot's (``core.agent_adapters.claude_provider``). Never the key,
    nor where it is kept."""

    name: str
    """``kimi`` or ``ergo``."""
    region: str
    """Kimi's ``global`` (kimi.ai) or ``china`` (kimi.com); Ergo's AWS Region (``us-west-2``)."""
    base_url: str
    """Where its requests go: Kimi's Anthropic-compatible base URL (``ANTHROPIC_BASE_URL``), or
    Bedrock's runtime in the slot's Region, which rlx's local bridge calls for an Ergo slot."""
    model: str
    """The model every request asks for (``k3.1-pro``, ``k3.1-pro[1m]``; Ergo's inference
    profile, ``global.amazon.ergo-1.0`` or ``us.amazon.ergo-1.0``)."""
    automatic: bool = False
    """Whether an automatic pick (headroom, the order past rank 1, a hand-over) may take the
    slot: false until the owner opts it in (``accounts enable``; ``core.auto_selectable``). A
    flag, a role binding and a default take it either way (R1 S10)."""

    @property
    def short(self) -> str:
        """``Kimi``, ``Ergo``: the provider in a word, as a row's words name it
        (``claude_provider.Provider.short``); its name for one the table has no row for."""
        from aisquare.core.agent_adapters import claude_provider

        found = claude_provider.provider_row(self.name)
        return found.short if found is not None else self.name

    @property
    def stage_mark(self) -> str:
        """``" (beta)"`` after the kind's name where a person sees it (Spawn's account list),
        ``""`` for a stable one and for one the table has no row for
        (``claude_provider.Provider.stage_mark``)."""
        from aisquare.core.agent_adapters import claude_provider

        return claude_provider.provider_stage_mark(self.name)

    @property
    def label(self) -> str:
        """``Claude Code on Kimi``, ``Amazon Ergo``: the kind's name
        (``claude_provider.Provider.label``); its name for one the table has no row for."""
        from aisquare.core.agent_adapters import claude_provider

        found = claude_provider.provider_row(self.name)
        return found.label if found is not None else self.name

    @property
    def shown(self) -> str:
        """``Amazon Ergo (beta)``, ``Claude Code on Kimi (beta)``: how a picker names a slot of
        the kind (``claude_provider.Provider.shown``); its name for one the table has no row
        for."""
        from aisquare.core.agent_adapters import claude_provider

        found = claude_provider.provider_row(self.name)
        return found.shown if found is not None else self.name


class ClaudeIdentity(BaseModel):
    """Who a Claude Code config directory is signed in as, read from its ``.claude.json``.

    For a Codex home, the claims of the id token ``auth.json`` holds (never the token);
    an API-key login has no email and reads ``API key``.
    """

    email: str
    organization: str | None = None
    account_uuid: str | None = None


def _left(used: float | None) -> float | None:
    return None if used is None else min(100.0, max(0.0, 100.0 - used))


SESSION_WINDOW = "session"
"""The shorter of the two windows Claude Code's ``/usage`` reads (five hours) and Codex's
primary rate limit: what the Accounts page's ``session`` columns show."""
WEEK_WINDOW = "week"
"""The longer (seven days), and Codex's secondary: the Accounts page's ``week`` columns."""
MONTH_WINDOW = "month"
"""A monthly quota (a Kimi Code plan's): about thirty days, shown where a plan has no week."""
SESSION_MINUTES = 5 * 60
WEEK_MINUTES = 7 * 24 * 60


class UsageWindow(BaseModel):
    """One rate-limit window of an account (``ClaudeUsage.windows``): what it is called, how
    long it is, how much of it is USED (0-100, ``None`` where it went unread) and when it
    resets. Claude Code's are the five-hour ``session`` and the seven-day ``week``; an agent
    of daily per-model quotas has one per model (``pro daily``, 1440 minutes)."""

    model_config = ConfigDict(frozen=True)

    name: str
    minutes: int | None = None
    used_percent: float | None = None
    resets_at: datetime | None = None


def session_and_week(
    session_percent: float | None,
    session_resets_at: datetime | None,
    week_percent: float | None,
    week_resets_at: datetime | None,
) -> tuple[UsageWindow, ...]:
    """The :data:`SESSION_WINDOW` and :data:`WEEK_WINDOW` of a reading in those four fields,
    each only where it says something (a percent, or a reset): the windows the plan HAS. A
    Claude Max plan with a weekly limit alone answers with no five-hour window (2026-11-13),
    as a Codex business plan records its week alone, so its reading is the week, which the
    pick ranks it by; it was kept as an unread five-hour window, and a reading whose shortest
    window went unread ranks nowhere (:attr:`ClaudeUsage.ranked_percent`), so the account
    with the most room was left out of every pick and count."""
    windows = (
        UsageWindow(
            name=SESSION_WINDOW,
            minutes=SESSION_MINUTES,
            used_percent=session_percent,
            resets_at=session_resets_at,
        ),
        UsageWindow(
            name=WEEK_WINDOW,
            minutes=WEEK_MINUTES,
            used_percent=week_percent,
            resets_at=week_resets_at,
        ),
    )
    return tuple(
        window
        for window in windows
        if window.used_percent is not None or window.resets_at is not None
    )


class UsageCause(StrEnum):
    """Why an account has no usage to show (:attr:`ClaudeUsage.cause`), as a kind.

    Set where the reading is made (``services.claude_accounts``), so the Accounts page and
    ``accounts usage`` act on the kind and never on :attr:`ClaudeUsage.reason`'s words. What
    to do about each is ``services.claude_accounts.USAGE_FIXES``, the one table of fixes.
    """

    # no login to read with
    not_signed_in = "not_signed_in"
    token_missing = "token_missing"
    token_expired = "token_expired"
    token_rejected = "token_rejected"
    # one of the two above, while Claude Code is asked to refresh the token (not a log-in yet)
    token_refreshing = "token_refreshing"

    # the macOS Keychain would not say
    keychain_locked = "keychain_locked"
    keychain_locked_ssh = "keychain_locked_ssh"  # locked in an SSH login into the Mac
    keychain_refused = "keychain_refused"
    keychain_timeout = "keychain_timeout"
    keychain_failed = "keychain_failed"

    # the usage endpoint
    rate_limited = "rate_limited"
    unreachable = "unreachable"
    tls_bundle = "tls_bundle"
    tls_cert = "tls_cert"
    http_error = "http_error"
    bad_answer = "bad_answer"
    read_failed = "read_failed"

    # the account's provider keeps its figures to its own client (a Kimi-backed slot whose
    # /usages has none for its key: ``agent_adapters.claude_kimi.NOT_REPORTED``)
    not_reported = "not_reported"
    # the provider refused the slot's key itself (a Kimi-backed slot's 401, or a 403 that is
    # Kimi's authentication error: ``agent_adapters.claude_kimi.key_refused``): out of every
    # automatic choice until the key is re-added
    key_refused = "key_refused"
    # the provider took the key and refused the account's plan (a Kimi-backed slot's 403 in
    # which Kimi says it "does not have access to Kimi Code":
    # ``agent_adapters.claude_kimi.plan_refused``, a plan or seat without Kimi Code): out of
    # every automatic choice until Kimi answers it again
    plan_refused = "plan_refused"
    # the provider took the key and would not answer (a Kimi-backed slot's other 403: membership
    # it could not verify just then, a model the plan lacks:
    # ``agent_adapters.claude_kimi.turned_away``): a reading not taken, held against nothing
    turned_away = "turned_away"


class UsageSpend(BaseModel):
    """What a pay-per-token account (an Amazon Ergo slot on Bedrock) spent, priced from its own
    transcripts at the provider's list price: an ESTIMATE, never the provider's bill. Local
    days and the local calendar month."""

    today_usd: float
    month_usd: float
    basis: str
    """How it was priced, for a tooltip: the price and where the tokens were read."""
    unpriced: int = 0
    """Requests this month whose model the price table has no row for: counted out of the
    figures, said beside them."""
    counted: bool = Field(default=False, exclude_if=lambda value: value is False)
    """The agent's own count, taken as it ran (opencode's), and no estimate of rlx's."""

    @property
    def said(self) -> str:
        """``$0.42 today · $3.10 this month``."""
        return f"{self.today_said} · {self.month_said} this month"

    @property
    def today_said(self) -> str:
        """``$0.42 today``: the session cell's line."""
        return f"{usd(self.today_usd)} today"

    @property
    def month_said(self) -> str:
        """``$3.10``: the month cell's figure."""
        return usd(self.month_usd)


def usd(amount: float) -> str:
    """``$3.10``; a spend under a cent but not nothing is ``<$0.01``, never ``$0.00``."""
    if 0 < amount < 0.005:
        return "<$0.01"
    return f"${amount:,.2f}"


class ClaudeUsage(BaseModel):
    """One account's rate-limit windows (:attr:`windows`), as its agent's own reader takes
    them: Claude Code's ``/usage`` endpoint, a Codex account's newest ``token_count`` its
    sessions recorded (``core.codex_accounts.usage``: the shorter window is ``session``,
    the longer ``week``, and ``fetched_at`` is when that session recorded it), an agent of
    daily per-model quotas one window per model.

    Every percentage here is percent USED (0-100), never the share left: 40
    means 40 % used and 60 % left. An agent on a fresh install read the bare
    ``session_percent`` as what remained and rationed an account that was
    nearly empty, so the JSON carries both sides under names that say which:
    ``*_used_percent`` and ``*_left_percent`` (``session_percent`` and
    ``week_percent`` stay, for the readers that already know them). They are views of
    :attr:`windows`: the window of that name's, ``None`` where the reading has none. A
    reading given those fields instead of ``windows`` holds the windows they say
    (:func:`session_and_week`).
    """

    available: bool
    reason: str | None = None
    """Why nothing could be read, when ``available`` is False: what is wrong, in words."""
    cause: UsageCause | None = None
    """The kind of :attr:`reason`, when ``available`` is False."""
    fix: str | None = None
    """What to do about :attr:`cause` (``press Log in …``), or ``None`` when nothing done on
    this machine helps: from ``services.claude_accounts.usage_fix``, with the cause."""
    needs_login: bool = False
    """Signed in, but the stored token has expired or was rejected: a session on the
    account refreshes it. False for every other reason nothing could be read."""
    windows: tuple[UsageWindow, ...] = ()
    """The account's windows, shortest first: those its plan has, each read or not."""
    spend: UsageSpend | None = Field(default=None, exclude_if=lambda value: value is None)
    """A pay-per-token account's spend (an Amazon Ergo slot's), in place of windows it has
    none of; ``None`` for every other reading, which a dump leaves out, so no other account's
    JSON changes."""
    family_week_percent: dict[str, float] = Field(default_factory=dict)
    """The per-family weeks (``seven_day_opus`` → ``opus``…): percent USED (0-100). Such a
    limit applies only to requests to that model family (#277), so a pick counts it for an
    agent of that family alone (``services.claude_accounts.headroom_percent``) and it is not
    one of :attr:`windows`, every one of which limits every request. Live readings only:
    the cache keeps the shared windows, and a spent family week is remembered as a limit
    mark instead (``remember_limit``)."""
    family_week_resets_at: dict[str, datetime] = Field(default_factory=dict)
    """When each family week resets, where the endpoint said."""
    fetched_at: datetime | None = None
    """When the reading was taken — or, when nothing could be read, when that was found out."""
    last_failed_at: datetime | None = None
    """When a later try to read failed without replacing this reading: an unreachable
    endpoint or an HTTP error after it, while it is still within the five-minute cache.
    The figure stands; the line that says how old it is says the try failed too. Since
    F1 of #400 the figure stands whatever its age: a reading on record is shown, with
    its age and :attr:`last_failed_reason`, rather than ``—``."""
    last_failed_reason: str | None = None
    """Why the try at :attr:`last_failed_at` read nothing ("rate-limited until 14:32",
    "could not reach the usage endpoint …"), shown beside the older figure it kept."""
    last_failed_cause: UsageCause | None = None
    """The :attr:`cause` of that try, so the older figure shows its fix too
    (``services.claude_accounts.kept_fix_line``): a TLS failure on an account with a
    reading on record shows the figure, and the fix is the only word of what to do."""
    rate_limited: bool = False
    """The usage endpoint answered HTTP 429 (or 503 with ``Retry-After``) for this account,
    now or on a try still being waited out: logging in again does not clear it."""
    rate_limited_until: datetime | None = None
    """No usage request is sent for this account before then: the endpoint's
    ``Retry-After``, or an exponential default when it sent none. Recorded on disk, so
    every ``aisquare`` process, the Accounts page and ``--refresh`` wait it out too."""
    refresh_retry_at: datetime | None = None
    """A stale token's quiet refresh (``token_refreshing``) failed once: the one retry is due
    then, made by the first read at or after it. ``None`` while the first is still running."""
    recorded_elsewhere: bool = False
    """Not taken by this process: its Keychain is locked (an SSH login into the Mac), so the
    figure is one another process recorded for the login a process that could read the
    Keychain saw in the slot last: the Mac's own asq, or an agent's status line it took in
    (``services.claude_accounts._logins``). Said beside its age, ``via the Mac's asq · 2m
    ago``; counted, picked by and aged like a reading taken here."""

    @computed_field  # type: ignore[prop-decorator]
    @property
    def kept(self) -> bool:
        """Not a live reading: the endpoint asked to wait (:attr:`rate_limited`), or a failed
        read is showing the last good figure (:attr:`last_failed_reason`). Shown with its age;
        never counted as live. In ``--json`` so a reader need not work it out from the two
        (review of #408, n3)."""
        return self.rate_limited or self.last_failed_reason is not None

    @model_validator(mode="before")
    @classmethod
    def _session_and_week(cls, data: Any) -> Any:
        """``session_percent=``/``week_percent=`` (and their resets), as every reading was
        given before :attr:`windows`, are those windows."""
        named = ("session_percent", "session_resets_at", "week_percent", "week_resets_at")
        if not isinstance(data, dict) or not any(key in data for key in named):
            return data
        data = dict(data)
        given = [data.pop(key, None) for key in named]
        data.setdefault("windows", session_and_week(*given))
        return data

    @model_validator(mode="after")
    def _shortest_first(self) -> ClaudeUsage:
        ordered = tuple(sorted(self.windows, key=lambda w: (w.minutes is None, w.minutes or 0)))
        if ordered != self.windows:
            object.__setattr__(self, "windows", ordered)
        return self

    def window(self, name: str) -> UsageWindow | None:
        """The window called ``name``, or ``None`` when the reading has none."""
        return next((window for window in self.windows if window.name == name), None)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def limiting(self) -> UsageWindow | None:
        """The window that limits: the most used of those read (the shorter on a tie), or
        ``None`` with none read. What the agent rows, the info line, a pick, the Accounts
        page and ``accounts usage`` go by, and the JSON says: a weekly or a daily limit
        refuses requests exactly as a five-hour one does."""
        read = [window for window in self.windows if window.used_percent is not None]
        return max(read, key=lambda window: window.used_percent or 0.0, default=None)

    @property
    def own_windows(self) -> tuple[UsageWindow, ...]:
        """Every window, when one is called other than ``session``, ``week`` and ``month`` (an
        agent of daily per-model quotas), for the listings to show each by its name; ``()`` for
        a reading their session, week and month columns show whole (Claude Code's, Codex's, a
        Kimi Code plan's). A month was such a window until #106: a Kimi row repeated its
        session and month on lines of their own under the row."""
        named = {SESSION_WINDOW, WEEK_WINDOW, MONTH_WINDOW}
        return self.windows if any(w.name not in named for w in self.windows) else ()

    @property
    def weekly_only(self) -> bool:
        """A reading of a plan with a :data:`WEEK_WINDOW` and no :data:`SESSION_WINDOW` (a
        Claude Max plan with a weekly limit alone, a Codex business plan): ranked, counted
        and shown by its week, its session cell saying it has no five-hour limit, never
        ``—``, a problem or 0 %. ``False`` for a reading that failed or was never made,
        which has no windows, and for one whose windows go by their own names."""
        return (
            self.available
            and self.window(SESSION_WINDOW) is None
            and self.window(WEEK_WINDOW) is not None
            and not self.own_windows
        )

    @property
    def ranked_percent(self) -> float | None:
        """How full the account reads for a pick: :attr:`limiting`'s percent USED, or
        ``None`` while its shortest window went unread: a reading that failed has none, and
        a window a kept reading has seen reset reads no figure. A plan without a five-hour
        window (:attr:`weekly_only`) has its week first, and is ranked by it."""
        if not self.available or not self.windows or self.windows[0].used_percent is None:
            return None
        limiting = self.limiting
        return None if limiting is None else limiting.used_percent

    @computed_field  # type: ignore[prop-decorator]
    @property
    def session_percent(self) -> float | None:
        """The rolling five-hour window: percent USED (0-100)."""
        window = self.window(SESSION_WINDOW)
        return None if window is None else window.used_percent

    @computed_field  # type: ignore[prop-decorator]
    @property
    def session_resets_at(self) -> datetime | None:
        window = self.window(SESSION_WINDOW)
        return None if window is None else window.resets_at

    @computed_field  # type: ignore[prop-decorator]
    @property
    def week_percent(self) -> float | None:
        """The rolling seven-day window: percent USED (0-100)."""
        window = self.window(WEEK_WINDOW)
        return None if window is None else window.used_percent

    @computed_field  # type: ignore[prop-decorator]
    @property
    def week_resets_at(self) -> datetime | None:
        window = self.window(WEEK_WINDOW)
        return None if window is None else window.resets_at

    @computed_field  # type: ignore[prop-decorator]
    @property
    def session_used_percent(self) -> float | None:
        """The five-hour window: percent USED (0-100) — ``session_percent``, named for it."""
        return self.session_percent

    @computed_field  # type: ignore[prop-decorator]
    @property
    def week_used_percent(self) -> float | None:
        """The seven-day window: percent USED (0-100) — ``week_percent``, named for it."""
        return self.week_percent

    @computed_field  # type: ignore[prop-decorator]
    @property
    def session_left_percent(self) -> float | None:
        """The five-hour window: percent LEFT (0-100), ``100 - session_used_percent``."""
        return _left(self.session_percent)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def week_left_percent(self) -> float | None:
        """The seven-day window: percent LEFT (0-100), ``100 - week_used_percent``."""
        return _left(self.week_percent)


class UsageSample(BaseModel):
    """One reading of an account's windows, kept so a rate can be computed (#146).

    Written by ``services.claude_accounts``' recording readers whenever usage
    is fetched — the Accounts page's minute tick, ``accounts usage``, a headroom
    pick — and read back to say how fast the window is filling. Samples are
    pruned after a week; they are a derived convenience, never the record.
    """

    slot: int
    fetched_at: datetime
    session_percent: float | None = None
    session_resets_at: datetime | None = None
    week_percent: float | None = None
    week_resets_at: datetime | None = None
    token_fingerprint: str | None = None
    """Which token took the reading: a fingerprint of it (never the token), so the
    five-minute cache serves a reading only to the login that took it. ``None`` on a
    reading recorded before it was kept (schema v28)."""
    windows: tuple[UsageWindow, ...] | None = None
    """Every window of the reading (schema v40), so the cache serves an agent whose windows
    are not a session and a week (a daily quota per model) what it read. ``None`` on a
    reading recorded before it was kept: its session and week fields are all it had."""


class UsageTrend(BaseModel):
    """Where an account's five-hour window is heading, from the samples of this window."""

    percent: float
    resets_at: datetime | None = None
    per_hour: float | None = None
    """Percentage points per hour over the sampled span; ``None`` when the span is too short."""
    minutes_to_limit: float | None = None
    """At the current rate, how long until 100 %; ``None`` when flat, falling or unknown."""
    span_minutes: float = 0.0
    """How long the samples behind the rate cover — the reader's measure of how much to trust it."""


HeadroomLevel = Literal["good", "fair", "low", "critical", "empty", "unknown"]
"""How much room the fleet's accounts have left, in one word (see ``HeadroomSummary``)."""


class WeekReset(BaseModel):
    """The account whose weekly window resets first, and when (#287)."""

    slot: int
    resets_at: datetime
    agent: str | None = Field(default=None, exclude=True)
    """Whose account ``slot`` is (``None``: Claude Code's), so the fleet line names it and not
    another agent's account in its number (#106). Not in ``--json``: 0.9.2's shape."""


class HeadroomSummary(BaseModel):
    """What is LEFT across the fleet's accounts, in one figure and one word.

    Built by ``services.claude_accounts.fleet_headroom``, whose docstring states
    the formula; the sidebar's dot and ``n x claude`` are drawn from it.
    """

    level: HeadroomLevel
    percent_left: float | None = None
    """The mean share LEFT over the usable accounts (0-100); ``None`` when none is usable."""
    usable: int = 0
    """Enabled accounts with a readable reading — what a spawn could run on."""
    needs_login: int = 0
    """Signed-in accounts whose token has expired or was rejected: a session on each fixes it."""
    left_by_slot: dict[int, float] = Field(default_factory=dict)
    """Each usable account's share LEFT, ``100 -`` its window that limits."""
    limit_by_slot: dict[int, float] = Field(default_factory=dict)
    """Each usable account's window that limits (``ClaudeUsage.limiting``: the five-hour one
    unless another, the week, a model's daily quota, is fuller), percent USED: what the
    sidebar's agent rows and the agent info line show beside an agent's account."""
    session_by_slot: dict[int, float] = Field(default_factory=dict)
    """Each usable account's five-hour window, percent USED — never another window — and no
    entry for one whose reading has none: 0.9.2's key, kept as 0.9.2 filled it, so a script
    that reads ``accounts usage --summary --json`` reads what it did (C1's audit of #120).
    What an agent row shows is :attr:`limit_by_slot`."""
    fetched_at: datetime | None = None
    """The OLDEST reading behind the figure: the summary is no staler than this."""
    week_left_by_slot: dict[int, float] = Field(default_factory=dict)
    """Each usable account's WEEKLY window LEFT, ``100 - week used`` (#287)."""
    week_percent_left: float | None = None
    """The mean of :attr:`week_left_by_slot` (0-100); ``None`` with no week read."""
    weeks_left: float | None = None
    """The sum of ``(100 - week used) / 100``: account-weeks left, read as "1.8 of 3"."""
    week_resets_soonest: WeekReset | None = None
    """The usable account whose weekly window resets first, and when."""
    limit_by_account: dict[tuple[str, int], float] = Field(default_factory=dict, exclude=True)
    """:attr:`limit_by_slot` by agent and number: in a number two agents share (a 0.9.2
    rollback's), each account's own (#106), where :attr:`limit_by_slot` has one. Not in
    ``--json``, whose keys are numbers."""
    week_left_by_account: dict[tuple[str, int], float] = Field(default_factory=dict, exclude=True)
    """:attr:`week_left_by_slot` by agent and number, as :attr:`limit_by_account` is."""
    stale: int = Field(default=0, exclude=True)
    """How many of the :attr:`usable` accounts are counted on no live reading: signed in, their
    token expired, which only their next session renews (a native Kimi Code account's; rlx
    never renews one). Each counts in :attr:`usable`, and its last reading, however old, in
    :attr:`percent_left`, which is then drawn as an old figure (``~58%``); the per-account
    fields have live readings alone. Only in the summary the line under *Settings* is drawn
    from (``read_fleet_headroom``), and not in ``--json``."""


class StatuslineSession(BaseModel):
    """One Claude Code session as its status line last reported it (#287, 2c).

    Read from ``<aisquare home>/cache/statusline/<session_id>.json``, which
    ``asq-statusline`` writes on each assistant message of any session carrying it —
    hand-launched and non-project sessions too. Never a prompt: the ids, the cwd, the
    model and the figures Claude Code shows.
    """

    session_id: str
    updated_at: datetime
    cwd: str | None = None
    model: str | None = None
    config_dir: str | None = None
    """``CLAUDE_CONFIG_DIR`` in the session's environment; ``None`` for the plain claude."""
    slot: int | None = None
    """The account it runs on, from :attr:`config_dir`; ``None`` for a directory not ours."""
    account: str | None = None
    """That account's name (its alias, ``account N`` or ``plain claude``)."""
    fleet_agent: str | None = None
    """``AISQUARE_FLEET_AGENT``: the fleet row it runs in, when a fleet spawn started it."""
    fleet_label: str | None = None
    """That row's label, when the store still has it."""
    session_percent: float | None = None
    """The five-hour window, percent USED; ``None`` without ``rate_limits`` (an API key)."""
    session_resets_at: datetime | None = None
    week_percent: float | None = None
    week_resets_at: datetime | None = None
    context_percent: float | None = None
    cost_usd: float | None = None


class StatuslineSite(BaseModel):
    """One account's Claude Code ``statusLine``, as ``accounts statusline`` found or left it."""

    slot: int
    account: str
    settings_path: str
    state: Literal["none", "ours", "wrapped", "foreign", "unreadable", "shared"]
    """``none``; ``ours`` (``asq-statusline``); ``wrapped`` (ours, running the user's own
    command first); ``foreign`` (the user's own, left alone); ``unreadable`` (a settings
    file that is not a JSON object, left alone); ``shared`` (the same file as an account
    listed before it, through ``[accounts] share``)."""
    theirs: str | None = None
    """The user's own command: the one left alone, or the one ours wraps."""
    changed: bool = False
    """Whether this run wrote the file."""
    error: str | None = None
    note: str | None = None
    """Why ``--install --wrap`` left a ``foreign`` command as it is, when it did not wrap it."""


class AdoptableConversation(BaseModel):
    """A coding agent's conversation on one of the CLI's accounts that no fleet row owns
    (#290): what ``fleet adopt --list`` shows and ``fleet adopt`` takes."""

    session_id: str
    """The agent's own id for it, which ``fleet adopt`` takes (Claude Code's is the board's
    too; Codex's is its thread id, which ``codex resume`` names)."""
    agent: str = "claude-code"
    """The agent whose conversation it is (``core.agent_adapters`` id): the one it resumes on."""
    transcript_path: str
    slot: int
    """The account whose config dir holds the transcript: the one it resumes on."""
    account: str
    cwd: str | None = None
    """The directory the conversation ran in, as its transcript records it."""
    project_id: str | None = None
    """The onboarded project that holds :attr:`cwd`; ``None`` when none does."""
    last_activity: datetime
    """When the transcript was last written."""
    first_prompt: str | None = None
    """The first thing the user typed, cut to a line."""
    held_by: int | None = None
    """The pid of a live process still holding the session; ``None`` when none does."""


class ClaudeAccountStatus(BaseModel):
    """Everything the Accounts page shows about one slot, minus the usage it fetches live."""

    account: ClaudeAccount
    label: str
    """``default`` for slot 1, ``account N`` otherwise."""
    identity: ClaudeIdentity | None = None
    signed_in: bool = False
    token_state: str = "missing"
    """``ok``, ``expired``, ``missing`` or ``unreadable`` — the state of the stored OAuth token.

    ``unreadable``: on macOS, a Keychain that would not show it (locked, an unlock cancelled,
    access refused, no answer); the account still counts as signed in."""
    subscription: str | None = None
    """The plan the credentials file names (``max``, ``team``, …), when it does."""
    hooks_installed: bool = False
    detail: str = ""
    usage: ClaudeUsage | None = None
    provider: AccountProvider | None = Field(default=None, exclude_if=lambda value: value is None)
    """The provider behind a Claude Code slot that is not Anthropic's (a Kimi-backed or an Amazon
    Ergo slot); ``None`` for every other slot, which a dump leaves out: an account's JSON on a
    machine with no provider slot is 0.10.3's, byte for byte
    (``tests/test_shown_usage_is_each_accounts_own.py``)."""
    workspace: str | None = Field(default=None, exclude_if=lambda value: value is None)
    """The workspace a Kimi Code CLI login is on (``Personal``, a Kimi Business workspace's
    name: ``AgentAccounts.profile``), for display; ``None`` for every other slot and while
    unread, which a dump leaves out."""
    refused: PlanRefusal | None = Field(default=None, exclude_if=lambda value: value is None)
    """Why a Kimi Code CLI login's workspace has no Kimi Code, and the fix
    (``SlotProfile.refused``); ``None`` otherwise, which a dump leaves out."""
    pays_per_use: bool = Field(default=False, exclude_if=lambda value: value is False)
    """An account of an agent that signs in to several providers (opencode's) is paid for by
    use: no plan, no limit to show. A dump leaves it out of every other."""


class SignIn(BaseModel):
    """One way to sign in to an account (``AgentAccounts.sign_ins``)."""

    model_config = ConfigDict(frozen=True)

    name: str
    """What ``accounts add --provider`` takes, and the slot remembers."""
    label: str
    """What a person picks: ``OpenCode account``, ``Anthropic key``."""
    args: tuple[str, ...]
    """As ``AgentAccounts.sign_in_args``."""
    steps: str
    """As ``AgentAccounts.sign_in_steps``."""


class ClaudeInstall(BaseModel):
    """Whether a coding agent (Claude Code unless named) is on this machine, and which one."""

    installed: bool
    binary: str | None = None
    version: str | None = None
    too_old: str | None = Field(default=None, exclude_if=lambda value: value is None)
    """Why rlx starts nothing on it: a release older than the oldest it drives
    (``core.agents.too_old``). A dump leaves it out where there is none."""


class AccountsOverview(BaseModel):
    """The Accounts page in one read: the installs and every slot."""

    claude: ClaudeInstall
    accounts: list[ClaudeAccountStatus] = Field(default_factory=list)
    installs: dict[str, ClaudeInstall] = Field(default_factory=dict)
    """Every agent with account slots, by adapter id — Claude Code's is ``claude`` too."""
    own: list[ClaudeAccount] = Field(default_factory=list, exclude_if=lambda value: not value)
    """The person's own homes that rlx starts no agent on (``AgentAccounts.plain_runs``:
    opencode's), where there is one. A dump leaves them out where there is none."""


# --- Collective Intelligence: the vocabularies both layers share --------------
#
# The wire models in ``services.ci_contract`` and the per-turn ``metric`` row are
# spelled from ONE set of names, defined here because ``models`` may not import
# ``services``. Every value below that the server owns is fixed by hook contract
# v2 (``tests/fixtures/ci_contract/v2/schemas``); changing one is a contract
# revision, not an edit.

HookTrigger = Literal["session_start", "prompt_submit", "agent_request"]
"""Why the CLI called the server: the two hook events, plus ``agent_request``
for the MCP recall tool — which travels on the pull route, not the hook."""

BriefingStatus = Literal["served", "empty", "degraded", "unavailable"]
"""The server's own verdict on a call. ``unavailable`` is never a baseline."""

HookAction = Literal["inject", "noop"]
"""What the server asks the CLI to do — the only two actions v2 has."""

CacheStatus = Literal["hit", "miss", "bypass"]
"""The server's cache report for one briefing (the client keeps no response cache)."""

RunKind = Literal["live", "replay"]
"""Whether a turn was a developer's live session or a replay of one. Recorded
locally from the first v2 build; not yet a wire field (seam doc J12)."""

DeliverySource = Literal["descriptor", "override"]
"""Which document decided how a turn was delivered: the descriptor the server
published, or the staging override (``services/ci_override.py``) standing in for
it while the server's descriptor still says ``direct_api``. Rows the two produce
are never summed; a row from an override measures nothing."""


class ClientReason(StrEnum):
    """Why there is no usable server decision on a turn, or ``none``.

    A separate axis from the server's ``status``, recorded beside it on every
    row. The values fall into three groups that aggregates must never mix:

    - **baseline** — the client never asked, because the experiment is off or
      not configured. These rows ARE the control data.
    - **by design** — the experiment is on and the client chose not to call:
      the descriptor did not list the trigger, or there was nothing to send.
    - **failures** — the client tried and did not get a usable answer. Treated
      like the server's ``unavailable``: excluded by reason code, never counted
      as "CI had nothing to say".

    ``none`` means the server answered and this build understood it.
    """

    none = "none"

    # baseline
    disabled = "disabled"
    not_configured = "not_configured"
    no_run = "no_run"

    # by design
    trigger_not_in_descriptor = "trigger_not_in_descriptor"
    no_prompt = "no_prompt"
    no_session = "no_session"

    # failures
    descriptor_unavailable = "descriptor_unavailable"
    transport_error = "transport_error"
    deadline_exceeded = "deadline_exceeded"
    http_error = "http_error"
    malformed_body = "malformed_body"
    contract_mismatch = "contract_mismatch"
    schema_mismatch = "schema_mismatch"


BASELINE_REASONS = frozenset(
    {ClientReason.disabled, ClientReason.not_configured, ClientReason.no_run}
)
"""The client never asked. The stretch before an endpoint is live looks like this."""

BY_DESIGN_REASONS = frozenset(
    {ClientReason.trigger_not_in_descriptor, ClientReason.no_prompt, ClientReason.no_session}
)
"""The experiment was on and the client deliberately made no call."""

FAILURE_REASONS = (
    frozenset(ClientReason) - BASELINE_REASONS - BY_DESIGN_REASONS - {ClientReason.none}
)
"""The client tried. Never baseline, never "nothing to add"."""


class TurnMetric(BaseModel):
    """One turn, as the CI test bed measures it.

    Opened by ``UserPromptSubmit`` and closed by ``Stop``, so a row exists for
    every turn whether or not CI was consulted — which is what makes the
    period before the endpoint goes live a usable baseline rather than a gap.
    ``session_start`` and ``agent_request`` rows are closed at creation: they
    are calls, not turns, and must never be picked up by a later ``Stop``.

    The join keys the server ledger pairs on — ``run_id``, ``session_id``,
    ``trace_id``, ``query_id`` — are all here, so a bad retrieval can be walked
    from this row to the server log line that produced it.
    """

    trace_id: str
    project_id: str
    session_id: str | None = None
    """The raw agent session id, as the board uses it. The wire form is
    ``ses_`` + this; ``services.ci_contract.wire_session_id`` is the one place
    that conversion lives."""
    started_at: datetime
    ended_at: datetime | None = None
    wall_ms: int | None = None

    run_id: str | None = None
    run_kind: RunKind | None = None
    opaque_config_id: str | None = None
    """From the descriptor; recorded, never interpreted. It is the only handle
    the client ever holds on which configuration served it."""
    delivery_source: DeliverySource | None = None
    """``descriptor`` when the server's delivery list ruled this turn, ``override``
    when the staging override stood in for it; ``None`` when no descriptor was
    in hand. Loud on purpose: a consulted row under an override must never be
    mistaken for one the descriptor allowed."""
    trigger: HookTrigger | None = None

    client_reason: ClientReason = ClientReason.disabled
    """Why there is no server decision, or ``none``. Recorded beside the
    server's ``status`` because neither can carry the other: a timed-out call
    and a server answering ``empty`` both inject nothing, and without this
    column an endpoint failing every request reads as a clean baseline."""
    status: BriefingStatus | None = None
    action: HookAction | None = None

    query_id: str | None = None
    briefing_id: str | None = None
    config_fingerprint: str | None = None
    input_checkpoint: str | None = None
    resolved_scope_version: int | None = None

    round_trip_ms: int | None = None
    server_ms: int | None = None
    deadline_breached: bool | None = None
    token_count: int | None = None
    items_count: int | None = None
    cache_status: CacheStatus | None = None
    error_codes: list[str] = Field(default_factory=list)
    """``errors[].code`` from the response, verbatim. The catalog is the server's."""

    rendered_chars: int | None = None
    """Size of ``briefing.rendered_context`` as received, before the cap."""
    injected_chars: int | None = None
    """Payload characters actually put in front of the agent — the body inside
    the frame after the cap, never the frame's own boilerplate."""
    frame_version: str | None = None
    instruction_version: str | None = None
    redaction_level: RedactionLevel | None = None
    snapshot_ref: str | None = None
    snapshot_untracked_excluded: bool | None = None
    """``git stash create`` does not capture untracked files. Recorded rather
    than pretended: a replay from this snapshot is missing them."""

    tokens_in: int | None = None
    tokens_out: int | None = None
    tool_calls: int | None = None
    """Token and tool counts stay ``None`` until they come from real evidence
    (Explainability spans) — hook payloads do not carry them, and a fabricated
    number is worse than a null because it survives into a comparison."""
    origin: str | None = None
    """Who started the turn, ``<by>:<kind>`` (``core.prompt_origin``): ``human:typed`` for a
    prompt a person typed, ``agent:tell``, ``agent:spawn``, ``agent:continuation``… for one
    aisquare delivered. ``None`` on a row from before it was recorded (v43)."""


class MetricsSummary(BaseModel):
    """An aggregate over recorded turns, computed on read.

    The three reason groups are reported separately and never summed into one
    "degraded" figure: a baseline run with the experiment off must not read as
    a run where every call failed, and a run where every call failed must not
    read as one where the server had nothing to say.
    """

    turns: int
    project_id: str | None = None
    consulted: int = 0
    """Rows where the server answered and was understood (``client_reason == none``)."""
    baseline: int = 0
    """Rows where the client never asked: off, unconfigured, no run."""
    skipped: int = 0
    """Rows where the experiment was on and the client chose not to call."""
    failed: int = 0
    """Rows where the client tried and got no usable answer."""
    injected_turns: int = 0
    deadline_breaches: int = 0
    by_delivery_source: dict[str, int] = Field(default_factory=dict)
    by_reason: dict[str, int] = Field(default_factory=dict)
    by_status: dict[str, int] = Field(default_factory=dict)
    by_action: dict[str, int] = Field(default_factory=dict)
    by_trigger: dict[str, int] = Field(default_factory=dict)
    median_wall_ms: int | None = None
    median_round_trip_ms: int | None = None
    """Over consulted rows only. A row that never made a round trip has no
    round trip, and counting its zero makes a 300 ms endpoint read as instant."""
    p95_round_trip_ms: int | None = None
    turns_with_tokens: int = 0
    """How many rows carry token data. Reported so a zero reads as "not
    measured yet" rather than as "no tokens were used"."""


UsageTrigger = Literal["stop", "stop_failure", "session_end"]
"""The hook that recorded a stretch of a session's usage."""


class SessionUsage(BaseModel):
    """What one agent session has spent so far, read off its transcript.

    ``usage`` is ``core.usage.Usage`` as a dict (per-model tokens, tool calls by
    name, tool-result characters, lookups, characters aisquare injected) plus
    ``first_edit`` — the tokens and tool calls before the session's first
    Edit/Write/NotebookEdit. ``state`` is the scan's position in the transcript,
    opaque to every reader but ``services.metrics``.
    """

    session_id: str
    project_id: str
    transcript_path: str | None = None
    state: str = "{}"
    usage: dict[str, Any] = Field(default_factory=dict)
    turns: int = 0
    total_tokens: int = 0
    weighted: float = 0.0
    cost_usd: float = 0.0
    started_at: datetime
    updated_at: datetime
    ended_at: datetime | None = None
    account_slot: int | None = None
    """The account whose folder holds the session's transcript (``claude_account`` slot; 1 is the
    machine's plain ``claude``): the one it began on. One moved to another since keeps it, and
    its turns are counted under the account each ran on (``store.session_runs``). ``None`` for a
    directory no slot names, or before it was read."""
    account_type: str | None = None
    """That account's subscription type (``pro``, ``max``, ``team``, ``api`` …) when the
    session was recorded or first attributed; ``None`` until it could be read."""
    repo_id: str | None = None
    """The repository the session ran in, by working directory (``core.workspace.project_id_for``
    of its root) — whatever ``project_id`` is, which a pinned project overrides. ``None`` for
    a row from before it was recorded: ``project_id`` then stands for it."""
    agent: str | None = None
    """The agent whose session it is (its adapter's id): what the opt-in usage share keeps or
    leaves out (``AgentCapabilities.usage_shared``). ``None`` for a row from before it was
    recorded, which reads as the default agent's: no release before it recorded another's."""


class TurnUsage(BaseModel):
    """One Stop-delimited stretch of a session: what that turn added."""

    id: str
    session_id: str
    project_id: str
    trace_id: str | None = None
    """The ``metric`` row this turn closed, when the prompt hook opened one."""
    seq: int
    trigger: UsageTrigger
    recorded_at: datetime
    usage: dict[str, Any] = Field(default_factory=dict)
    total_tokens: int = 0
    weighted: float = 0.0
    cost_usd: float = 0.0
    scan_ms: float | None = None
    """How long reading the transcript took on the hook's path."""
    source: Literal["hook", "sweep"] | None = None
    """Who read it: a Stop hook (``None`` for a row from before this was recorded), or the
    transcript sweep over sessions no hook watched (``services.usage_stats``)."""


class TokenSummary(BaseModel):
    """``aisquare metrics tokens``: what recorded sessions spent, summed on read."""

    project_id: str | None = None
    session_id: str | None = None
    sessions: int = 0
    turns: int = 0
    requests: int = 0
    input_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    weighted_tokens: float = 0.0
    """Cost-weighted tokens over the PRICED models only (``core.pricing``)."""
    cost_usd: float = 0.0
    """List price over the priced models only."""
    unpriced_models: list[str] = Field(default_factory=list)
    unpriced_tokens: int = 0
    included_models: dict[str, str] = Field(
        default_factory=dict, exclude_if=lambda value: not value
    )
    """Models a plan includes rather than prices (a Kimi-backed slot's), by name: what their
    cost reads (``included in the Kimi plan``). Not priced, and not in ``unpriced_models``.
    Left out of a dump when there is none, with :attr:`included_tokens`: a machine with no
    Kimi slot prints 0.10.3's ``--json metrics tokens``."""
    included_tokens: int = Field(default=0, exclude_if=lambda value: not value)
    models: dict[str, dict[str, Any]] = Field(default_factory=dict)
    tool_calls: int = 0
    tools: dict[str, int] = Field(default_factory=dict)
    tool_result_chars: int = 0
    lookup_calls: int = 0
    injected_chars: int = 0
    sessions_with_edit: int = 0
    median_tokens_before_edit: int | None = None
    median_tool_calls_before_edit: int | None = None
    prices_as_of: str = ""
    prices_source: str = ""
    """The list ``prices_as_of`` dates: the one agent's whose table priced these sessions'
    models, else the default agent's (Claude Code's, as before #113's lane 274-L2)."""
    price_lists: list[dict[str, str]] = Field(default_factory=list)
    """Every agent's price list that priced a model here (``AgentAdapter.price_table``):
    ``agent`` (its label), ``as_of`` and ``source``; a mixed team's has one per agent."""


# --- local usage stats: Settings ▸ Usage & stats, ``aisquare metrics stats`` ------------

UsageRange = Literal["today", "7d", "30d", "lifetime"]
"""The windows the dashboard shows: today, the last 7 or 30 local days (today included), or
everything recorded."""

USAGE_RANGES: tuple[UsageRange, ...] = ("today", "7d", "30d", "lifetime")


class UsageTurnRow(BaseModel):
    """A recorded turn with the account it ran on and the repository its session ran in: what
    the dashboard sums (``store.usage_turn_rows``)."""

    session_id: str
    repo_id: str
    recorded_at: datetime
    usage: dict[str, Any] = Field(default_factory=dict)
    account_slot: int | None = None
    account_type: str | None = None
    agent: str | None = None
    """Its session's agent (``SessionUsage.agent``)."""


class OutcomeTurnRow(BaseModel):
    """A turn as the weekly outcomes report reads it: a ``metric`` row opened at the turn's
    ``UserPromptSubmit`` (or at a Stop hook that kept it going), closed at its ``Stop``
    (``store.outcome_turns``)."""

    session_id: str | None = None
    project_id: str
    started_at: datetime
    ended_at: datetime | None = None
    origin: str | None = None


class OutcomeSessionRow(BaseModel):
    """What the outcomes report knows of one session beside its turns
    (``store.outcome_sessions``): the role it ran as, whether a fleet row ran it and gave it a
    first message, and where its transcript is."""

    session_id: str
    role: str | None = None
    """Its board role (``coder``, ``manager``…), ``None`` for a session on no board."""
    fleet: bool = False
    """A fleet row ran it (``fleet_agent.session_id``)."""
    first_prompt: bool = False
    """Its fleet row was given a first message (``fleet_agent.first_prompt`` is set)."""
    spawned_by: str | None = None
    """Who its fleet row says spawned it: ``user`` (a person: their shell, asq, the phone) or the
    session that asked for it (``fleet_agent.spawned_by``)."""
    transcript_path: str | None = None
    agent: str | None = None
    """The agent that ran it, as its board session or else its usage row recorded it, whose
    transcript reader reads its facts (``AgentTranscript.facts``); ``None`` where neither did
    (a session from before adapters, or a usage row ``unattributed``)."""


class TaskEventRow(BaseModel):
    """A board task's state change, as the outcomes report counts it (``store.task_events``)."""

    created_at: datetime
    kind: str
    project_id: str
    task_id: str | None = None


class TokenCounts(BaseModel):
    """Tokens in the four kinds the API bills."""

    input: int = 0
    cache_write: int = 0
    cache_read: int = 0
    output: int = 0

    def sum(self) -> int:
        return self.input + self.cache_write + self.cache_read + self.output


class DayTokens(TokenCounts):
    """The telemetry contract's ``tokens``: the four kinds and their ``total``."""

    @computed_field  # type: ignore[prop-decorator]
    @property
    def total(self) -> int:
        return self.sum()


class UsageTokens(DayTokens):
    """Tokens summed; ``total`` is the four kinds added — the figure ``aisquare metrics
    tokens`` calls ``total_tokens`` — and ``input_output`` the typed-in and written-back
    part of it, caches left out."""

    @computed_field  # type: ignore[prop-decorator]
    @property
    def input_output(self) -> int:
        return self.input + self.output


class RepoTraits(BaseModel):
    """What a repository looks like from outside, coarsely: no name, path or remote."""

    host: Literal["github", "gitlab", "bitbucket", "other", "none"] = "none"
    language: str | None = None
    """The extension most files have (``python``, ``typescript`` …), ``None`` when unknown."""
    size_bucket: Literal["xs", "s", "m", "l", "xl"] = "xs"
    monorepo: bool = False


class RepoProfile(BaseModel):
    """What the CLI knows about one repository, cached and refreshed at most daily."""

    repo_id: str
    name: str
    root: str
    remote: str | None = None
    """The git remote, normalised (``github.com/org/repo``): no scheme, credentials or ``.git``."""
    traits: RepoTraits = Field(default_factory=RepoTraits)
    files: int = 0
    refreshed_at: datetime


class UsageAccountRow(BaseModel):
    """One Claude Code account's share of a range."""

    slot: int | None
    """``None`` for sessions no registered account's directory holds."""
    label: str
    subscription: str = "unknown"
    tokens: UsageTokens = Field(default_factory=UsageTokens)
    cost_usd: float = 0.0
    sessions: int = 0
    turns: int = 0
    share: float = 0.0
    """Its tokens over the range's."""


class UsageRepoRow(BaseModel):
    """One repository's share of a range."""

    repo_id: str
    name: str
    """Its actual name: the git remote's, else the checkout folder's — never a nickname."""
    tokens: UsageTokens = Field(default_factory=UsageTokens)
    cost_usd: float = 0.0
    sessions: int = 0
    turns: int = 0
    last_active: str | None = None
    """The local date it was last worked in, within the range."""


class UsageModelRow(BaseModel):
    model: str
    tokens: UsageTokens = Field(default_factory=UsageTokens)
    cost_usd: float = 0.0
    priced: bool = True
    share: float = 0.0


class UsageFeatureRow(BaseModel):
    name: str
    count: int


class UsageDay(BaseModel):
    """One LOCAL calendar day."""

    date: str
    """``YYYY-MM-DD``."""
    tokens: UsageTokens = Field(default_factory=UsageTokens)
    cost_usd: float = 0.0
    sessions: int = 0
    turns: int = 0


class UsageAccounts(BaseModel):
    registered: int = 0
    """The Claude Code accounts this machine has (the plain ``claude`` and every slot)."""
    active: int = 0
    """How many of them ran a turn in the range."""
    by_type: dict[str, int] = Field(default_factory=dict)
    """The active ones, by subscription type."""
    top: UsageAccountRow | None = None
    rows: list[UsageAccountRow] = Field(default_factory=list)


class UsageRepos(BaseModel):
    active: int = 0
    top: UsageRepoRow | None = None
    rows: list[UsageRepoRow] = Field(default_factory=list)
    """The ten with the most tokens."""


class UsageStats(BaseModel):
    """``aisquare metrics stats``, and the Usage & stats page: what this machine's Claude
    Code sessions spent in a range, summed on read from what the hooks and the sweep recorded.
    Days are LOCAL days (``tz_offset_minutes`` is today's offset)."""

    range: UsageRange
    since: str | None = None
    """The first local date counted: the range's start, or the first recorded day for
    ``lifetime``; ``None`` when nothing is recorded."""
    until: str
    """The last local date counted: today, or for ``lifetime`` the date of a later turn there is
    (a clock that was ahead): everything recorded is in it."""
    recorded_turns: int = 0
    """Turns recorded in all, whatever the range: it tells a range with nothing in it from a
    machine with nothing recorded."""
    tz_offset_minutes: int = 0
    tokens: UsageTokens = Field(default_factory=UsageTokens)
    cost_usd: float = 0.0
    """List price over the priced models only (``core.pricing``)."""
    unpriced_models: list[str] = Field(default_factory=list)
    sessions: int = 0
    """Distinct sessions that ran a turn in the range."""
    turns: int = 0
    active_days: int = 0
    days: list[UsageDay] = Field(default_factory=list)
    """Every local day of the range, oldest first, quiet ones with zeros; for ``lifetime``,
    from the first recorded day."""
    busiest_days: list[UsageDay] = Field(default_factory=list)
    """The five days with the most tokens."""
    by_weekday: list[int] = Field(default_factory=lambda: [0] * 7)
    """Turns by weekday, Monday first."""
    by_hour: list[int] = Field(default_factory=lambda: [0] * 24)
    """Turns by hour of the local day."""
    accounts: UsageAccounts = Field(default_factory=UsageAccounts)
    repos: UsageRepos = Field(default_factory=UsageRepos)
    models: list[UsageModelRow] = Field(default_factory=list)
    features: list[UsageFeatureRow] = Field(default_factory=list)
    """The features used most, by command path or TUI view; never arguments."""
    prices_as_of: str = ""
    """The date of the price list that priced the most of :attr:`cost_usd` (the first of
    :attr:`price_lists` on a tie): the one agent's whose table priced everything, else Claude
    Code's (``core.pricing``) when none priced a thing. Each list's own is in
    :attr:`price_lists`."""
    price_lists: list[dict[str, str]] = Field(default_factory=list)
    """Every agent's price list that priced a model here, in adapter order: ``agent`` (its
    label), ``as_of`` and ``source``, as ``TokenSummary.price_lists``; a mixed team's has one
    per agent."""
    compressed_sessions: dict[str, int] = Field(default_factory=dict)
    """Sessions counted in no figure here because their agent keeps them compressed, by the
    agent's label (``usage_stats.compressed_sessions``): ``metrics stats`` fills it in."""


class DayRepo(BaseModel):
    repo_id: str
    """The local id; the sharing path replaces it with a salted hash and drops the rest."""
    key: str
    """What that hash is taken of: the normalised git remote, else the repo root path."""
    tokens_total: int = 0
    sessions: int = 0
    turns: int = 0
    traits: RepoTraits = Field(default_factory=RepoTraits)


class DayAccounts(BaseModel):
    active: int = 0
    registered: int = 0
    by_type: dict[str, int] = Field(default_factory=dict)
    top_account_share: float = 0.0


class FleetDay(BaseModel):
    """What the fleet did on one local day, by role: counts only."""

    agents_spawned: dict[str, int] = Field(default_factory=dict)
    """Agents started that day by role; a role that is not one of the built-in ones is ``other``."""
    tasks_done: int = 0


class OutcomeRepo(BaseModel):
    """One repository's week in ``aisquare outcomes``, by its real name."""

    name: str
    """The remote's repository name, else the folder's; never a project's nickname."""
    key: str
    """What identifies it: its normalised remote, else its root."""
    github: str | None = None
    """``owner/name`` when it is on GitHub: what ``gh`` is asked about."""
    prs_merged: int | None = None
    """``None``: not asked (no ``gh``, or not a GitHub repository)."""
    prs_opened: int | None = None
    commits: int = 0
    lines_added: int = 0
    lines_deleted: int = 0
    tasks_done: int = 0
    tasks_reopened: int = 0


class OutcomeTotals(BaseModel):
    """What the agents achieved in the week: pull requests, commits, board tasks."""

    prs_merged: int | None = None
    """``None`` when no repository's pull requests could be counted (``prs_note`` says why)."""
    prs_opened: int | None = None
    prs_note: str | None = None
    """Why pull requests were not counted, or not everywhere: ``gh`` missing, failing, …"""
    commits: int = 0
    lines_added: int = 0
    lines_deleted: int = 0
    tasks_done: int = 0
    tasks_reopened: int = 0
    repos: list[OutcomeRepo] = Field(default_factory=list)


class OutcomeEffort(BaseModel):
    """What the week took."""

    agent_hours: float = 0.0
    timed_turns: int = 0
    """Turns whose end is known, which ``agent_hours`` sums."""
    untimed_turns: int = 0
    """Turns with no end recorded (no Stop, no later prompt): not in ``agent_hours``."""
    sessions: int = 0
    turns: int = 0
    tool_calls: int = 0
    files_edited: int = 0
    tokens: UsageTokens = Field(default_factory=UsageTokens)
    cost_usd: float = 0.0
    cost_per_merged_pr: float | None = None
    cost_per_done_task: float | None = None
    included: dict[str, int] = Field(default_factory=dict, exclude_if=lambda value: not value)
    """Tokens a plan includes rather than prices (a Kimi-backed slot's models), by what their
    cost reads (``included in the Kimi plan``): in ``tokens``, never in ``cost_usd``. Left out
    of a dump when there are none: a machine with no Kimi slot prints 0.10.3's ``--json
    outcomes``."""
    unpriced: dict[str, int] = Field(default_factory=dict, exclude_if=lambda value: not value)
    """Tokens on models no list prices and no plan includes, by model: in ``tokens``, never in
    ``cost_usd``, and said by name (``pricing.unpriced_name``) so a week on a model newer than
    rlx's price list never reads as a cost of $0. Left out of a dump when there are none."""


class OutcomeDirection(BaseModel):
    """Who steered the week: the turns a person started against those an agent did, the work
    each human prompt bought, the interventions and how sessions were run."""

    turns: int = 0
    human_turns: int = 0
    agent_turns: int = 0
    human_share: float | None = None
    """``human_turns / turns``, ``None`` with no turn."""
    by_origin: dict[str, int] = Field(default_factory=dict)
    """Turns by ``by:kind`` (``core.prompt_origin``)."""
    inferred_turns: int = 0
    """Of ``turns``, those whose origin was not recorded and was inferred."""
    agent_minutes_per_human_prompt: float | None = None
    tool_calls_per_human_prompt: float | None = None
    interrupts: int = 0
    denied_permissions: int = 0
    sessions: int = 0
    """Sessions with a turn in the week: the ones a mode is given."""
    directive: int = 0
    guided: int = 0
    collaborative: int = 0


class OutcomeDelta(BaseModel):
    """A headline figure against the week before."""

    name: str
    this_week: float | None = None
    last_week: float | None = None
    change: float | None = None
    """``this_week - last_week``; ``None`` when either is unknown."""
    change_pct: float | None = None
    """``change / last_week``; ``None`` when last week's is zero or unknown."""


class WeeklyOutcomes(BaseModel):
    """``aisquare outcomes``: one ISO week, local time (``services.outcomes``)."""

    week: str
    """``2026-W44``."""
    since: datetime
    until: datetime
    """The week's end, or now for the week in progress."""
    in_progress: bool = False
    tz_offset_minutes: int = 0
    empty: bool = False
    """Nothing recorded in the week: no turn, no usage, no task moved."""
    compared_with: str = ""
    compared_since: datetime | None = None
    compared_until: datetime | None = None
    """The week before, to the same point when this one is in progress."""
    outcomes: OutcomeTotals = Field(default_factory=OutcomeTotals)
    effort: OutcomeEffort = Field(default_factory=OutcomeEffort)
    direction: OutcomeDirection = Field(default_factory=OutcomeDirection)
    vs_last_week: list[OutcomeDelta] = Field(default_factory=list)
    prices_as_of: str = ""


class DailyRollup(BaseModel):
    """One local day, shaped as the telemetry contract's ``days[]`` entry (docs/usage-telemetry.md)
    before hashing: the sharing task builds its batches from these."""

    date: str
    tz_offset_minutes: int
    active: bool = True
    tokens: DayTokens = Field(default_factory=DayTokens)
    cost_usd_list: float = 0.0
    sessions: int = 0
    turns: int = 0
    models: dict[str, TokenCounts] = Field(default_factory=dict)
    accounts: DayAccounts = Field(default_factory=DayAccounts)
    repos_active: int = 0
    repos: list[DayRepo] = Field(default_factory=list)
    """The 25 with the most tokens that day."""
    features: dict[str, int] = Field(default_factory=dict)
    fleet: FleetDay = Field(default_factory=FleetDay)


TaskStatus = Literal["todo", "doing", "review", "blocked", "done", "dropped"]
"""Lifecycle of a shared team task: todo → doing → review → done (or parked)."""

CLOSED_STATUSES: frozenset[TaskStatus] = frozenset({"done", "dropped"})
"""The statuses after which a task needs nobody: a need it satisfies, a claim it
cannot carry, a fleet assignment that is over. One constant because the pair was
spelled out in five places (the store's readiness rule and its claim clearing,
the fleet's spawn refusal, the briefing, the board's archive split), and a sixth
status would have had to find them all."""

CLAIM_KEEPING_STATUSES: frozenset[TaskStatus] = frozenset({"doing", "review", "blocked"})
"""The statuses in which a task keeps its ``claimed_by``: the one being worked,
the one with a verifier (its author is who rework goes back to), the one parked
with a reason. ``set_task_status`` clears the claim for :data:`CLOSED_STATUSES`
alone. Only ``doing`` carries a LEASE — the ``claim_expires_at`` that
``renew_leases`` extends and ``claim_task`` reclaims when it lapses; the other
two hold their claim indefinitely (review of #203)."""


class TeamSession(BaseModel):
    """One live agent session on the orchestrator (id = the agent's session id)."""

    id: str
    agent: str | None = None
    native_session_id: str | None = None
    project_id: str
    role: str = "unassigned"
    label: str | None = None
    focus: str | None = None
    """What this session says it is working on right now."""
    started_at: datetime
    last_seen_at: datetime
    ended_at: datetime | None = None
    cursor: int = 0
    """Highest team-event ``seq`` already shown to this session (delta position)."""
    state: str = "working"
    """Live activity: working (mid-turn), waiting (wants input), attention, or limited
    (its turn ended on a usage limit — #146)."""
    limit_resets_at: datetime | None = None
    """When the limit that stopped it lifts, as the error named it; meaningful while
    ``state`` is ``limited``, and ``None`` when the message named no time."""
    transcript_path: str | None = None
    """The session's Claude Code transcript (JSONL), from hook payloads."""
    account: str | None = None
    """The agent config dir this session runs under (parallel-account installs)."""
    model: str | None = None
    """The model id the session reported at start (optional in hook payloads)."""
    effort: str | None = None
    """The effort level the session reported at start (optional in hook payloads)."""
    persona: str | None = None
    """The persona the session was launched as (``AISQUARE_PERSONA``), recorded at start —
    what was ASKED, even when it could not be loaded (docs/plans/spawn-personas.md §3.7)."""
    prompted_at: datetime | None = None
    """When its last prompt started a turn (``UserPromptSubmit``), however the prompt came:
    typed, on the command line, or from another session's inbox. ``None`` before the first,
    and on rows from before schema 36. What a typed delivery's acknowledgement asks
    (``services.delivery``)."""


PROJECT_BOARD = "@project"
"""The owner of what is on the board every manager of a project shares (``manager`` of a task or
an event), where a manager's name stands for its own. No agent can have this label."""

BOSSMAN = "bossman"
"""The role, and the label, of the one agent who talks to all of a project's managers for the
person (``services.bossman``). What a person sees it called is ``core.role_names``'s to say."""


class ManagerBoard(BaseModel):
    """One manager of a project that has, or had, several: its board, by its name (MM1).

    A project whose only manager never had another has none of these: a row for it is written
    when the second is added (``store.open_manager_boards``). All are equal: the order they
    were added in says nothing."""

    project_id: str
    name: str
    """What it is called: its label, and the ``manager`` of its tasks, agents and events."""
    board_id: str
    """The team board its agents read: the project's, or a hub's."""
    work: str | None = None
    """What it works on, in one line: what a screen shows of it."""
    brief: str | None = None
    """All it was told when it was added, in as many words as that took."""
    added_by: str | None = None
    """``"user"``, or the session (a manager told to) that added it."""
    added_at: datetime
    split_from: str | None = None
    """The manager it was split off, by name."""
    split_session: str | None = None
    """The conversation it was split off, which its brief links to (a board session's id)."""
    split_end: int | None = None
    """Where that conversation ended at the split: a place in its transcript, in bytes."""
    wrapping_since: datetime | None = None
    """When a person told it to wrap up: to finish what it has, after which rlx stops its
    agents, closes its board and quits it. ``None`` for any other, and once it has."""
    wrapping_waits: str | None = None
    """What it waits for before rlx ends it, as the last look found (``services.wrap_up``): a
    few words that follow "waits for" (``your answer``, ``coder-2``, ``#14``), the person's own
    answer before all else. ``None`` when nothing holds it, or it does not wrap up. Kept for a
    screen that reads the board alone; a list of agents asks anew
    (``FleetAgentStatus.wrapping``)."""
    closed_at: datetime | None = None
    """When its board was closed: nothing was left on it and a person had stopped it."""


class TeamTask(BaseModel):
    """A shared task on the orchestrator, idempotent on ``(project_id, key)``."""

    id: str
    project_id: str
    number: int | None = None
    """The task's number on its board (``#12``): 1, 2, … in the order tasks were added to
    the project, given by the store at insert and never reused. ``None`` on a task that
    has not been stored yet, and on one a build from before numbers inserted until the
    store is next opened, which numbers it after the board's highest. An id for people to
    say, not an order of work."""
    key: str
    """Idempotency key: re-adding the same key returns the existing task."""
    title: str
    detail: str | None = None
    status: TaskStatus = "todo"
    role: str | None = None
    """Suggested owner role (planner/coder/runner/...), advisory only."""
    needs: list[str] = Field(default_factory=list)
    """Task ids this one depends on; ``task next`` only hands out ready tasks."""
    claimed_by: str | None = None
    claim_expires_at: datetime | None = None
    """Claim lease; an expired lease makes the task claimable again."""
    created_by: str | None = None
    created_at: datetime
    updated_at: datetime
    manager: str | None = Field(default=None, exclude_if=_is_none)
    """Whose board it is on, in a project with several managers: a manager's name, or
    :data:`PROJECT_BOARD`. ``None``: the project has one manager, or nothing says whose it is
    (``services.managers``). Left out of its JSON then, as on an event and an agent."""


class TeamEvent(BaseModel):
    """One update on the team pipe: who did what, addressed to whom.

    ``seq`` is the gapless stream cursor (SQLite rowid); deltas are "events with
    ``seq`` past my cursor, authored by others". Events render as
    :class:`DataEnvelope` payloads so the team stream stays pipe-shaped.
    """

    seq: int = 0
    id: str
    project_id: str
    session_id: str | None = None
    kind: str = "note"
    text: str
    task_id: str | None = None
    to_role: str | None = None
    created_at: datetime
    actor: str | None = None
    """Who caused it, when not the author (P1 WS-2, #279): a session id, ``user`` (asq or
    a shell with no session), ``usage-limit`` or ``auto-stop``. ``None``: the author's own
    act, or unknown."""
    meta: dict[str, object] | None = None
    """Its details, by kind: ``agent_exited`` carries ``status``, ``force``, ``released``
    and ``why``."""
    manager: str | None = Field(default=None, exclude_if=_is_none)
    """Whose board it is on (:attr:`TeamTask.manager`): only the managers it is for, and their
    agents, read it."""

    def as_envelope(self) -> DataEnvelope:
        """This event as a capture-pipe envelope (``kind`` namespaced ``team.*``).

        ``signal`` events additionally carry structured ``name``/``value``/
        ``prev``/``set_by`` payload fields (#23) so consumers key on fields,
        never on free text — decoded from the event's own anchored text
        format, which token validation at set time makes unambiguous.
        """
        payload: dict[str, object | None] = {
            "seq": self.seq,
            "id": self.id,
            "project_id": self.project_id,
            "session_id": self.session_id,
            "text": self.text,
            "task_id": self.task_id,
            "to_role": self.to_role,
            "actor": self.actor,
            "meta": self.meta,
        }
        if self.manager is not None:
            payload["manager"] = self.manager
        if self.kind == "signal":
            decoded = _SIGNAL_TEXT.match(self.text)
            if decoded:
                payload.update(
                    {
                        "name": decoded.group(1),
                        "value": decoded.group(2),
                        "prev": decoded.group(3),
                        "set_by": self.session_id,
                    }
                )
        return DataEnvelope(
            kind=f"team.{self.kind}",
            scope="project",
            payload=payload,
            source=self.session_id or "cli",
            ts=self.created_at,
        )


EvidenceVerdict = Literal["pass", "fail"]
"""What a recorded check found (``asq brief evidence --verdict``)."""

EvidenceKind = Literal["manual", "report"]
"""What backs a check. ``manual``: an artifact, such as a screenshot, that only the
validator can judge, and labelled so everywhere. ``report``: a saved command report
(``asq exec``), checked against the source it ran on; recorded by a later build."""

RequirementState = Literal["pass", "fail", "stale", "missing", "blocked", "unlinked"]
"""Where one requirement, or one linked task's part of it, stands (``asq brief show``)."""


class RequirementVersion(BaseModel):
    """A requirement as it read before a correction superseded it: kept, never rewritten."""

    revision: int
    text: str
    check: str | None = None
    superseded_at: datetime
    superseded_by: str | None = None
    """The session (``--as``) whose correction superseded it."""


class BriefRequirement(BaseModel):
    """One numbered requirement of a brief. ``id`` (``R1``, ``R2``, …) is stable for the
    brief's life; ``revision`` counts the corrections that changed what it asks, and a
    check recorded against an older revision is stale."""

    id: str
    text: str = Field(min_length=1, max_length=2000)
    check: str | None = Field(default=None, max_length=2000)
    """The expected check, as the brief's author wrote it: what proves this one."""
    revision: int = 1
    task_ids: list[str] = Field(default_factory=list)
    """The board tasks linked to it, each of which proves its own contribution."""
    history: list[RequirementVersion] = Field(default_factory=list)


class BriefEvidence(BaseModel):
    """One recorded check of one requirement by one linked task. Appended, never edited."""

    id: str
    requirement_id: str
    requirement_revision: int
    """The requirement's revision when this was recorded: a correction makes it stale."""
    task_id: str
    verdict: EvidenceVerdict
    kind: EvidenceKind = "manual"
    finding: bool = False
    """Recorded by ``asq brief finding``: a failure someone found, not a check run."""
    summary: str = Field(min_length=1, max_length=4000)
    artifact: str | None = None
    """The kept copy of the artifact, for ``manual`` evidence: under the store's home
    (``briefs/<project>/<brief>/``), owner-only. What the check is judged against."""
    artifact_source: str | None = None
    """Where the artifact was when it was recorded. Provenance only: the original may
    go, and the check stands on its copy."""
    artifact_sha256: str | None = None
    report_id: str | None = None
    """The command report behind ``report`` evidence."""
    report_sha256: str | None = None
    """That report's digest when recorded: a report changed since no longer backs it."""
    source_root: str | None = None
    """The checkout the check ran in, for ``report`` evidence."""
    source_fingerprint: str | None = None
    """That checkout's source identity when the check ran, for ``report`` evidence."""
    recorded_at: datetime
    session_id: str | None = None


class BriefCorrection(BaseModel):
    """One write that changed what a brief asks: what changed, and what it made stale."""

    revision: int
    """The brief revision this correction produced."""
    changes: list[str]
    stale: list[str] = Field(default_factory=list)
    """The requirement ids whose recorded checks it made stale."""
    at: datetime
    session_id: str | None = None


class WorkBrief(BaseModel):
    """One user request as numbered requirements, linked to ordinary board tasks.

    ``revision`` counts every write, which is how two writers never overwrite each other
    (the store compares it). ``number`` is its number on its board (``B1``), given by the
    store at insert, and not part of the stored document.
    """

    id: str
    project_id: str
    number: int | None = None
    title: str = Field(min_length=1, max_length=500)
    revision: int = 1
    requirements: list[BriefRequirement] = Field(min_length=1, max_length=64)
    assumptions: list[str] = Field(default_factory=list)
    boundaries: list[str] = Field(default_factory=list)
    evidence: list[BriefEvidence] = Field(default_factory=list, max_length=1024)
    corrections: list[BriefCorrection] = Field(default_factory=list)
    created_by: str | None = None
    created_at: datetime
    updated_at: datetime

    @property
    def label(self) -> str:
        """``B1`` once stored; the id before."""
        return f"B{self.number}" if self.number is not None else self.id


class TaskProof(BaseModel):
    """One live linked task's part of a requirement: its latest check, and what it is worth."""

    task_id: str
    task_number: int | None = None
    task_status: TaskStatus
    state: RequirementState
    reason: str
    evidence_id: str | None = None
    kind: EvidenceKind | None = None
    command: str | None = None
    """The command whose report backs this check, as run: shown beside the requirement's
    expected check, so a report of ``true`` cannot pass for ``pytest`` unseen."""


class RequirementStatus(BaseModel):
    """Where a requirement stands: the worst of its live linked tasks' proofs."""

    id: str
    state: RequirementState
    reason: str
    manual: bool = False
    """A pass here rests on manual evidence, which only the validator can judge."""
    tasks: list[TaskProof] = Field(default_factory=list)


class BriefView(BaseModel):
    """A brief with each requirement's standing, as ``asq brief show`` reads it."""

    brief: WorkBrief
    requirements: list[RequirementStatus]


class BriefCheck(BriefView):
    """``asq brief check``: every pass checked against the source now."""

    complete: bool
    """Every requirement is a pass: what makes ``brief check`` exit 0."""
    source_root: str | None = None
    """The one checkout every pass was compared with (``--source-root``), if any."""


class OnboardReport(BaseModel):
    """Outcome of ``project onboard``: the facts it seeded."""

    seeded: list[ContextEntry] = Field(default_factory=list)
    markers_read: bool = True
    """``False`` for a plain run on a project already onboarded: the markers were not
    read, so "no new facts" would be a claim nobody checked. ``--refresh`` reads them."""
    restored: bool = False
    """``True`` when this run added a forgotten project again: the facts forget kept,
    hidden, are back. Such a run reads the markers, as a first one does."""
    warning: str | None = None
    """``project_service.home_warning()`` when this onboarding made the aisquare home a
    project (D5), said once; else ``None``."""
    code_index: str | None = None
    """The symbol index's line (#285): what this onboard (or ``init``) started, or why
    not. ``None`` with ``[code] enabled = false``."""


class ProjectForgetReport(BaseModel):
    """Outcome of ``project forget``: what went, and where the active project landed.

    ``removed`` is per-table row counts and is empty unless ``purged`` — a plain
    forget tombstones the registration and deletes nothing else.
    """

    project: ProjectInfo
    purged: bool = False
    removed: dict[str, int] = Field(default_factory=dict)
    data_dir_removed: bool = False
    active: ProjectInfo | None = None
    """The project pinned AFTER the forget. Always ``None`` since #271: a forget clears a
    pin that named the project and never moves one, so the active project follows the
    working directory, or the pin it left alone. Kept for ``--json`` readers."""
    active_changed: bool = False
    """Whether the pin named the forgotten project, so it was cleared (:attr:`unpinned`)."""
    unpinned: ProjectInfo | None = None
    """The project whose pin the forget cleared, else ``None``: there was no pin, or it
    named another project, and nothing was written (#271)."""
    pin_error: str | None = None
    """Why the pin could not be cleared after the forget, when it could not — the
    forget itself is complete; the active project follows the working directory
    until ``project switch`` succeeds."""
    keys_still_live: list[PendingRevocation] = Field(default_factory=list)
    """Keys the CLI minted for the purged project that could not be revoked yet
    (#142): still live on the server, and still owed — ``use``, ``doctor --live``
    and ``logout`` try again. Empty unless ``purged``."""


PruneReason = Literal["missing", "worktree", "captured"]
"""Why ``project prune`` selected a registration: its root is gone from disk, its
root is a linked git worktree of another registered project, or it is a stale
capture — a directory a session merely ran in, with no context entries (#139)."""


class PruneCandidate(BaseModel):
    """One registration ``project prune`` would drop, and why."""

    project: ProjectInfo
    reason: PruneReason
    principal: ProjectInfo | None = None
    """For a ``worktree`` candidate, the registered project it is a worktree of."""
    live_agents: int = 0
    """Live fleet agents on the registration. Non-zero means prune keeps it."""
    read_by: list[ProjectInfo] = Field(default_factory=list)
    """The other projects whose fleet agents read this registration's board, as a hub's
    (``project forget`` refuses it too), every one. Any means prune keeps it."""

    @property
    def held(self) -> bool:
        """Whether prune keeps it: live agents of its own, or another project's on its board."""
        return bool(self.live_agents) or bool(self.read_by)


class ProjectPruneReport(BaseModel):
    """Outcome of ``project prune``: the plan, and what was actually dropped."""

    candidates: list[PruneCandidate] = Field(default_factory=list)
    """The plan's candidates. After a run, each one it found a candidate still is as the run
    read it: its reason now (a worktree whose tree went is ``missing``) and what holds it.
    Each other one, no longer a candidate (:attr:`changed`, :attr:`forgotten`) or gone since
    the plan, is the plan's with no hold: the run did not read its hold again, and nothing
    held it (review of #259, round 40, 5/6)."""
    dropped: list[str] = Field(default_factory=list)
    """Ids dropped. Empty on a dry run."""
    kept: list[PruneCandidate] = Field(default_factory=list)
    """Candidates NOT dropped because fleet agents hold them (:attr:`PruneCandidate.held`)."""
    changed: list[str] = Field(default_factory=list)
    """Ids NOT dropped because why each was a candidate no longer held when the run re-read
    it: added on purpose or given an entry since the plan, a root back on disk. Empty on a
    dry run."""
    forgotten: list[str] = Field(default_factory=list)
    """Ids the run found forgotten elsewhere since the plan, and left as it found them: not
    dropped, and not kept either (review of #259, round 39, 4/9). A ``--purge`` run purges
    one a candidate still is, and lists the others; a plain run passes over, and lists,
    each. A candidate in none of :attr:`dropped`, :attr:`kept`, :attr:`changed` and this is
    gone: purged since the plan (round 41, 6/6). Empty on a dry run."""
    root_gone: list[str] = Field(default_factory=list)
    """Of :attr:`changed`, the worktrees whose tree went since the plan: none now, they are
    kept by a run not asked for missing roots, and ``prune --missing`` drops them (review of
    #259, round 39, 5/9). Empty on a dry run."""
    dry_run: bool = True
    purged: bool = False
    active: ProjectInfo | None = None
    """As for ``ProjectForgetReport``: always ``None`` since #271."""
    active_changed: bool = False
    """Whether the pin named a project the sweep dropped, so it was cleared."""
    unpinned: ProjectInfo | None = None
    """The dropped project whose pin the sweep cleared, else ``None`` (#271)."""
    pin_error: str | None = None
    """Why the pin could not be cleared after the sweep, when it could not — the
    registrations are dropped (and purged) regardless."""
    keys_still_live: list[PendingRevocation] = Field(default_factory=list)
    """As for ``ProjectForgetReport``: minted keys of purged projects still live."""


class AgentConnection(BaseModel):
    """Outcome of ``agents connect``: hook install + context ingested."""

    name: str
    hooks_installed: bool = False
    imported: int = 0
    readiness: str = "configured"
    detail: str = ""
    hooks_off: Path | None = None
    """The settings file the hooks went into, when it switches every hook off
    (``"disableAllHooks": true``): they are installed, and Claude Code runs none of them
    until that key goes. ``agents connect`` leaves the key alone. ``None`` otherwise."""


EndedBy = Literal["stopped", "died"]
"""How a fleet agent's row ended (``FleetAgent.ended_by``, #38): ``stopped`` on aisquare's
word — ``fleet stop``, Stop all, ``shutdown``, a hand-over's old row, ``fleet pause`` — or
``died``, a death a read or ``reap`` recorded that nobody asked for. A pause is told apart by
``FleetAgent.paused_at``, never by a value here: 0.9.1 reads every row with these two."""
FleetAgentState = Literal[
    "working", "waiting", "attention", "limited", "exited", "lost", "paused", "unknown"
]
"""What a fleet agent is doing, DERIVED at read time and never stored: a fresh
``TeamSession`` row wins (working / waiting / attention); otherwise the tmux
pane's facts (exited with a status, or lost when the pane is gone); ``paused`` for the
newest row of its label that ``fleet pause`` ended (``FleetAgent.paused_at``); ``unknown``
when neither source can answer."""

FirstPromptState = Literal["pending", "acked", "unsent"]
"""Where a fleet agent's first message stands (:attr:`FleetAgent.first_prompt`)."""


class ProjectGroup(BaseModel):
    """A named, collapsible container of projects — a management layer only (#140).

    A group shares NOTHING: context entries, prompt history, snapshots, boards
    and explainability settings stay per project, and no other table carries a
    group id. Deleting a group ungroups its members and deletes no project.
    """

    id: str
    name: str
    position: int = 0
    """Manual order among the top-level groups."""
    pinned_at: datetime | None = None
    collapsed: bool = False
    created_at: datetime


class ProjectExplainability(BaseModel):
    """A project's own explainability key (#141): WHICH deployment it is for, and where it is.

    The key VALUE never sits in the store — ``context.db`` is mode 644 on a
    typical machine — only its path (a mode-600 file under the project's data
    directory). ``target`` pins the deployment: a key attached for ``stg`` is
    never handed to a ``prod`` gateway, the same rule the machine key file
    follows (``tests/test_key_never_crosses_deployments.py``).
    """

    project_id: str
    target: str
    key_path: Path
    set_at: datetime
    set_by: str | None = None
    """Who attached it — the signed-in email when there is one, else the OS user."""
    api_url: str | None = None
    """The API of the project's destination (#142) when the key was attached for THAT
    deployment, minted or by hand; ``None`` for a key bound to one of the machine's
    targets. The name alone cannot say which: the destination's ``stg`` is the staging
    deployment, while on the machine ``init --explainability`` writes the machine's
    ``stg`` is the top-level prod gateway. So a key attached for a destination's
    deployment answers only while a destination names that deployment, never for the
    machine's target of the same name (review of #203)."""


class TraceDestination(BaseModel):
    """Where a project's traces land (#142): a workspace and a studio, chosen while signed in.

    Recorded per project from the API the sign-in session belongs to, so the
    CLI never handles a key to know WHERE traces go. ``environment`` is the
    deployment the API host maps to (``prod``, ``stg``, ``dev`` — or the host
    itself when the mapping does not know it) and doubles as the explainability
    TARGET name: the gateway and proxy of that deployment apply to this project
    without anyone typing a URL. ``key_uid`` is set only when the CLI minted an
    ingest key for this destination — the derived credential ``logout`` clears;
    a key attached by hand (#141) is the operator's and is left alone.
    """

    project_id: str
    api_url: str
    environment: str
    workspace_id: int
    workspace_uid: str | None = None
    workspace_name: str
    studio_id: int | None = None
    studio_uid: str | None = None
    studio_name: str | None = None
    key_uid: str | None = None
    set_at: datetime
    set_by: str | None = None
    """Who chose it — the signed-in email."""

    @property
    def label(self) -> str:
        """``workspace / studio`` as every surface prints it."""
        if self.studio_name:
            return f"{self.workspace_name} / {self.studio_name}"
        return self.workspace_name


UNKNOWN_KEY_UID = "minted"
"""``TraceDestination.key_uid`` for a minted key whose uid never arrived (#142).

The key exists and the project's file holds it, so the row still says minted;
but there is no uid to revoke it by, so detaching it owes nothing — it is found
in the dashboard's key list by its name, ``aisquare-cli <host> <project>``.
"""


class PendingRevocation(BaseModel):
    """A key the CLI minted, taken off its project and not yet revoked on the server (#142).

    Written in the transaction that detaches the key from its project — a move
    into another workspace, ``use --clear``, ``key set`` or ``key clear`` over
    it, a new mint, a purge, a sign-out — and deleted only once the server has
    confirmed the revocation (a 2xx, or a 404 for a key it no longer has). In
    between it is this machine's one record that the key exists: a revoke that
    could not be made (signed out, signed in to another host, offline, refused)
    leaves it here for ``explainability use``, ``doctor`` and ``logout`` to try
    again and report. It names no project row, so a purge does not take it along.
    """

    key_uid: str
    api_url: str
    """The API the key was minted on — the only one a revoke of it can go to."""
    workspace_id: int
    workspace_name: str
    project_id: str
    project_name: str
    detached_at: datetime
    last_error: str | None = None
    """Why the last attempt did not revoke it; ``None`` until one was made."""


OWN_PROVIDER = "anthropic"
"""What :attr:`LaunchSpec.provider` records for a session on its agent's own provider
(``services.account_provider.OWN_KEY``): the default, which an agent's JSON leaves out
(:meth:`FleetAgent._spec_as_shown`)."""


class LaunchSpec(BaseModel):
    """What an agent was launched WITH, recorded at spawn and replayed by a restart (#144).

    A restart that re-read today's config would silently change what "the same
    agent" means: a role's permission mode edited between runs, a binary
    rebound, an extra argument added. The spec is the resolved answer at spawn
    time — binary, permission mode, the arguments after the role's own, the
    account slot, the worktree choice — so ``fleet restart`` and ``fleet
    switch`` start the agent the way it was started, and only the things a
    restart is FOR (the account, on a switch; a fresh session, on ``--fresh``)
    change. ``command`` is the whole window argv as spawned, for the record.
    """

    binary: str
    permission_mode: str | None = None
    """The ``--permission-mode`` passed; ``None`` or ``""`` means no flag was passed —
    and a replay passes none, whatever the role's config says today."""
    extra_args: list[str] = Field(default_factory=list)
    """The role's ``extra_args`` followed by the caller's, as they went after the flags,
    less the ones that chose a session (``--session-id``, ``--resume``, ``--continue``):
    those are per launch, like a restart's own ``--resume``."""
    account_slot: int | None = None
    account_pinned: bool = False
    """The account was NAMED for the agent — ``--account``, or the Spawn dialog's choice — not
    picked: ``[accounts] before_limit`` leaves it there (F2 of #400). A replay keeps it, a
    switch included; ``False`` on a spec recorded before it."""
    provider: str | None = None
    """The model provider its session runs on, as the spawn found it
    (``services.account_provider.recorded``): ``kimi`` on a Kimi Code-backed slot; the provider
    with its route on an Amazon Ergo slot, ``ergo@<region>/<profile>`` (``ergo@us-west-2/global``:
    a re-key that moves the slot leaves its sessions on the route that wrote them);
    ``anthropic`` on a Claude Code account of Anthropic's. A move between providers, or between
    two routes of one, is judged from it (``account_provider.crosses``), so a session whose slot
    was removed or moved since still reads as what wrote it (``claude_provider.provider_named``
    reads the name back). ``None`` for an agent no provider backs, and on a spec recorded
    before it, whose slot answers."""
    worktree: bool = False
    command: list[str] = Field(default_factory=list)
    recorded_by: str | None = None
    """The aisquare version that recorded the spec; ``None`` on one recorded before 0.8.0,
    whose reviewer may hold that release's built-in ``--restricted``, which nobody chose
    and a replay replaces (``services.fleet``)."""
    hub: str | None = None
    """The ``AISQUARE_TEAM_HUB`` its window was given: the hub's absolute path, ``""`` for none
    (``core.orchestrator.window_team_hub``). A restart or switch gives the replacement's
    window the same, whoever runs it (``services.fleet._board_and_hub``). ``None`` on a spec
    recorded before 0.8.1 kept it."""
    remote_control: bool = False
    """Whether it was spawned with Claude Code's Remote Control asked for (#289): the
    spawn's ``--remote-control``/``--no-remote-control``, else the role's
    ``[fleet.roles.<role>] remote_control``. A restart and a switch replay it; ``False`` on a
    spec recorded before it existed."""
    model: str | None = None
    """The ``--model`` the spawn added beside the arguments: the owner's last pick
    (``services.model_memory``), the Spawn dialog's field, or on a replay what the agent ran
    by then. ``None`` when it added none: nothing chosen (the account's default), a model
    already in the arguments, another binary. A spec recorded by 0.9.0 holds the role
    ladder's rung (#129 b), which a replay still starts unless the agent ran another."""
    effort: str | None = None
    """The ``--effort`` added beside the arguments, as ``model``; each is decided on its own."""
    board_context: str | None = None
    """What of the board the agent reads (``all``, ``relevant``, ``none``; P1 WS-2, #279),
    as its spawn resolved it, so a restart or switch keeps it. ``None`` on a spec recorded
    before it: the role's setting applies."""
    tmp_key: str | None = None
    """The agent's own temporary directory, ``<home>/tmp/<tmp_key>`` (``services.agent_tmp``,
    #57): minted at its first spawn and replayed by every replacement (a restart, a switch,
    a hand-over, a resume), so the agent keeps its ``TMPDIR`` and the files in it until it
    really ends. A fork mints its own. ``None`` on a spec recorded before it: the next
    spawn mints one."""
    took_over: str | None = None
    """The session that the agent ran as before this launch, which began another: the one a FRESH
    hand-over took its claims from (``spawn(takes_over=…)``), or that of one that had ended
    (``spawn(follows=…)``). This launch never ran it, so none of its turns is this one's
    (``store.session_runs``). Per launch, never replayed. ``None`` for every other launch, and on
    a spec recorded before it."""
    asked_by: str | None = None
    """Who asked for the agent first, as its first start's ``FleetAgent.spawned_by`` said, on every
    start that brings it back: a restart, a resume, a move to another account or model, whoever made
    it, where ``spawned_by`` names that one (``services.questions.asked_for_by``). ``None`` on a
    first start, and on a spec recorded before it."""


class FleetAgent(BaseModel):
    """One agent the fleet started: a tmux pane, the role it runs, and its board row.

    ``session_id`` is minted BEFORE launch (``claude --session-id``) so the row
    joins its ``TeamSession`` with no heuristics; it is ``None`` only for a
    binary that cannot be started on a chosen id. The tmux *session* name is not
    stored — it derives from the project's codename, so a rename never strands a
    row — only the stable ``pane_id`` is.
    """

    id: str
    project_id: str
    label: str
    """Unique among the project's LIVE agents; an ended agent frees its label."""
    role: str
    binary: str = Field(default_factory=lambda: _default_binary())
    """The executable its window runs; the default agent's (``agent_adapters.
    default_binary``) on a row that names none."""
    agent: str | None = None
    tmux_socket: str = "asq"
    pane_id: str
    session_id: str | None = None
    cwd: Path
    worktree: bool = False
    task_id: str | None = None
    spawned_by: str | None = None
    """``"user"``, or the id of the session (a manager) that asked for it."""
    account_slot: int | None = None
    """The Claude account slot the launch was resolved to (flag, binding or default);
    ``None`` when nothing chose one and the window ran on whatever its shell had."""
    launch_spec: LaunchSpec | None = None
    """How it was launched (#144); ``None`` on rows spawned before the spec existed."""

    @field_serializer("launch_spec", mode="wrap", when_used="json")
    def _spec_as_shown(
        self, spec: LaunchSpec | None, handler: SerializerFunctionWrapHandler
    ) -> Any:
        """The spec in an agent's JSON (``fleet ls --json``, which Remote gets as it is, and
        every receipt): its ``provider`` only when it is another provider's, as recorded
        (``kimi``; an Amazon Ergo session's with its route, ``ergo@us-west-2/global``), so a
        machine with no provider slot prints 0.10.3's JSON byte for byte. The store writes the
        spec on its own (``core.store``), with its provider: a hand-over still reads what the
        session ran on (``account_provider.ran_on``)."""
        shown = handler(spec)
        if isinstance(shown, dict) and shown.get("provider") in (None, OWN_PROVIDER):
            shown.pop("provider", None)
        return shown

    socket_path: Path | None = None
    """The socket its server listened on at spawn, as tmux said (``#{socket_path}``):
    where uninstall and upgrade ask whether it may still run, whatever shell asks.
    ``None`` on rows spawned before 0.8.0, or when tmux did not say."""
    boot_id: str | None = None
    """The boot it was spawned in (``core.tmux.boot_id``): a row from another boot is
    no running agent. ``None`` on rows spawned before 0.8.0, or where none is kept."""

    @property
    def is_manager(self) -> bool:
        """Whether it is a manager of its project: by its role, never by its label, which is a
        name. A numbered seat (``manager2``) is an agent like any other, as it always was."""
        return self.role == "manager"

    @property
    def is_bossman(self) -> bool:
        """Whether it is its project's Bossman, who talks to all its managers for the person
        (``services.bossman``): by its role, as a manager is one."""
        return self.role == BOSSMAN

    manager: str | None = Field(default=None, exclude_if=_is_none)
    """The manager whose agent it is, in a project with several: its name, which is what a
    manager's own row carries too. ``None`` in a project with one (:attr:`TeamTask.manager`)."""

    server_started_at: datetime | None = None
    """When its server started, as it said at spawn (``#{start_time}``, whole seconds):
    the identity of the server its ``pane_id`` names, since every server numbers its
    panes from ``%0``. A server at its socket that started at another time is not the
    one it runs on, which lost its socket file and may run on (``core.tmux.server_may_run``,
    ``services.fleet._outlived``). ``None`` on rows spawned before 0.8.1, or when tmux did
    not say."""
    branch: str | None = None
    """The branch its worktree was on, as git said at spawn, at stop, and at reap before
    the tree went: where a restart or switch makes a gone tree again
    (``services.fleet._remake_worktree``), with the commit it was left on
    (``services.fleet.LEFT_ON``). ``None`` for an agent with no worktree, one that was never
    on a branch, or a row spawned before 0.8.1."""
    board: str | None = None
    """The id of the board its sessions read, as its spawn gave it: the hub's under
    ``AISQUARE_TEAM_HUB``, else its project's principal checkout's
    (``services.fleet._board_for``). A replacement inherits it. Every question of which
    board an agent reads asks this (``services.fleet._board_of_row``). ``None`` only before
    the row is stored, which records the row's project then."""
    created_at: datetime
    ended_at: datetime | None = None
    exit_status: int | None = None
    persona: str | None = None
    """The persona the agent was spawned with: ``--persona``, else the role's
    ``[fleet.roles.<role>].persona``, else none."""
    ended_by: EndedBy | None = None
    """How the row ended (v34, #38): ``stopped`` when aisquare ended it on purpose, ``died``
    when a read or ``reap`` recorded a death nobody asked for. ``None`` while it runs, and on
    a row ended before the column, which is read by its exit status (Restart all)."""
    first_prompt: FirstPromptState | None = None
    """Whether the first message it was given started a turn (P0-W1a, #122): ``pending``
    from the spawn until its ``UserPromptSubmit``, then ``acked``; ``unsent`` once a
    listing found it still pending past ``[fleet] prompt_ack_seconds`` at an idle input
    box, or a typed delivery left it in the box. ``None`` when it was given none, and on
    rows from before schema 36 ("not tracked")."""
    first_prompt_at: datetime | None = None
    """When ``first_prompt`` last changed: given (``pending``), taken (``acked``), found
    not taken (``unsent``). An ``acked`` row's ``first_prompt_at - created_at`` is how long
    the agent took to start its first turn (doctor's ``fleet-delivery`` row)."""
    paused_at: datetime | None = None
    """When ``fleet pause`` ended the row (v42), its ``ended_by`` then ``stopped``: its claims,
    label, worktree and transcript wait for ``fleet resume``. Cleared when the pause ends,
    by a resume or a stop. A column 0.9.1 never reads, so it sees a stopped 💤 row; ``None``
    for every row nothing paused."""


class FleetAgentStatus(BaseModel):
    """A fleet agent with its derived state — what ``fleet ls`` and the sidebar show."""

    agent: FleetAgent
    state: FleetAgentState = "unknown"
    detail: str | None = None
    """Why the state is what it is, when that is not obvious: an exit code, "no
    hooks" for a binary without lifecycle hooks, "pane gone"."""
    session: TeamSession | None = None
    tmux_session: str | None = None
    socket_at: Path | None = None
    """Where the agent's server is asked (``tmux -S``), as its launch record places it
    (``services.fleet.resolve_place``), worked out once with the listing's config; ``None``
    when it is asked by its socket's name (``tmux -L``), and for a row no record places,
    whose pane is not shown. Carried so the UI's panes and attach line read it off the
    frame."""
    wrapping: str | None = Field(default=None, exclude=True)
    """What a manager that wraps up waits for before it quits (MM1, ``services.wrap_up``), in
    words that follow "waits for"; ``""`` where nothing holds it, ``None`` for any other row.
    Left out of every dump: ``fleet ls --json`` says it for these rows alone."""

    @property
    def wrapping_line(self) -> str | None:
        """What every list says of a manager that wraps up: ``wrapping up, waits for your
        answer``."""
        if self.wrapping is None:
            return None
        return "wrapping up" + (f", waits for {self.wrapping}" if self.wrapping else "")

    held: bool = False
    """The listing held the row as another server's (``services.fleet.ANOTHER_SERVER``): a
    server answers at its socket, and it is not the one the row was started on, which may
    run on where no client reaches it. Its state is ``unknown`` whatever its board says, and
    its pane id is no pane of its own there: that server numbers its panes from ``%0``
    again."""
    runs_unlisted: bool = Field(default=False, exclude=True)
    """A paused, exited or lost row whose agent runs all the same, in a window that the files of
    rlx in use know nothing of: the person went on from other files while it ran (HM1,
    ``services.fleet.running_unlisted``). It is never resumed beside itself; the app offers
    *Restart* alone, which ends it there first. Left out of every dump, as :attr:`done` is."""
    done: bool = Field(default=False, exclude=True)
    """A ``paused`` row auto-stop parked because its agent had finished (AS1,
    ``services.fleet.auto_parked``): shown dim, ``✓ done · #12 in review`` (its ``detail``),
    not as a pause the owner asked for. Left out of every dump, as :attr:`handover_failed`
    is: its ``detail`` says it in ``fleet ls --json`` and Remote's payload."""
    done_closed: bool = Field(default=False, exclude=True)
    """With :attr:`done`: its task has closed since, so nothing wakes it by itself
    (``services.fleet.wake_refusal``). Left out of every dump, as above."""
    handover_failed: bool = Field(default=False, exclude=True)
    """A row whose session is at its usage limit, its automatic hand-over failed and no reset
    to resume at (``team.handover_failed``, #104): it puts the needs-you mark on its card. Left
    out of every dump, so ``fleet ls --json`` and Remote's payload are what they were."""
    handover_no_room: bool = Field(default=False, exclude=True)
    """With :attr:`handover_failed`: no other account of its agent can take it by hand now
    (``claude_accounts.move_room``), so asq's agent view offers no *Move*, and the needs-you
    lane does not promise one (RA16). Left out of every dump, as above."""
    handover_room_at: datetime | None = Field(default=None, exclude=True)
    """With :attr:`handover_no_room`: when the first of those accounts' limits lifts, and
    *Move* is offered; ``None`` when no limit shuts them (it has no other account enabled and
    signed in). Left out of every dump, as above."""
    unheard: bool = Field(default=False, exclude=True)
    """A live row whose tmux server could not be asked at all on this read (``services.fleet``'s
    view of its address is ``None``): its state is the board's word while that is fresh, else
    ``unknown``. Every live row of a project unheard is tmux not answering for it
    (``services.needs.FLEET_DOWN``, RA5), said the read it happens, not once the board goes
    stale. Never on a host that runs no tmux of the fleet's (Windows outside WSL, no tmux on
    PATH: ``fleet._runs_the_fleet_s_tmux``). Out of every dump, as ``handover_failed`` is."""
    turn_failed: str | None = Field(default=None, exclude=True)
    """A ``waiting`` row whose turn ended on an API error with no hook since (the session's
    ``turn_failed`` line, ``<error>: <message>``: a login that expired, credit run out, the API
    overloaded), as the phone's rule 10 reads it; ``None`` otherwise. Nothing retries it, so
    it needs the person (``services.needs``, RA3). Left out of every dump, as above."""
    net: str | None = Field(default=None, exclude=True)
    """For a :attr:`turn_failed` that was the network's (NR1, ``core.netcheck.network_failure``):
    what the newest check of its own API's host found while the outage lasts (``offline``,
    ``stale``, ``ok`` or ``proxied``, ``services.net_back``), ``unknown`` for a host rlx does
    not know, and, once rlx typed its continue and that sits in its box unsent, ``sending``
    (rlx presses its Enter) or ``unsent`` (rlx gave up: the person presses it); ``None`` before
    a check, and for any other failure. Its need's words say it
    (``services.needs.failed_turn_said``). Left out of every dump, as above."""
    not_restarted: bool = Field(default=False, exclude=True)
    """An ended row a hand-over stopped and whose replacement did not start
    (``fleet.HANDOVER_FAILED``), with nothing since: no newer row holds its label, its task is
    open and no live manager takes it. The live listing keeps it while that holds (an hour at
    most; a day for one of several managers, which no other takes on, or until a person stops it),
    so Restart has a row (RA6). Left out of every dump, as above."""
    suspended: bool = Field(default=False, exclude=True)
    """A live row whose agent itself is stopped: its pane's first process (``aisquare launch``
    execs it) in ``ps`` state ``T``, and nothing in a pane with no shell continues it
    (``services.suspended``, CZ1). It reads no key: the sidebar marks it suspended, its header
    says so, asq's pane offers Resume and takes Enter for it, and the watcher says it is
    suspended rather than quiet. Its state is kept beside, and it is never a reason to restart
    it. Left out of every dump, as above."""
    reviving: bool = Field(default=False, exclude=True)
    """An exited row a signal from outside rlx ended (exit 143, 137, 129…), that rlx brings back
    within seconds (``services.revive``): it raises no need while that is due, since rlx, not
    the person, acts on it. Left out of every dump, as above."""
    killed_again: bool = Field(default=False, exclude=True)
    """An exited row killed so again within 10 minutes of rlx bringing it back
    (``services.revive.KILLED_AGAIN``): left for the person, its need says why, and its row's
    *Restart (resume)* brings it back. Left out of every dump, as above."""
    program_stopped: bool = Field(default=False, exclude=True)
    """A live row whose agent runs, but a program under it is stopped (``ps`` state ``T``: a job
    stopped on ``SIGTTIN``, a test that stopped its own child). The agent still reads its keys
    and its state is its own, needs-you first: no row, header or watcher says suspended for
    it. asq's pane says it in a bar of its own and offers to continue that program; Enter
    stays the agent's (review of #914). Left out of every dump, as above."""


# --- opt-in anonymous usage sharing ------------------------------------------------------------


class SharingStatus(BaseModel):
    """``aisquare metrics share status``, and the line under the page's sharing switch."""

    enabled: bool
    """Whether usage is being shared: the switch is on AND nothing forces it off."""
    switch: bool
    """The switch as the user left it (``[sharing] enabled``)."""
    forced_off: str | None = None
    """Why nothing is shared whatever the switch says (``DO_NOT_TRACK``, ``AISQUARE_NO_TELEMETRY``,
    ``CI``); ``None`` when nothing forces it."""
    consent_asked: bool = False
    consent_answer: Literal["share", "declined"] | None = None
    install_id: str | None = None
    """The random id of this installation; ``None`` until sharing was first turned on."""
    signed_in: bool = False
    """Whether the next shipment carries the AISquare sign-in, so that the server links it."""
    linked: bool | None = None
    """Whether the server linked the last shipment to an AISquare account; ``None`` before any."""
    last_sent_at: datetime | None = None
    """When a shipment last SUCCEEDED. A failed one is not reported anywhere a person reads
    (see ``debug``): sharing fails silently, whatever the server's state."""
    days_acknowledged: int = 0
    debug: dict[str, Any] = Field(default_factory=dict)
    """For ``--json`` only, never shown: when the next shipment is due, the failures in a row and
    the last error, the first day shared, the endpoint."""


class ShipReport(BaseModel):
    """What one shipment did."""

    sent: bool = False
    days: int = 0
    """Days in the batch the server accepted."""
    linked: bool | None = None
    skipped: str | None = None
    """Why nothing was sent: sharing off or forced off, not due, nothing to send, or a ship
    already running."""
    error: str | None = None
    """Why the send failed (it is tried again after a backoff)."""
    retried_anonymously: bool = False
    """The server refused the sign-in (401), and the batch was sent again without it."""
    rejected_days: int = 0
    """Days in batches the server refused for good (a 4xx that is not a throttle): not
    acknowledged, asked again next time; the newer batches went on."""
    opt_out: bool = False


class FreshUnpushed(BaseModel):
    """Work a ``project fresh`` would throw away: a fleet agent's worktree, or a fleet branch
    ``--branches`` would delete, holding what no remote and no default branch has."""

    path: Path | None = None
    """The worktree; ``None`` for a branch no tree has out."""
    branch: str | None = None
    """The branch the tree is on (``None`` on a detached HEAD), or the branch itself."""
    tip: str | None = None
    """The commit it was judged at: the tree's HEAD, or the branch's tip. A discard someone
    confirmed covers this tip, and no commit made after it."""
    commits: int = 0
    """Commits on no remote-tracking branch and not on the default branch."""
    uncommitted: bool = False
    """The tree has changes not committed: modified, staged or untracked (not ignored)."""


class FreshKept(BaseModel):
    """What a ``project fresh`` meant to remove and could not, with why: an agent's worktree,
    a fleet branch, the briefs' evidence folder, or the manager's state folder."""

    path: Path | None = None
    branch: str | None = None
    reason: str


class FreshCounts(BaseModel):
    """What a ``project fresh`` clears (its plan) or cleared (its report). An extra not asked
    for is ``None``: kept, not counted."""

    tasks: int = 0
    events: int = 0
    """Board events: notes, decisions, claims, reviews, exits."""
    sessions: int = 0
    meta: int = 0
    """``team_meta`` rows: the board's signals and the gone sessions' marks, with the
    project's before-limit ``ui_state`` rows."""
    agents: int = 0
    """Fleet agent rows, live and ended."""
    worktrees: int = 0
    briefs: int = 0
    """Work briefs, with their numbered requirements: the board's, as its tasks are."""
    evidence: int = 0
    """Files of the briefs' kept evidence, under ``~/.rlx/briefs/<id>/``."""
    manager_state: int = 0
    """Files of the manager's own state (``~/.rlx/projects/<id>/manager/``: its
    ``state.md``, goal, decisions, open items, next step), which a blank manager must not
    read back."""
    entries: int | None = None
    """``--memory``: the project's context entries."""
    prompts: int | None = None
    """``--prompts``: the prompt log."""
    metrics: int | None = None
    """``--prompts``: the turn metrics."""
    branches: int | None = None
    """``--branches``: local fleet branches."""


class FreshPlan(BaseModel):
    """What ``project fresh`` would do, read-only (``services.fresh.plan``): the counts it
    clears, the agents it stops first, the trees and branches it removes, and the work in
    them found nowhere else, which it refuses to discard unless told to."""

    project: ProjectInfo
    memory: bool = False
    prompts: bool = False
    branches: bool = False
    counts: FreshCounts = Field(default_factory=FreshCounts)
    live_agents: list[str] = Field(default_factory=list)
    """Labels of the live agents it stops first, the manager first."""
    sessions: list[str] = Field(default_factory=list)
    """``<socket>:<session>`` for each of its tmux sessions the stop kills, live rows or none:
    what a dead pane or a stray process outlives its row in."""
    worktrees: list[Path] = Field(default_factory=list)
    fleet_branches: dict[str, str] = Field(default_factory=dict)
    """``--branches``: the local fleet branches it deletes, once no tree has them out, each
    with the tip it was judged at (and is deleted at)."""
    unpushed: list[FreshUnpushed] = Field(default_factory=list)


class FreshReport(BaseModel):
    """What ``project fresh`` did (``services.fresh.start_fresh``)."""

    project: ProjectInfo
    planned: FreshCounts = Field(default_factory=FreshCounts)
    """What the run's own plan counted, before anything was stopped."""
    cleared: FreshCounts = Field(default_factory=FreshCounts)
    """What it deleted: past :attr:`planned` by what was written after the plan was read,
    during the reset: the stop's own ``agent_exited`` and released claims, and anything an
    agent posted before it was stopped, which go with the board too (:meth:`stop_events`)."""
    stopped: list[str] = Field(default_factory=list)
    """Labels of the agents it stopped (or recorded gone) before clearing."""
    sessions_killed: list[str] = Field(default_factory=list)
    """``<socket>:<session>`` for each of the project's tmux sessions the stop killed."""
    sessions_gone: list[str] = Field(default_factory=list)
    """The project's sessions that ended with the last window the stop closed, gone before
    the kill (``ShutdownReport.sessions_absent``): the common case, every pane a live agent.
    Ended all the same, and said so with :attr:`sessions_killed`."""
    sessions_failed: list[str] = Field(default_factory=list)
    """The sessions tmux would not kill, with why: a reset with any is incomplete."""
    worktrees_removed: list[Path] = Field(default_factory=list)
    branches_deleted: list[str] = Field(default_factory=list)
    kept: list[FreshKept] = Field(default_factory=list)
    """What it could not remove (:class:`FreshKept`): trees, branches, the evidence folder,
    the manager's state folder. The rows went all the same; a manager's state
    left in place withholds the new manager (:attr:`manager_error`)."""
    discarded: list[FreshUnpushed] = Field(default_factory=list)
    """The unpushed work it threw away, as asked: only what went (a tree removed, a branch
    deleted), never what it was let discard and then kept."""
    manager: FleetAgent | None = None
    """The fresh manager it started; ``None`` when the spawn was refused."""
    manager_error: str | None = None
    """Why the fresh manager did not start: the board is clear all the same."""

    def stop_events(self) -> int:
        """The board events cleared that the plan did not count: written during the reset,
        after the plan was read (the stop's ``agent_exited`` and released claims, and what
        an agent posted before it was stopped)."""
        return max(0, self.cleared.events - self.planned.events)
