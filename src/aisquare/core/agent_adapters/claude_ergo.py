"""Where rlx reasons about models, effort, spend, limits and the doctor for an Amazon Ergo slot.

An Ergo slot (``claude_provider``: the marker's provider ``ergo``) is a Claude Code slot whose
requests go to rlx's own local bridge (``services.bedrock_bridge``), which sends them to Amazon
Bedrock's Converse API in the slot's AWS Region, on its inference profile, signed with the
slot's Bedrock API key. Bedrock serves no Anthropic Messages API for Ergo, so Claude Code
cannot call it directly. Everything here answers for such a slot what Anthropic's answers
(or Kimi's) would get wrong:

**Models and effort** (:data:`RULES`). Every model a launch names is the slot's profile id:
the bridge calls the slot's profile whatever id arrives, so a tier (``opus``, a ladder's rung)
or another Ergo id is the slot's own, and a full Anthropic id is refused with a plain message,
never sent. Effort passes on Claude Code's own scale (low, medium, high, xhigh, max), which is
Bedrock's ``reasoning_config`` for Ergo; ``ultracode`` is ``max``. Ergo always reasons: no
choice turns thinking off.

**Spend** (:func:`spend_of`). Bedrock bills per token and has no plan windows, so an Ergo slot
shows dollars, never percentages: the slot's own transcripts (``<slot>/projects``), each request
counted once by its message id and priced at Ergo's list price (``core.pricing``: global
$1 in / $3 out per million tokens, US-only 10% more), summed for the local day and the local
calendar month. An ESTIMATE, labelled one: AWS's bill is the bill.

**Limits** (:func:`limit_window`). Bedrock's 429 ``ThrottlingException`` is a per-minute token
or request quota per profile and Region, not a spent plan: Claude Code retries it by itself,
and a turn that still fails on it is "busy / quota" (:data:`BUSY`, the feed line's words),
lifting within a minute. A refused key
(401, or 403 in Bedrock's own key words) needs another key; a 403 ``AccessDeniedException``
otherwise is its IAM user's permissions, which a policy fixes; a 400 ``ValidationException`` is
the Region or profile. The add says which (:func:`key_check_words`); the bridge's own Doctor
row says it of the last failed turn.

**Cost.** Ergo's tokens are priced (``claude_provider.Provider.priced``), never "included in a
plan": the Claude Code price table has its rows.
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any, Final

from aisquare.core.agent_adapters import claude_provider as provider_core
from aisquare.core.agent_adapters.claude_provider import (
    ERGO,
    ERGO_LABEL,
    ModelRefused,
    ModelRules,
    SlotProvider,
    is_ergo_model,
    provider_of,
)
from aisquare.models import ClaudeAccount, ClaudeUsage, UsageCause, UsageSpend

# --- models and effort -------------------------------------------------------------------------

_TIERS: frozenset[str] = frozenset(
    {"default", "best", "fable", "mythos", "opus", "sonnet", "haiku", "opusplan"}
)
"""Claude Code's model aliases, a tier rather than a model: what ladders, role pins and the Spawn
dialog speak in. The slot's settings pin every tier to its profile, and so does a launch."""

_SUFFIX = re.compile(r"\[[^\]]*\]$")

EFFORTS: Mapping[str, str] = {
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "max": "max",
    "ultracode": "max",
}
"""Claude Code's effort scale onto Ergo's ``reasoning_config`` (low, medium, high, xhigh, max:
the same words): each as it is, ``ultracode`` at the top. None is ever ``none``, which Bedrock
refuses for Ergo (it always reasons)."""


def _ergo(account: ClaudeAccount) -> SlotProvider | None:
    """``account``'s provider when it is Ergo's, else ``None``."""
    provider = provider_of(account)
    return provider if provider is not None and provider.name == ERGO else None


def _refusal(requested: str, provider: SlotProvider, slot: int | None) -> ModelRefused:
    where = f"slot {slot}" if slot is not None else "this slot"
    return ModelRefused(
        f"{where} runs on {ERGO_LABEL} ({provider.model}): {requested!r} is not an Ergo model "
        f"and would not run there. Use {provider.model}, or a tier (opus, sonnet…) for the "
        "slot's own model"
    )


def model_for(requested: str | None, provider: SlotProvider, *, slot: int | None = None) -> str:
    """The id a launch on an Ergo slot asks for, given rlx's choice ``requested``: the slot's
    profile id for nothing chosen, a tier (``opus``, ``sonnet[1m]``, a ladder's rung) or any
    Ergo id (the bridge calls the slot's profile whatever arrives); :class:`ModelRefused` for
    anything else, a full Anthropic id first among them, never sent."""
    if requested is None or not requested.strip():
        return provider.model
    text = requested.strip()
    lowered = _SUFFIX.sub("", text.lower())
    if lowered in _TIERS or is_ergo_model(lowered):
        return provider.model
    raise _refusal(text, provider, slot)


def effort_for(requested: str | None) -> str | None:
    """The effort an Ergo launch passes for rlx's ``requested`` (:data:`EFFORTS`); ``None``
    (the slot's own, ``claude_provider.ERGO_EFFORT``) for none, or one no scale knows (the
    caller's to refuse, as for any slot)."""
    if requested is None or not requested.strip():
        return None
    return EFFORTS.get(requested.strip().lower())


RULES: Final = ModelRules(
    label=ERGO_LABEL,
    model_for=lambda requested, provider, slot: model_for(requested, provider, slot=slot),
    effort_for=lambda requested: effort_for(requested),
    scale="low, medium, high, xhigh or max",
)
"""Ergo's model and effort rules, as the one launch mapping (``claude_provider.map_launch_args``)
applies them."""


def refusal(account: ClaudeAccount, models: list[str | None]) -> str | None:
    """Why an Ergo ``account`` cannot run one of ``models`` (:func:`model_for`'s words), asked
    before a spawn opens its window; ``None`` when each is the slot's, or for any other
    account."""
    provider = _ergo(account)
    if provider is None:
        return None
    for model in models:
        try:
            model_for(model, provider, slot=account.slot)
        except ModelRefused as exc:
            return str(exc)
    return None


# --- spend: the slot's transcripts, priced -----------------------------------------------------

ESTIMATE: Final = "an estimate"
"""What every dollar figure of an Ergo slot is called beside it: priced here, not billed."""

BASIS: Final = (
    "an estimate: this slot's own transcripts priced at Amazon Ergo's Bedrock list price "
    "($1.00 in / $3.00 out per million tokens on the global profile, 10% more on the US one; "
    "cache reads and writes at theirs), not AWS's bill"
)

PAY_PER_TOKEN: Final = "pay per token"
"""How an Ergo slot is billed: Bedrock bills each token, no plan, no windows."""

PLAN: Final = f"{provider_core.ERGO_LABEL} · {PAY_PER_TOKEN}"
"""What an Ergo slot's plan reads (``Amazon Ergo · pay per token``): the row names Amazon Ergo
where a person sees it, as a Kimi slot's names Kimi Code. The Accounts page's narrow plan cell
shows the part before the ``·`` and the tooltip the whole (``views.accounts.plan_cell``)."""


@dataclass
class _FileSpend:
    """One transcript as last read: its stat, and what it cost per local day."""

    size: int
    mtime_ns: int
    days: dict[str, float] = field(default_factory=dict)
    unpriced: dict[str, int] = field(default_factory=dict)


_FILES: dict[str, _FileSpend] = {}
"""Each transcript's per-day cost, by path, read again only when its size or modification time
changed: an Accounts page's reads cost the files that moved, not the slot's history."""
_FILES_LOCK = threading.Lock()


def transcripts(config_dir: Path, since: datetime) -> list[Path]:
    """The slot's transcript files (``projects/**/*.jsonl``, its subagents' among them) changed
    at or after ``since``: a file untouched since the month began holds nothing of it."""
    root = config_dir / "projects"
    found: list[Path] = []
    try:
        candidates = list(root.rglob("*.jsonl"))
    except OSError:
        return []
    floor = since.timestamp()
    for path in candidates:
        try:
            if path.stat().st_mtime >= floor:
                found.append(path)
        except OSError:
            continue
    return sorted(found)


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _tokens(usage: Mapping[str, Any]) -> Any:
    from aisquare.core.pricing import RequestTokens

    created = usage.get("cache_creation")
    if isinstance(created, dict):
        write_5m = _int(created.get("ephemeral_5m_input_tokens"))
        write_1h = _int(created.get("ephemeral_1h_input_tokens"))
    else:
        write_5m, write_1h = _int(usage.get("cache_creation_input_tokens")), 0
    return RequestTokens(
        input=_int(usage.get("input_tokens")),
        cache_write_5m=write_5m,
        cache_write_1h=write_1h,
        cache_read=_int(usage.get("cache_read_input_tokens")),
        output=_int(usage.get("output_tokens")),
    )


def _day(stamp: Any, tz: tzinfo | None) -> str | None:
    if not isinstance(stamp, str) or not stamp.strip():
        return None
    try:
        when = datetime.fromisoformat(stamp.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when.astimezone(tz).date().isoformat()


def _read(path: Path, tz: tzinfo | None, profile: str) -> _FileSpend | None:
    """``path``'s cost per local day: each request once (by ``message.id``; a streamed reply
    writes one line per block, each with the request's usage), at its largest usage, priced by
    ``core.pricing`` at the Ergo profile it recorded, else at the slot's ``profile``
    (:func:`_priced_as`). ``None`` when it cannot be read. Never raises on a line."""
    from aisquare.core import pricing

    try:
        stat = path.stat()
        body = path.read_bytes()
    except OSError:
        return None
    requests: dict[str, tuple[str, str, Mapping[str, Any]]] = {}
    for raw in body.splitlines():
        if b'"assistant"' not in raw or b'"usage"' not in raw:
            continue
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("type") != "assistant":
            continue
        message = entry.get("message")
        usage = message.get("usage") if isinstance(message, dict) else None
        if not isinstance(message, dict) or not isinstance(usage, dict):
            continue
        day = _day(entry.get("timestamp"), tz)
        if day is None:
            continue
        ident = message.get("id")
        key = ident if isinstance(ident, str) and ident else f"line:{len(requests)}"
        model = message.get("model")
        kept = requests.get(key)
        if kept is None or _int(usage.get("output_tokens")) >= _int(kept[2].get("output_tokens")):
            requests[key] = (day, model if isinstance(model, str) else "", usage)
    spent = _FileSpend(stat.st_size, stat.st_mtime_ns)
    for day, model, usage in requests.values():
        cost = pricing.cost_usd(_priced_as(model, profile), _tokens(usage))
        if cost is None:
            spent.unpriced[day] = spent.unpriced.get(day, 0) + 1
        else:
            spent.days[day] = spent.days.get(day, 0.0) + cost
    return spent


def _priced_as(recorded: str, profile: str) -> str:
    """The model a request in an Ergo slot ran, to price it by: the Ergo profile its transcript
    recorded (a re-key since to the other profile leaves it at its own), else the slot's
    ``profile``. The bridge runs every request on the slot's profile and echoes the id Claude
    Code asked for, so an in-session ``/model claude-opus-5-5`` records Opus's id for a request
    Bedrock billed as Ergo's (the tester's N4 on #146)."""
    from aisquare.core import pricing

    return recorded if pricing.ergo_list(recorded) is not None else profile


def _file_spend(path: Path, tz: tzinfo | None, profile: str) -> _FileSpend | None:
    key = f"{path}|{tz!r}|{profile}"
    try:
        stat = path.stat()
    except OSError:
        with _FILES_LOCK:
            _FILES.pop(key, None)
        return None
    with _FILES_LOCK:
        kept = _FILES.get(key)
    if kept is not None and (kept.size, kept.mtime_ns) == (stat.st_size, stat.st_mtime_ns):
        return kept
    read = _read(path, tz, profile)
    with _FILES_LOCK:
        if read is None:
            _FILES.pop(key, None)
        else:
            _FILES[key] = read
    return read


def _month_start(today: date, tz: tzinfo | None) -> datetime:
    first = datetime(today.year, today.month, 1)
    return first.replace(tzinfo=tz) if tz is not None else first.astimezone()


def spend_of(
    config_dir: Path, *, profile: str, now: datetime, tz: tzinfo | None = None
) -> UsageSpend:
    """What the slot at ``config_dir``, on Ergo's ``profile`` (its id), spent today and this
    month, in the local zone (``tz`` for a test): its transcripts priced (:data:`BASIS`), every
    request once, each at the profile it ran on (:func:`_priced_as`). A request no price
    covers is counted apart, never priced like a neighbour."""
    local = now.astimezone(tz)
    today = local.date()
    month = today.isoformat()[:7]
    today_usd = month_usd = 0.0
    unpriced = 0
    for path in transcripts(config_dir, _month_start(today, tz)):
        spent = _file_spend(path, tz, profile)
        if spent is None:
            continue
        for day, cost in spent.days.items():
            if day[:7] == month:
                month_usd += cost
            if day == today.isoformat():
                today_usd += cost
        unpriced += sum(n for day, n in spent.unpriced.items() if day[:7] == month)
    return UsageSpend(today_usd=today_usd, month_usd=month_usd, basis=BASIS, unpriced=unpriced)


NO_KEY: Final = "no Amazon Bedrock key in the slot"
"""Why an Ergo slot whose key file is missing or empty reads nothing, and its bridge signs no
request."""


def account_usage(account: ClaudeAccount, *, now: datetime | None) -> ClaudeUsage | None:
    """An Ergo ``account``'s reading: its spend (:func:`spend_of`), in place of windows Bedrock
    has none of; no request is made. ``None`` for any other account, whose reader is its own.
    A slot with no key to send reads as not signed in, in the words its rows say."""
    provider = _ergo(account)
    if provider is None:
        return None
    moment = now or datetime.now(tz=UTC)
    if provider_core.read_key(provider) is None:
        return ClaudeUsage(
            available=False,
            reason=key_file_reason(provider),
            cause=UsageCause.token_missing,
            fetched_at=moment,
        )
    return ClaudeUsage(
        available=True,
        spend=spend_of(account.config_dir, profile=provider.model, now=moment),
        fetched_at=moment,
    )


def key_file_reason(provider: SlotProvider) -> str:
    """Why the slot has no key for the bridge to send: none there (:data:`NO_KEY`), or a file
    that is not one key (``claude_provider.KEY_FLAW_WORDS``)."""
    flaw = provider_core.key_file_flaw(provider)
    if flaw is None or flaw in ("missing", "empty"):
        return NO_KEY
    return f"the slot's Bedrock key file {provider_core.KEY_FLAW_WORDS[flaw]}"


REKEY_FIX: Final = "re-add the key: {program} accounts add --ergo --slot {slot}"
"""The one way to give an Ergo slot a good key, as its doctor row and a key file's reason say."""

REKEY_IN_APP: Final = "replace its key on the Accounts page"


def rekey_fix(slot: int | None) -> str:
    """:data:`REKEY_FIX` for ``slot`` at a shell; :data:`REKEY_IN_APP` in asq (R13)."""
    from aisquare.core import program

    return program.shell_advice(
        REKEY_FIX.format(program=program.word(), slot="<slot>" if slot is None else slot),
        REKEY_IN_APP,
    )


# --- limits and failures -----------------------------------------------------------------------

THROTTLED: Final = "per-minute"
"""The window a throttled Ergo turn names: Bedrock's per-minute token and request quota per
profile and Region (a 429 ``ThrottlingException``), never a plan's window."""

THROTTLE_HOLD: Final = timedelta(minutes=1)
"""How long a throttled slot is held out of picks: the quota is per minute."""

_THROTTLE = re.compile(
    r"ThrottlingException|ServiceQuotaExceededException|Too many (?:requests|tokens)",
    re.IGNORECASE,
)
_DENIED = re.compile(
    r"AccessDeniedException|UnrecognizedClientException|security token included in the request"
    r"|not authorized to perform|invalid (?:api|bearer) (?:key|token)",
    re.IGNORECASE,
)
_INVALID = re.compile(r"ValidationException|ResourceNotFoundException", re.IGNORECASE)


BUSY: Final = (
    "Amazon Bedrock is busy, or the slot's per-minute quota for Ergo is spent "
    "(ThrottlingException): Claude Code retried it; it lifts within a minute"
)
"""What a throttled Ergo agent's feed line says (``services.team``): busy / quota, never a plan
spent."""


def limit_window(text: str | None) -> str | None:
    """:data:`THROTTLED` for a Bedrock throttle in ``text`` (a failed turn's message), else
    ``None``: a spent key or a wrong Region is no limit that lifts by itself."""
    return THROTTLED if _THROTTLE.search(text or "") else None


def limit_reset(window: str, *, now: datetime) -> datetime | None:
    """When a :data:`THROTTLED` limit hit at ``now`` lifts (:data:`THROTTLE_HOLD`)."""
    return now + THROTTLE_HOLD if window == THROTTLED else None


_OTHER_REGION = re.compile(r"scoped to a valid region", re.IGNORECASE)
_NOT_FOUND = re.compile(r"ResourceNotFoundException", re.IGNORECASE)

IAM_ACTIONS: Final = (
    "bedrock:InvokeModel, bedrock:InvokeModelWithResponseStream, bedrock:CallWithBearerToken"
)
"""What a Bedrock API key's IAM user needs for Ergo through the bridge, each action named, no
wildcard: its streamed call (ConverseStream is authorised as ``InvokeModelWithResponseStream``),
its call without a stream (Converse, authorised as ``InvokeModel``: Claude Code asks for one
when a stream fails) and the use of an API key itself (``CallWithBearerToken``, the action AWS
names in the usual API-key 403). EG1's Doctor names the same three
(``bedrock_bridge.converse.IAM``); the add says them where it says IAM."""

KEY_ADVICE: Final = f"Give the key an expiry and only these: {IAM_ACTIONS}."
"""The one line the add says about the key itself (``accounts add --ergo``'s help and the add
box): the key is long-term and sits in the slot's folder, so it is best made to call Ergo
alone and to run out. In the box it takes two rows, as the line before it did, breaking after
the first action (the box's text is 69 columns at 80x24, and the second row is 68)."""

SHORT_TERM_PREFIX: Final = "bedrock-api-key-"
"""How a short-term Bedrock API key starts (one minted from an AWS session, valid 12 hours at
most); a long-term one, made in the Bedrock console, starts ``ABSK``."""

SHORT_TERM_NOTE: Final = (
    "that is a short-term Bedrock API key: it stops working within 12 hours, and the slot with "
    "it — make a long-term one in the Bedrock console (API keys) and replace it"
)

THROTTLED_AT_ADD: Final = (
    "Amazon Bedrock took the key but its per-minute quota for Ergo is spent right now "
    "(ThrottlingException): the slot's first turn may wait a minute"
)


def key_check_taken(status: int | None, code: str | None, message: str | None) -> bool:
    """Whether a refused check still proves the key: a throttle (429) is Bedrock reading the key
    and spending its quota, never a refusal of it."""
    said = " ".join(part for part in (code, message) if part)
    return status == 429 or bool(_THROTTLE.search(said))


def key_notes(key: str) -> tuple[str, ...]:
    """What to say of a key Bedrock took, by its shape alone: a short-term key's end."""
    return (SHORT_TERM_NOTE,) if key.startswith(SHORT_TERM_PREFIX) else ()


def key_check_words(
    status: int | None,
    code: str | None,
    message: str | None,
    *,
    region: str,
    profile: str,
    key_refused: bool | None = None,
) -> str:
    """Why Bedrock would not take a key at the add, AWS's own words first and then what they
    mean: a key made for another Region; a key wrong, expired or revoked (``key_refused``: the
    bridge read Bedrock refusing the key itself, ``KeyCheck.key_refused``), or its IAM user
    without Ergo (a 403 the bridge read as no refusal of the key), or either when the bridge
    could not tell (``None``); the profile not served in the Region (404, 400); no answer, the
    network. Never the key."""
    aws = ": ".join(part for part in (code, message) if part) or (
        f"HTTP {status}" if status is not None else "no answer"
    )
    profile_id = provider_core.ERGO_PROFILES.get(profile, profile)
    if status is None:
        return f"Amazon Bedrock in {region} could not be reached ({aws}) — nothing was added"
    if _OTHER_REGION.search(aws):
        return (
            f"Amazon Bedrock refused the key in {region} ({aws}) — this key is for another "
            "Region: a Bedrock API key works only in the Region it was made in, so name that "
            "one (--region), or make a key in this one"
        )
    if key_refused or (key_refused is None and status == 401):
        return (
            f"Amazon Bedrock refused the key ({aws}) — it is wrong, expired or revoked: make "
            f"another long-term Bedrock API key in {region} (Bedrock console, API keys)"
        )
    if key_refused is False and status == 403:
        return (
            f"Amazon Bedrock took the key but refused the call ({aws}) — its IAM user may not "
            f"call {profile_id}: give it access to Ergo ({IAM_ACTIONS})"
        )
    if status in (401, 403) or _DENIED.search(aws):
        return (
            f"Amazon Bedrock refused the key ({aws}) — it is wrong, expired or revoked, or its "
            f"IAM user may not call {profile_id}: use a long-term Bedrock API key made in "
            f"{region} (Bedrock console, API keys) with access to Ergo ({IAM_ACTIONS})"
        )
    if status == 404 or _NOT_FOUND.search(aws):
        return (
            f"Amazon Bedrock has no {profile_id} in {region} ({aws}) — the {profile} profile "
            "is not served there: pick a Region that serves it, or the global profile"
        )
    if status == 400 or _INVALID.search(aws):
        return (
            f"Amazon Bedrock refused the request ({aws}) — {region} or the {profile} profile "
            "does not serve Ergo for this key: pick the Region the key was made in, and the "
            "global profile outside the US"
        )
    return f"Amazon Bedrock answered {aws} — nothing was added"


# --- doctor ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class BridgeState:
    """The bridge of one Ergo slot as the doctor reads it (``services.bedrock_bridge.status``):
    ``running``, ``stopped``, ``never`` (not started since the slot was made) or
    ``unresponsive``, and its port. All but ``never`` are the bridge's own row's to say
    (``bedrock_bridge.doctor``, ``ergo-bridge-slot-<n>``), with its port and last Bedrock error:
    never said twice."""

    state: str
    port: int | None = None


NOT_STARTED: Final = "not started yet: it starts with the slot's first agent"
"""The slot's row on a bridge never started (``never``): the one state the bridge's own row
leaves unsaid, having no row for a slot that has had no bridge. Ok: no problem."""

UNASKED: Final = "rlx's Bedrock bridge could not be asked"
"""The slot's row on a bridge whose status could not be read: not ok, and said here, as the
bridge's own row is left out then."""


def checks(
    provider: SlotProvider, *, bridge: BridgeState | None, slot: int | None = None
) -> list[Any]:
    """The doctor's checks of one Ergo slot, in order: the key file there and owner-only (the
    Kimi slot's own check, ``claude_kimi.key_file_checks``) and the route (AWS Region and
    inference profile). The bridge's running, stopped or unresponsive state is its own row's
    (``bedrock_bridge.doctor``), so the Doctor says it once (round 2, nit 6); this row says the
    bridge only where that row is silent: never started (:data:`NOT_STARTED`), or not to be
    asked (``bridge`` ``None``, :data:`UNASKED`, not ok). Never says the key, and makes no
    request."""
    from aisquare.core.agent_adapters import claude_kimi

    found, ok = claude_kimi.key_file_checks(
        provider, rekey=rekey_fix(slot), rekey_in_app=REKEY_IN_APP, reason=key_file_reason
    )
    if not ok:
        return found
    found.append(
        claude_kimi.Check(
            "route", True, f"{provider.region} · {provider.profile} profile ({provider.model})"
        )
    )
    if bridge is None:
        found.append(claude_kimi.Check("bridge", False, UNASKED))
    elif bridge.state == "never":
        found.append(claude_kimi.Check("bridge", True, NOT_STARTED))
    return found


def doctor_row(account: ClaudeAccount, *, bridge: BridgeState | None) -> Any:
    """The doctor's row of an Ergo ``account`` (:func:`checks`), ``None`` for any other."""
    from aisquare.core.agent_adapters import claude_kimi

    provider = _ergo(account)
    if provider is None:
        return None
    found = checks(provider, bridge=bridge, slot=account.slot)
    said = "; ".join(f"{check.name} {'✓' if check.ok else '✗'} {check.detail}" for check in found)
    ok = all(check.ok for check in found)
    head = f"slot {account.slot} · {ERGO_LABEL} {provider.region} · {provider.profile} profile: "
    first = next((check for check in found if not check.ok and check.fix), None)
    fix, ui_fix = (first.fix, first.ui_fix) if first is not None else (None, None)
    return claude_kimi.DoctorRow(f"ergo-slot-{account.slot}", ok, head + said, fix, ui_fix)


__all__ = ["BASIS", "EFFORTS", "RULES", "BridgeState", "account_usage", "model_for", "spend_of"]
