"""Where rlx reasons about quota, models and cost for a Kimi-backed Claude Code slot.

A Kimi-backed slot (``claude_provider``: the marker's ``provider`` field) is a Claude Code slot
whose requests go to Kimi Code's Anthropic-compatible endpoint and draw on the owner's Kimi Code
membership. Everything here answers for such a slot what Anthropic's answers would get wrong:

**Usage** (:func:`usage`). Kimi Code's own CLI reads ``GET {base}/coding/v1/usages`` (rolling
5-hour, weekly on legacy plans, monthly), as ratios used and reset times. It answers a Kimi Code
Console key too: measured 2026-12-03 with the owner's dev key (global region), HTTP 200 with
``usages.limit_5h``, ``limit_month_total`` and ``limit_month_code`` (``used_ratio``,
``reset_time``), no ``limit_7d`` on that plan, beside a ``limits`` list this reader leaves alone.
So a valid key is read: a 401, or a 403 whose body is Kimi's own authentication error, is a key
Kimi refuses (:data:`KEY_REFUSED`, cause ``key_refused``): revoked or wrong, re-added to fix, and
never room. A 403 in which Kimi says the subscription "does not have access to Kimi Code" says
the key is good and the account's plan has no Kimi Code (:data:`PLAN_REFUSED`, cause
``plan_refused``: measured 2026-12-13 on a Kimi Business account's ``POST /v1/messages``), which
no new key mends. Kimi's other 403s took the key and answered nothing (:data:`TURNED_AWAY`,
cause ``turned_away``): readings not taken, held against nothing. Kimi's own words go
with each (:func:`kimi_words`: capped, cleaned, the key never in them). A 403 from the edge in
front of Kimi (Cloudflare answers one to a request with no ``User-Agent``, measured 2026-12-03:
every request here sends one), a 5xx, a timeout or no network is a reading not taken now; an
opted-in slot with no limit mark in force then counts as having room
(``services.claude_accounts.headroom_decision``), as it does for a 404 or an answer with no
window this reader knows, the plain note :data:`NOT_REPORTED` that leaves the slot's limits to
the errors its sessions hit. Never Anthropic's numbers, never a 0 % nobody read. Every request
to Kimi, the add command's key check among them, is :func:`ask`'s: one header set, one timeout,
one reading of the answer (:class:`KimiAnswer`).

**Limits** (:func:`limit_window`). A Kimi quota error reaches Claude Code as an HTTP 429 whose
``error.type`` is ``exceeded_current_quota_error``. Claude Code 2.1.335, run against a stand-in
answering with Kimi's body (2026-12-02), retried it, then fired ``StopFailure`` with ``error:
"rate_limit"`` and ``last_assistant_message: "API Error: Request rejected (429) · You've reached
your 5-hour usage limit. Your quota will reset when the current 5-hour window ends. …"``, and
wrote the same text to the transcript as an ``isApiErrorMessage`` line with ``error:
"rate_limit"``. The three wordings are Kimi's error reference's
(https://www.kimi.com/code/docs/en/kimi-code/error-reference.html). None names a time: the reset
is the window's own reading when one is on record, else the most the window can still run
(:data:`WINDOW_BOUNDS`: five hours, seven days, and for a monthly quota, which refreshes with a
billing cycle only the owner knows, 31 days, lifted early by a reading that shows the month
under 100 %: ``services.claude_accounts``).

**Models and effort** (:func:`model_for`, :func:`effort_for`). Only Kimi's ids reach Kimi: an id
it does not know silently falls back to another model without thinking, and K3.1 Pro refuses a
request with thinking off. rlx's own choices speak in Claude Code's tiers (``opus``, ``sonnet``,
a ladder's rung), which Kimi's own Claude Code setup pins to the slot's model, and map so; a full
Anthropic id is a specific model this slot cannot run, and is refused with a plain message. An id
Kimi retired (:data:`RETIRED`: K3's, on 2026-12-18) runs the id Kimi names in its place, and the
launch says so (:func:`retired_said`); an error of Kimi's that refuses one names the fix
(:func:`retired_fix`).

**Cost** (:data:`INCLUDED`). Requests on a Kimi Code key are billed as "Membership subscription
(quota included)" (Kimi Code FAQ, https://www.kimi.com/code/docs/en/faq.html, read 2026-12-02),
and the Kimi Code model ids are not the Open Platform's (``kimi-k3.1-pro``), whose price tables
render no rows to a reader (platform.kimi.ai/docs/pricing/chat, 2026-12-02). So their tokens are
never priced, least of all at Claude's prices: they are counted and said to be included in the
Kimi plan.
"""

from __future__ import annotations

import contextlib
import json
import re
import stat
import sys
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Literal

from pydantic import TypeAdapter

from aisquare.core import paths
from aisquare.core.agent_adapters import claude_provider as provider_core
from aisquare.core.agent_adapters.claude_provider import (
    CONTEXT_WINDOWS,
    KEY_FLAW_WORDS,
    LABEL,
    LONG_CONTEXT_MODEL,
    SlotProvider,
    api_base,
    host,
    key_file_flaw,
    provider_of,
    read_key,
)
from aisquare.core.agent_adapters.types import UsageFetch
from aisquare.models import (
    MONTH_WINDOW,
    SESSION_MINUTES,
    SESSION_WINDOW,
    WEEK_MINUTES,
    WEEK_WINDOW,
    ClaudeAccount,
    ClaudeUsage,
    UsageCause,
    UsageWindow,
)

# --- usage -------------------------------------------------------------------------------------

USAGES_PATH: Final = "/usages"
"""Under :attr:`SlotProvider.api_base`: ``https://api.kimi.ai/coding/v1/usages``."""
MODELS_PATH: Final = "/models"
TIMEOUT_SECONDS: Final = 10.0
"""How long one request to Kimi may take (:func:`ask`): a usage read, the doctor's, the add
command's key check alike."""

NOT_REPORTED: Final = "Kimi's usage endpoint has no figures for this key"
"""What a slot shows in place of figures when ``/usages`` has none for its key (a 404, an answer
with no window this reader knows): its limits come from the errors its sessions hit (a limit
mark), never from a number nobody read."""

KEY_REFUSED: Final = "Kimi refused the slot's key"
"""Why a slot whose key Kimi refuses (a 401, a 403 that is Kimi's authentication error) has no
figures: revoked or wrong, so every request on it would fail the same way."""

PLAN_REFUSED: Final = "Kimi says the account's plan has no Kimi Code access"
"""Why a slot whose account Kimi will not serve Kimi Code to (:func:`plan_refused`) has no
figures: the key is good, the plan is not, so every request on it fails the same way until the
plan changes. Never "refused the key": a new key on the same plan fails alike."""

TURNED_AWAY: Final = "Kimi took the key and would not answer"
"""Why a slot has no figures, or the doctor no model list, when Kimi answers a 403 of its own
that neither refuses the key nor says the plan has no Kimi Code (:func:`turned_away`):
membership it could not verify just then, a model or context length the plan lacks. Kimi's
words say which; nothing is held against the key or the slot."""

PLAN_FIX: Final = (
    "move the Kimi account to a plan that includes Kimi Code (from Plus up; a Kimi Business "
    "member needs a seat that includes it, which the workspace's admin assigns)"
)
"""What mends :data:`PLAN_REFUSED`: a plan or seat with Kimi Code, never a new key."""

MONTH_MINUTES: Final = 30 * 24 * 60
"""Kimi's monthly quota as a window: a billing cycle, about thirty days."""

_WINDOWS: tuple[tuple[tuple[str, ...], str, int], ...] = (
    (("limit_5h",), SESSION_WINDOW, SESSION_MINUTES),
    (("limit_7d",), WEEK_WINDOW, WEEK_MINUTES),
    (("limit_month_total", "limit_month_code"), MONTH_WINDOW, MONTH_MINUTES),
)
"""``usages``' keys (Kimi Code CLI's ``packages/oauth/src/managed-usage.ts``) per window, the
fuller of two keys of one window winning: the month's total quota and its coding share."""

_NOT_THERE: Final = 404
"""What ``/usages`` answers where it reports nothing (the CLI's own reader says "Usage endpoint
not available" for a 404): :data:`NOT_REPORTED`."""

_AUTH_ERRORS: frozenset[str] = frozenset(
    {
        "invalid_authentication_error",  # a wrong key's 401 (measured 2026-12-03)
        "authentication_error",
        "invalid_api_key",
    }
)
"""The ``error.type`` words of Kimi's (and the Anthropic-compatible) authentication refusals.
Never a permission error's (``permission_error`` on Kimi's Anthropic path,
``permission_denied_error`` on its OpenAI path, board seq 16548): a 403 so typed comes after
Kimi took the key, and is the plan's (:func:`plan_refused`) or a reading not taken."""

_NO_KIMI_CODE = re.compile(r"\bdoes\s+not\s+have\s+access\s+to\s+kimi\s+code\b", re.IGNORECASE)
"""The words of the 403 Kimi answers a good key whose plan has no Kimi Code (measured
2026-12-13, ``POST /v1/messages`` on a Kimi Business account): "Your current subscription
does not have access to Kimi Code right now. …", typed ``permission_error`` there and
``permission_denied_error`` on the OpenAI path. Only these words: Kimi's other 403s
(https://www.kimi.com/code/docs/en/kimi-code/error-reference.html, read 2026-12-13) say a
model or a context length is not on the plan, which has Kimi Code, or that Kimi is "unable to
verify your membership benefits at this time", which it asks to retry."""


def kimi_error(body: Any) -> tuple[str | None, str | None] | None:
    """The error in ``body``: its ``error.type`` (lowered) and ``error.message`` as sent, either
    ``None`` when absent; ``None`` for a body that is no Kimi error at all, an HTML page or the
    edge's ``cloudflare_error`` JSON. Only a type says an error is Kimi's own: any proxy answers
    ``{"message": "Forbidden"}``, and may give that a ``type`` of its own beside it (#1041)."""
    try:
        payload = json.loads(body)
    except (TypeError, ValueError):
        return None  # an HTML block page: the edge's, not Kimi's
    if not isinstance(payload, dict) or payload.get("cloudflare_error"):
        return None
    error = payload.get("error")
    source = error if isinstance(error, dict) else payload
    kind = error.get("type") if isinstance(error, dict) else None
    message = source.get("message")
    if not isinstance(message, str) and isinstance(error, str):
        message = error  # {"error": "…"}: the words alone
    return (
        kind.strip().lower() if isinstance(kind, str) else None,
        message if isinstance(message, str) else None,
    )


def plan_refused(status: int, body: Any) -> bool:
    """Whether a Kimi answer ``status``/``body`` says the account's plan has no Kimi Code: a 403
    that is Kimi's own (not the edge's) in the words Kimi says it with (:data:`_NO_KIMI_CODE`),
    whichever path typed it. The key was taken; a new one on the same plan fails alike."""
    if status != 403:
        return False
    found = kimi_error(body)
    return found is not None and bool(found[1] and _NO_KIMI_CODE.search(found[1]))


def key_refused(status: int, body: Any) -> bool:
    """Whether a Kimi answer ``status``/``body`` refuses the key itself: any 401, and a 403 whose
    body is Kimi's own authentication error (:data:`_AUTH_ERRORS`) and no plan's
    (:func:`plan_refused`). A permission 403 comes after the key was taken, and a 403 from the
    edge in front of Kimi (Cloudflare's ``cloudflare_error``, an HTML page) says nothing of the
    key: neither is a refusal."""
    if status == 401:
        return True
    if status != 403 or plan_refused(status, body):
        return False
    found = kimi_error(body)
    return found is not None and found[0] in _AUTH_ERRORS


def turned_away(status: int, body: Any) -> bool:
    """Whether a Kimi answer ``status``/``body`` is Kimi's own 403 that is neither a refused key
    (:func:`key_refused`) nor a plan without Kimi Code (:func:`plan_refused`): Kimi's other
    permission errors, which come after it took the key, each with its ``error.type``. Never the
    edge's 403 (Cloudflare's JSON, an HTML page) nor a company proxy's JSON without one, which
    say nothing of the key: Kimi may never have seen it (#1041)."""
    found = kimi_error(body) if status == 403 else None
    if found is None or not found[0]:
        return False
    return not plan_refused(status, body) and not key_refused(status, body)


WORDS_CAP: Final = 200
"""The most of Kimi's own words rlx relays (:func:`kimi_words`)."""

REDACTED: Final = "[the key]"
"""What stands in Kimi's words where they echoed the key."""

_KEYLIKE = re.compile(r"sk-[A-Za-z0-9._-]{12,}")
"""A token spelled like a Kimi key (``sk-kimi-…``), redacted wherever Kimi's words carry one,
whether or not it is the key sent."""

KEY_PIECE: Final = 12
"""The shortest run of the key's characters that Kimi's words may not carry in any form
(:func:`_carries_key`)."""


def _carries_key(text: str, key: str) -> bool:
    """Whether ``text`` still holds :data:`KEY_PIECE` characters of ``key`` in a row once its
    whitespace is gone and case is folded: an echo split by a line break, or upper-cased, that
    neither redaction matched whole."""
    flat, folded = "".join(text.split()).casefold(), key.casefold()
    size = min(KEY_PIECE, len(folded))
    return any(folded[at : at + size] in flat for at in range(len(folded) - size + 1))


def kimi_words(body: Any, key: str | None = None) -> str | None:
    """Kimi's own message in ``body`` (:func:`kimi_error`) as rlx may say it: control and format
    characters dropped, ``key`` (and any token spelled like a key) redacted to :data:`REDACTED`,
    whitespace folded, capped at :data:`WORDS_CAP` characters. ``None`` when Kimi said nothing
    readable (an edge's page is never relayed), and when a piece of ``key`` survives both
    redactions, split by whitespace or in another case (:func:`_carries_key`): then nothing of
    Kimi's is said. The characters go first, so no format character hidden inside an echoed key
    keeps it from being matched, and the cap last, so no cut leaves a piece of the key a
    redaction would have caught whole."""
    import unicodedata

    found = kimi_error(body)
    raw = found[1] if found is not None else None
    if not raw:
        return None
    # A line break or a tab is a space; every other control or format character (an escape
    # sequence's ESC, a bidi override) goes, so none can rewrite the terminal it is shown on.
    text = "".join(
        " " if ch.isspace() else ch
        for ch in raw
        if ch.isspace() or not unicodedata.category(ch).startswith("C")
    )
    if key:
        text = text.replace(key, REDACTED)
    text = " ".join(_KEYLIKE.sub(REDACTED, text).split())
    if not text or (key and _carries_key(text, key)):
        return None
    return text if len(text) <= WORDS_CAP else text[: WORDS_CAP - 1].rstrip() + "…"


def quoted(words: str | None) -> str:
    """``: Kimi said "…"`` after a reading's own words, or nothing when Kimi said none."""
    return f': Kimi said "{words}"' if words else ""


Reading = Literal[
    "answered", "refused", "plan_refused", "turned_away", "not_there", "rate_limited", "unreadable"
]
"""What one answer from Kimi says (:attr:`KimiAnswer.reading`)."""


def request_headers(key: str) -> dict[str, str]:
    """THE headers of a request to Kimi on ``key``: the key both ways, as Claude Code sends it
    through a slot's key helper, and a ``User-Agent`` (without one, Cloudflare in front of Kimi
    answers 403 itself, measured 2026-12-03)."""
    from aisquare.core.version import __version__

    return {
        "Authorization": f"Bearer {key}",
        "x-api-key": key,
        "Accept": "application/json",
        "User-Agent": f"aisquare-cli/{__version__}",
    }


class HeaderRefused(ValueError):
    """The HTTP client would not put the request's headers on the wire (a key with a line
    break inside, which :func:`read_key` never returns). Stands in for the
    client's own error, whose words quote the header, the key with it (tester's S3 on #784):
    this one's words are fixed and it carries nothing of the original."""

    def __init__(self) -> None:
        super().__init__("the HTTP client refused a request header (the key's shape)")


@dataclass(frozen=True)
class KimiAnswer:
    """One request to Kimi as :func:`ask` left it: the URL asked, the status and body when Kimi
    (or the edge in front of it) answered, else the error that kept it from answering."""

    url: str
    status: int | None
    body: bytes = b""
    error: BaseException | None = None

    @property
    def host(self) -> str:
        """Where it was asked, for words (``api.kimi.ai``)."""
        return host(self.url)

    @property
    def reading(self) -> Reading:
        """THE reading of a Kimi answer (R1's B2, decided on board seq 31309), the same for a
        usage read, the doctor and the add command's key check: ``answered`` (2xx);
        ``refused``, the key itself (:func:`key_refused`: a 401, or a 403 that is Kimi's own
        authentication error); ``plan_refused``, the key taken and the account's plan without
        Kimi Code (:func:`plan_refused`: a 403 in Kimi's words for that); ``turned_away``, the
        key taken and the request not answered (:func:`turned_away`: Kimi's other 403s, a model
        not on the plan, membership it could not verify just then); ``not_there`` (404: nothing
        kept at that path for this key); ``rate_limited`` (429); and ``unreadable`` for
        everything else, nothing said of the key: no answer (no network, a timeout, TLS), an
        edge's or a proxy's 403, a 5xx."""
        status = self.status
        if status is None:
            return "unreadable"
        if 200 <= status < 300:
            return "answered"
        if plan_refused(status, self.body):
            return "plan_refused"
        if key_refused(status, self.body):
            return "refused"
        if turned_away(status, self.body):
            return "turned_away"
        if status == _NOT_THERE:
            return "not_there"
        if status == 429:
            return "rate_limited"
        return "unreadable"

    def words(self, key: str | None = None) -> str | None:
        """Kimi's own words in it (:func:`kimi_words`, ``key`` redacted): none for a 403 that is
        not known to be Kimi's, whose words are a proxy's (#1041)."""
        if self.status == 403 and self.reading == "unreadable":
            return None
        return kimi_words(self.body, key)


def ask(base_url: str, path: str, key: str, *, fetch: UsageFetch) -> KimiAnswer:
    """THE request to Kimi for a region at ``base_url``, its Claude-style base (``…/coding``):
    :func:`ask_api` under its API base."""
    return ask_api(api_base(base_url), path, key, fetch=fetch)


def ask_api(api: str, path: str, key: str, *, fetch: UsageFetch) -> KimiAnswer:
    """THE request to Kimi: ``GET`` ``path`` under the API base ``api`` (``…/coding/v1``:
    :data:`USAGES_PATH`, :data:`MODELS_PATH`, ``/me``) with :func:`request_headers` and
    :data:`TIMEOUT_SECONDS`, through ``fetch``, on ``key``: a Console key (a Kimi-backed slot's)
    or a Kimi Code CLI login's OAuth access token (``core.kimi_accounts``), both a bearer.
    What came back, or what kept it from coming (an ``OSError``: the network, TLS, a timeout;
    or the HTTP layer's own failure), as a :class:`KimiAnswer`. ``fetch`` is the service's GET
    (``services.claude_accounts.http_get``) or a test's fake: core opens no socket. The key is
    sent and never said."""
    # Here, not at module scope: http.client pulls in ssl, which the import-cost ratchet keeps
    # out of a plain `rlx` start (tests/test_iam_single_reader.py). Only a request needs it.
    import http.client

    url = api.rstrip("/") + path
    try:
        answer = fetch(url, request_headers(key), TIMEOUT_SECONDS)
    except (OSError, http.client.HTTPException) as exc:
        return KimiAnswer(url, None, error=exc)
    except ValueError:
        # http.client's "Invalid header value b'Bearer …'": unreadable, and never its words,
        # which carry the key (UnicodeEncodeError, a ValueError, names the character only, but
        # is dropped the same). A fresh error, raised nowhere, so nothing chains the original.
        return KimiAnswer(url, None, error=HeaderRefused())
    return KimiAnswer(url, int(answer[0]), bytes(answer[1]))


def _when(raw: Any) -> datetime | None:
    """A reset as Kimi sends it: an ISO time, or seconds (or milliseconds) since the epoch."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int | float) and raw > 0:
        seconds = raw / 1000 if raw > 10**11 else raw
        try:
            return datetime.fromtimestamp(seconds, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(raw, str) and raw.strip():
        text = raw.strip()
        if text.isdigit():
            return _when(int(text))
        try:
            when = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        return when if when.tzinfo is not None else when.replace(tzinfo=UTC)
    return None


def _percent(raw: Any) -> float | None:
    """``used_ratio`` (0-1) as percent USED, clamped to 0-100."""
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return None
    return min(100.0, max(0.0, float(raw) * 100.0))


def windows_in(payload: Mapping[str, Any]) -> tuple[UsageWindow, ...]:
    """The windows a ``/usages`` answer holds, each only where it says something: a legacy
    plan has a week, a new one none (Kimi Code membership page)."""
    usages = payload.get("usages")
    if not isinstance(usages, dict):
        return ()
    found: list[UsageWindow] = []
    for keys, name, minutes in _WINDOWS:
        percent: float | None = None
        resets: datetime | None = None
        for key in keys:
            raw = usages.get(key)
            if not isinstance(raw, dict):
                continue
            used = _percent(raw.get("used_ratio"))
            if used is not None and (percent is None or used > percent):
                percent = used
                resets = _when(raw.get("reset_time")) or resets
            elif resets is None:
                resets = _when(raw.get("reset_time"))
        if percent is not None or resets is not None:
            found.append(
                UsageWindow(name=name, minutes=minutes, used_percent=percent, resets_at=resets)
            )
    return tuple(found)


def _unread(cause: UsageCause, reason: str, now: datetime | None) -> ClaudeUsage:
    return ClaudeUsage(available=False, reason=reason, cause=cause, fetched_at=now)


NO_KEY: Final = "no Kimi Code key in the slot"
"""Why a slot whose key file is missing or empty reads no usage, and signs no request."""


def key_file_reason(provider: SlotProvider) -> str:
    """Why the slot has no key to send: none there (:data:`NO_KEY`), or a file that is not one
    key (:data:`KEY_FLAW_WORDS`). The usage read's reason, and the Accounts page's and
    ``accounts usage``'s for a slot that is not signed in (#106: never Claude Code's "no
    credentials file")."""
    flaw = key_file_flaw(provider)
    if flaw is None or flaw in ("missing", "empty"):
        return NO_KEY
    return f"the slot's Kimi Code key file {KEY_FLAW_WORDS[flaw]}"


REKEY_FIX: Final = "re-add the key: {program} accounts add --kimi --slot {slot}"
"""The one way to give a Kimi slot a good key, as the doctor's rows and a key file's reason say
it, and as the shell's usage fix does (``services.claude_accounts.USAGE_FIXES[key_refused]``):
plain ``accounts add`` starts an Anthropic sign-in (R2 S6 on #109)."""


REKEY_IN_APP: Final = "replace its key on the Accounts page"
"""asq's way to the same new key, which names no command (R13)."""


def rekey_fix(slot: int | None) -> str:
    """:data:`REKEY_FIX` for ``slot`` (``<slot>`` when not known), in the program's own word, at
    a shell; :data:`REKEY_IN_APP` in asq (``program.shell_advice``)."""
    from aisquare.core import program

    return program.shell_advice(
        REKEY_FIX.format(program=program.word(), slot="<slot>" if slot is None else slot),
        REKEY_IN_APP,
    )


def usage(
    provider: SlotProvider, *, now: datetime | None, fetch: UsageFetch, slot: int | None = None
) -> ClaudeUsage:
    """The slot's Kimi windows from ``GET {api_base}/usages``, or why there are none.

    The key goes to Kimi's endpoint alone, by :func:`ask` (through ``fetch``, the service's
    GET: core opens no socket), and into no reason. A Console key is answered (HTTP 200,
    measured 2026-12-03), so a refusal of the key is :data:`KEY_REFUSED` (cause
    ``key_refused``); the rest of the answer is read as :func:`usage_from` reads it."""
    key = read_key(provider)
    if key is None:
        said = key_file_reason(provider)
        if said == NO_KEY:
            return _unread(UsageCause.token_missing, said, now)
        return _unread(
            UsageCause.token_missing, f"{said}: nothing was sent — {rekey_fix(slot)}", now
        )
    answer = ask(provider.base_url, USAGES_PATH, key, fetch=fetch)
    return usage_from(
        answer, now=now, refused=UsageCause.key_refused, refused_words=KEY_REFUSED, key=key
    )


def usage_from(
    answer: KimiAnswer,
    *,
    now: datetime | None,
    refused: UsageCause,
    refused_words: str,
    key: str | None = None,
) -> ClaudeUsage:
    """THE reading of a ``/usages`` answer (:attr:`KimiAnswer.reading`), the same for a
    Kimi-backed Claude Code slot's key (:func:`usage`) and a Kimi Code CLI slot's login
    (``core.kimi_accounts.usage``), which differ only in what a refusal is: ``refused``, said
    as ``refused_words``. A plan without Kimi Code is :data:`PLAN_REFUSED` (cause
    ``plan_refused``), each with Kimi's words (:func:`kimi_words`, ``key`` redacted from them:
    the key or access token sent); a 404, or an answer with no window, is
    :data:`NOT_REPORTED` (cause ``not_reported``). A 429 is a wait, as on Anthropic's endpoint;
    Kimi's other 403s (:data:`TURNED_AWAY`, cause ``turned_away``), an edge's 403, a 5xx or no
    answer is a reading not taken now, said as what it is (with Kimi's words when it gave
    some)."""
    reading, status = answer.reading, answer.status
    if status is None:
        return _unread(
            UsageCause.unreachable,
            f"could not reach Kimi's usage endpoint ({type(answer.error).__name__})",
            now,
        )
    words = quoted(answer.words(key)) if status != 200 else ""
    if reading == "refused":
        return _unread(refused, f"{refused_words} (HTTP {status}){words}", now)
    if reading == "plan_refused":
        return _unread(UsageCause.plan_refused, f"{PLAN_REFUSED} (HTTP {status}){words}", now)
    if reading == "turned_away":
        return _unread(UsageCause.turned_away, f"{TURNED_AWAY} (HTTP {status}){words}", now)
    if reading == "not_there":
        return _unread(UsageCause.not_reported, NOT_REPORTED, now)
    if reading == "rate_limited":
        return ClaudeUsage(
            available=False,
            reason="HTTP 429 from Kimi's usage endpoint — rate-limited",
            cause=UsageCause.rate_limited,
            rate_limited=True,
            fetched_at=now,
        )
    if status != 200:
        # An edge's or a proxy's 403 (no word of Kimi's), a 5xx: no reading now, the next read
        # asks again. Kimi's words, when it gave some, say why.
        return _unread(
            UsageCause.http_error, f"HTTP {status} from Kimi's usage endpoint{words}", now
        )
    try:
        payload = json.loads(answer.body)
    except ValueError:
        return _unread(UsageCause.bad_answer, "Kimi's usage endpoint did not answer with JSON", now)
    found = windows_in(payload) if isinstance(payload, dict) else ()
    if not found:
        # An answer with no window this reader knows is no reading: said as the plain note,
        # never as 0 %.
        return _unread(UsageCause.not_reported, NOT_REPORTED, now)
    return ClaudeUsage(available=True, windows=found, fetched_at=now)


def _kimi(account: ClaudeAccount) -> SlotProvider | None:
    """``account``'s provider when it is Kimi's, else ``None``: what is read here (``/usages``,
    ``/me``, Kimi's models and its doctor checks) is Kimi's alone, never another provider's."""
    provider = provider_of(account)
    return provider if provider is not None and provider.name == provider_core.KIMI else None


def account_usage(
    account: ClaudeAccount, *, now: datetime | None, fetch: UsageFetch
) -> ClaudeUsage | None:
    """:func:`usage` for a Kimi-backed ``account``; ``None`` for any other, whose reader is its
    own (``ClaudeCodeAccounts.usage``). A reading Kimi answered also refreshes the slot's plan
    tier when it is a day old (:func:`refresh_plan`): the one other request a usage read makes,
    at most once a day per key."""
    provider = _kimi(account)
    if provider is None:
        return None
    reading = usage(provider, now=now, fetch=fetch, slot=account.slot)
    if reading.available:
        refresh_plan(account, provider, now=now, fetch=fetch)
    return reading


# --- the plan tier (#106) ----------------------------------------------------------------------

ME_PATH: Final = "/me"
"""Under :attr:`SlotProvider.api_base`: ``https://api.kimi.ai/coding/v1/me``. It answers a Kimi
Code Console key (measured 2026-12-04 with the owner's dev key, global region: HTTP 200 with
``user_level`` 30 and ``user_level_name`` ``Ultra``), beside the person's email, nickname, ids
and avatar, none of which rlx reads past the answer: :func:`plan_tier` takes the level's name
alone."""

PLAN_FILE: Final = "kimi-plan.json"
"""In the slot's folder (``config_dir``), beside its key: the tier ``/me`` named, the digest of
the key it named it for, and when. Removed with the slot."""

PLAN_MAX_AGE: Final = timedelta(days=1)
"""How long a tier read (or a ``/me`` that named none) stands before a usage read asks again: a
membership changes by the month, and every request draws on nothing but Kimi's patience."""

_TIER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .+-]{0,23}")
"""A level name as the plan cell shows it (``Ultra``, ``Allegretto``): a word or two, never a
sentence or a markup string. Anything else is no tier."""


def plan_tier(provider: SlotProvider, key: str, *, fetch: UsageFetch) -> str | None:
    """The membership tier ``GET {api_base}/me`` names (``user_level_name``), or ``None`` when it
    answered nothing usable: not 200, not JSON, no name, a name the plan cell would not show.
    Nothing else of the answer is read, kept or said."""
    answer = ask(provider.base_url, ME_PATH, key, fetch=fetch)
    if answer.status != 200:
        return None
    try:
        payload = json.loads(answer.body)
    except ValueError:
        return None
    name = payload.get("user_level_name") if isinstance(payload, dict) else None
    if not isinstance(name, str) or not _TIER_NAME.fullmatch(name.strip()):
        return None
    return name.strip()


@dataclass(frozen=True)
class PlanRead:
    """What :data:`PLAN_FILE` holds: the tier (``None`` when ``/me`` named none), the digest of
    the key it was read for, and when."""

    tier: str | None
    digest: str
    read_at: datetime


def read_plan(account: ClaudeAccount) -> PlanRead | None:
    """The slot's :data:`PLAN_FILE`, or ``None`` when there is none or it cannot be read."""
    try:
        found = json.loads((account.config_dir / PLAN_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(found, dict):
        return None
    tier, digest, when = found.get("tier"), found.get("digest"), _when(found.get("read_at"))
    if not isinstance(digest, str) or when is None:
        return None
    return PlanRead(tier if isinstance(tier, str) else None, digest, when)


def _key_digest(account: ClaudeAccount) -> str | None:
    """The slot's key digest, the one its readings are cached under (``provider_fingerprint``)."""
    from aisquare.core.claude_accounts import provider_fingerprint

    return provider_fingerprint(account)


def refresh_plan(
    account: ClaudeAccount, provider: SlotProvider, *, now: datetime | None, fetch: UsageFetch
) -> None:
    """Ask ``/me`` for the slot's tier when :data:`PLAN_FILE` is missing, older than
    :data:`PLAN_MAX_AGE`, or was read for another key (a re-key may be another membership), and
    write what it named. A ``/me`` that named nothing is written too, so it is asked again a day
    later, not at every read; a file that cannot be written is asked again at the next read."""
    digest = _key_digest(account)
    key = read_key(provider)
    if digest is None or key is None:
        return
    moment = now or datetime.now(UTC)
    kept = read_plan(account)
    if kept is not None and kept.digest == digest and moment - kept.read_at < PLAN_MAX_AGE:
        return
    from aisquare.core import atomic

    record = {"tier": plan_tier(provider, key, fetch=fetch), "digest": digest}
    record["read_at"] = moment.astimezone(UTC).isoformat()
    with contextlib.suppress(OSError):
        atomic.write_replacing(account.config_dir / PLAN_FILE, json.dumps(record), durable=False)


def tier_label(tier: str | None) -> str:
    """How a Kimi Code membership tier reads in a plan column: ``Kimi Ultra`` for the ``Ultra``
    ``/me`` names (a tier already starting with "Kimi" as it is), ``Kimi Code`` for none. One
    wording for a Kimi-backed Claude Code slot (:func:`plan_label`) and a Kimi Code CLI slot
    (``core.kimi_accounts``), so the two read alike side by side (#112)."""
    if tier is None:
        return "Kimi Code"
    return tier if tier.lower().startswith("kimi") else f"Kimi {tier}"


def plan_label(account: ClaudeAccount) -> str:
    """What a Kimi-backed slot's plan reads: ``Kimi Ultra``, the tier ``/me`` named for its
    current key, or ``Kimi`` (``claude_provider.SERVICE``) when none was named, or was named for a
    key the slot no longer has. Read from :data:`PLAN_FILE` alone: no request."""
    kept = read_plan(account)
    if kept is None or kept.tier is None or kept.digest != _key_digest(account):
        return provider_core.SERVICE
    return tier_label(kept.tier)


# --- limits ------------------------------------------------------------------------------------

_LIMIT = re.compile(
    r"reached your\s+(?:(?P<session>5-hour)|(?P<weekly>weekly(?:\s*\(7-day\))?)"
    r"|(?P<monthly>monthly))\s+usage limit",
    re.IGNORECASE,
)
"""Kimi's three quota messages (error reference): ``You've reached your 5-hour usage limit.``,
``… weekly (7-day) usage limit.``, ``… monthly usage limit for this billing cycle.``"""

SESSION: Final = "session"
WEEKLY: Final = "weekly"
MONTHLY: Final = "monthly"
"""The windows a Kimi limit names, as a limit mark keeps them (``session`` as Claude Code's
five-hour window is kept, so a mark of either reads alike)."""

WINDOW_BOUNDS: Mapping[str, timedelta] = {
    SESSION: timedelta(hours=5),
    WEEKLY: timedelta(days=7),
    MONTHLY: timedelta(days=31),
}
"""The most a window hit now can still run: its own length. Kimi names no reset in the message,
so with no reading on record the row waits this long at most. A monthly quota refreshes with
the billing cycle, whose date only the owner knows: the longest month bounds it, and a reading
that shows the month under 100 % lifts its mark sooner (``services.claude_accounts``)."""

READING_WINDOWS: Mapping[str, str] = {
    SESSION: SESSION_WINDOW,
    WEEKLY: WEEK_WINDOW,
    MONTHLY: MONTH_WINDOW,
}
"""A limit's window → the :class:`UsageWindow` of a reading that says when it resets."""


def limit_window(text: str | None) -> str | None:
    """The window a Kimi quota message names (:data:`SESSION`, :data:`WEEKLY`,
    :data:`MONTHLY`), or ``None`` for any other text: a concurrency or overload 429 is a
    throttle Claude Code retries, not a quota."""
    match = _LIMIT.search(text or "")
    if match is None:
        return None
    return next(name for name in (SESSION, WEEKLY, MONTHLY) if match.group(name))


def read_reset(
    window: str, *, now: datetime, reading: ClaudeUsage | None = None
) -> datetime | None:
    """The reset ``reading`` gives for a Kimi ``window`` limit, when it is ahead of ``now``;
    ``None`` when it gives none."""
    named = READING_WINDOWS.get(window)
    if reading is None or named is None:
        return None
    found = reading.window(named)
    if found is None or found.resets_at is None or found.resets_at <= now:
        return None
    return found.resets_at


def limit_reset(
    window: str, *, now: datetime, reading: ClaudeUsage | None = None
) -> datetime | None:
    """When a Kimi ``window`` limit hit at ``now`` lifts: the reading's own reset for that window
    (:func:`read_reset`), else :data:`WINDOW_BOUNDS`' bound, so every Kimi limit leaves a mark
    to wait out (a monthly one 31 days at most); ``None`` only for a window that is no Kimi
    one."""
    read = read_reset(window, now=now, reading=reading)
    if read is not None:
        return read
    bound = WINDOW_BOUNDS.get(window)
    return now + bound if bound is not None else None


BILLING_CYCLE: Final = "resets with the billing cycle"
"""What a monthly Kimi limit's line says of its reset: Kimi's own words for when it lifts."""


# --- automatic selection ---------------------------------------------------------------------

AUTO_FIELD: Final = "provider_auto"
"""The marker's ``provider_auto``: ``true`` once the owner opted a Kimi-backed slot, or a Kimi Code
CLI one (decision 100), into automatic selection (``accounts enable``). Absent on a new slot,
which only a flag, a role binding or a default runs: a Kimi plan's quota is no Anthropic plan's,
and a pick that does not know it would spend it. Beside the ``provider`` record, not in it:
replacing the slot's key (``accounts add --kimi --slot``) writes that record afresh and keeps
the rest of the marker, so the owner's choice outlives a new key."""

AGAIN_FIELD: Final = "provider_auto_without_switch"
"""Beside :data:`AUTO_FIELD` on a Kimi Code CLI slot's marker: opted in by 0.10.8 or later, where
Kimi Code is there without a switch. An earlier rlx wrote :data:`AUTO_FIELD` alone, and its
``experimental.kimi`` could be off since: :func:`enabled_before`."""


def auto_selectable(account: ClaudeAccount) -> bool:
    """Whether an automatic pick (headroom, rank order, a hand-over) may take ``account``:
    every slot that needs no opt-in (an Anthropic-backed one, a Codex one), and one the owner
    opted in (``core.claude_accounts.needs_opt_in``): another provider's Claude Code slot (a
    Kimi-backed one, an Amazon Ergo one: its plan or its bill is no Anthropic plan's) or a Kimi
    Code CLI one. Of those, one an earlier rlx opted in (:func:`enabled_before`) only where that
    rlx had Kimi Code switched on: with the switch off it was in no pick, and the update that
    took the switch away is no word of its owner's."""
    from aisquare.core.claude_accounts import needs_opt_in

    if not needs_opt_in(account):
        return True
    opted, _ = _opt_in(account)
    return opted and (not enabled_before(account) or old_switch_on())


def enabled_before(account: ClaudeAccount) -> bool:
    """Whether ``account`` is a Kimi Code CLI slot that a release before 0.10.8 opted in, and no
    one has since."""
    from aisquare.core.kimi_accounts import AGENT

    return account.agent == AGENT and _opt_in(account) == (True, False)


def old_switch_on() -> bool:
    """Whether the user's config holds ``experimental.kimi`` as on, the switch Kimi Code had until
    0.10.8. Read for a slot of :func:`enabled_before` alone; its variable, which a shell may have
    set or not, is not asked."""
    from aisquare.core.parsed_files import parsed_or

    return parsed_or(paths.config_path(), _switched_on, False)


def _switched_on(path: Any, text: str) -> bool:
    """:func:`old_switch_on` of a config's ``text``: what the releases that had the switch read as
    on (``ValueError`` for what they refused)."""
    table = tomllib.loads(text.removeprefix("\ufeff")).get("experimental")
    said = table.get("kimi", False) if isinstance(table, dict) else False
    return TypeAdapter(bool).validate_python(said)


def _opt_in(account: ClaudeAccount) -> tuple[bool, bool]:
    """Whether ``account``'s marker holds :data:`AUTO_FIELD`, and :data:`AGAIN_FIELD`."""
    from aisquare.core.agent_adapters.claude_provider import _marker
    from aisquare.core.parsed_files import parsed_or

    return parsed_or(_marker(account), _opted, (False, False))


def _opted(path: Any, text: str) -> tuple[bool, bool]:
    """:func:`_opt_in` of a marker's ``text``. Defined once: ``core.parsed_files`` keeps
    an answer by its path AND its parse function, so one made per call was never found again
    and left a dead entry in the shared LRU at every call, pushing the slots' ``.claude.json``
    parses out (H1, board seq 31302)."""
    from aisquare.core.parsed_files import json_object

    marker = json_object(path, text)
    return marker.get(AUTO_FIELD) is True, marker.get(AGAIN_FIELD) is True


def set_auto(account: ClaudeAccount, on: bool) -> bool:
    """Record the owner's opt-in (``on``) or opt-out on the marker of a slot that needs one (a
    provider-backed slot, a Kimi Code CLI slot: ``core.claude_accounts.needs_opt_in``), through
    the one locked, atomic marker update (``claude_provider.update_marker``), every other field
    kept, a re-key's among them; ``False`` (nothing written) for any other slot, or a marker
    that is no JSON object when read under the lock. On a Kimi Code CLI slot it is said with
    :data:`AGAIN_FIELD` too; a release before 0.10.8 reads :data:`AUTO_FIELD`, as it did. The
    person's own home (``~/.kimi-code``) is taken on as an account for it, in rlx's own home
    (``core.claude_accounts.take_on_plain_home``), and nothing is written there."""
    from aisquare.core.claude_accounts import needs_opt_in, take_on_plain_home

    if not needs_opt_in(account):
        return False
    from aisquare.core.agent_adapters.claude_provider import update_marker
    from aisquare.core.kimi_accounts import AGENT

    fields = (AUTO_FIELD, AGAIN_FIELD) if account.agent == AGENT else (AUTO_FIELD,)

    def change(data: dict[str, Any]) -> bool:
        for field in fields:
            if on:
                data[field] = True
            else:
                data.pop(field, None)
        return True

    if not account.managed:
        take_on_plain_home(account.agent)
    try:
        return update_marker(account, change)
    except ValueError:
        return False


ENABLED_NOTE: Final = f"it runs on {provider_core.SERVICE}, and is now in automatic selection"
"""What enabling a Kimi-backed slot also did, said after "enabled" by `accounts enable` and
asq's Enable (H1 tester's R1 S10, #31421): the enable is the owner's opt-in."""


def opt_in_hint(account: ClaudeAccount, *, program: str = "rlx", ref: str | None = None) -> str:
    """What the add command ends with: how to let automatic selection take the new slot (a Kimi
    slot's, another provider's, or an agent's whose slots all wait), its kind named as the
    pickers name it, a beta one's mark on it (``Claude Code on Kimi (beta) slot 4``).
    ``ref`` is how a command names it (``services.claude_accounts.ref_for``:
    ``claude-code:5`` where a Codex account holds 5 too, and the bare number is refused);
    its number when not given."""
    name = ref if ref is not None else str(account.slot)
    provider = provider_of(account)
    if provider is not None:
        kind = provider.spec.shown
    else:
        from aisquare.core.agent_adapters import get_adapter, stage_mark_of

        kind = f"{get_adapter(account.agent).label}{stage_mark_of(account.agent)}"
    return (
        f"{kind} slot {account.slot} is out of automatic selection until you opt in: "
        f"{program} accounts enable {name}. --account {name}, a role binding "
        "or a default use it now."
    )


# --- models and effort -------------------------------------------------------------------------

KIMI_IDS: tuple[str, ...] = (
    "k3.1-pro",
    "k3.1-pro[1m]",
    "k3.1-pro-highspeed",
    "kimi-for-coding",
    "kimi-for-coding-highspeed",
)
"""Kimi Code's model ids for third-party tools (https://www.kimi.com/code/docs/en/kimi-code/
models.html, 2026-12), ``k3.1-pro[1m]`` being Claude Code's spelling of K3.1 Pro at 1M context.
Never K3's (:data:`RETIRED`), which Kimi retired on 2026-12-18."""

RETIRED: Mapping[str, str] = provider_core.RETIRED_MODELS
"""Kimi Code ids Kimi has retired, each to the id that runs in its place: ``k3`` and
``k3-256k`` to ``k3.1-pro`` (``claude_provider.RETIRED_MODELS``, Kimi's notice at
:data:`RETIRED_SOURCE`). Still Kimi's by their spelling (:func:`is_kimi_model`), so a session
that ran on one reads and prices as before."""

RETIRED_ON: Final = provider_core.RETIRED_ON
RETIRED_SOURCE: Final = provider_core.RETIRED_SOURCE

THINKING_ONLY: frozenset[str] = frozenset({"k3.1-pro", "k3.1-pro[1m]", "k3.1-pro-highspeed"})
"""K3.1 Pro answers only with thinking on: a request with it off is rejected."""

_CLI_PREFIX: Final = "kimi-code/"
"""Kimi Code CLI's alias prefix (``kimi-code/k3.1-pro``): the same model."""

_TIERS: frozenset[str] = frozenset(
    {"default", "best", "fable", "mythos", "opus", "sonnet", "haiku", "opusplan"}
)
"""Claude Code's model aliases, a tier rather than a model: what ladders, role pins and the Spawn
dialog speak in. Kimi's Claude Code setup pins every tier to the slot's model
(``ANTHROPIC_DEFAULT_*_MODEL``), and so does a launch here."""

_SUFFIX = re.compile(r"\[(?P<size>[^\]]*)\]$")

_KIMI_FAMILY = re.compile(r"^(?:kimi-)?k\d+(?:\.\d+)?(?:-[a-z0-9]+)*$|^kimi-")
"""A Kimi model by its spelling, should Kimi answer with another than the one asked for: the
Open Platform's ``kimi-k3.1-pro``, a ``kimi-…`` alias, a dated ``k3-…``, the ``k2.8-preview``
it falls back to silently. No Anthropic id is spelled so (``claude-…``, or a tier)."""


def is_kimi_model(model: str | None) -> bool:
    """THE answer to "is this model id Kimi's" (the R1 fold): one of :data:`KIMI_IDS`, under any
    context suffix or the CLI's ``kimi-code/`` prefix, or Kimi's spelling of one
    (:data:`_KIMI_FAMILY`). What prices a Kimi model as included, what tells a Kimi session's
    model pins in an environment with no base URL (``services.account_provider.inherited_routing``)
    and what keeps a Kimi pin off the model ladder's check (``core.harness``) all ask this; the
    models a slot may pin (``claude_provider.KIMI_MODELS``) are all Kimi's by it. Beside a base
    URL, the URL decides instead: a model variable spelled so next to an operator's own gateway
    may be that gateway's alias."""
    if not model or not model.strip():
        return False
    lowered = canonical_model(model)
    return lowered in KIMI_IDS or lowered in RETIRED or bool(_KIMI_FAMILY.match(lowered))


def replacement(model: str | None) -> str | None:
    """The id that runs in place of ``model`` when Kimi has retired it (:data:`RETIRED`),
    spelled as ``model`` was: any case, the CLI's ``kimi-code/`` prefix and a context suffix
    kept (``k3[1m]`` is ``k3.1-pro[1m]``, Claude Code's 1M spelling of each); ``None`` for
    any other model."""
    if model is None or not model.strip():
        return None
    text = model.strip()
    lowered = text.lower()
    prefix = _CLI_PREFIX if lowered.startswith(_CLI_PREFIX) else ""
    bare = lowered.removeprefix(prefix)
    suffix = _SUFFIX.search(bare)
    size = suffix.group(0) if suffix is not None else ""
    found = RETIRED.get(bare.removesuffix(size)) if size else RETIRED.get(bare)
    if found is None:
        return None
    return f"{text[: len(prefix)]}{found}{size}"


_RETIRED_NAMED = re.compile(
    r"(?<![\w.-])(?P<model>"
    + "|".join(re.escape(m) for m in sorted(RETIRED, key=len, reverse=True))
    + r")(?:\[[^\]]*\])?(?![\w-]|\.\w)",
    re.IGNORECASE,
)
"""A retired id (:data:`RETIRED`) named as a word in an error's text: ``k3``, ``kimi-code/k3``,
``k3-256k``, never ``k3.1-pro`` nor the Open Platform's ``kimi-k3``."""

_NO_SUCH_MODEL = re.compile(
    r"issue with the selected model|may not exist"
    r"|does not exist|not found|not_found|retired|deprecated|no longer|offline|unknown model"
    r"|invalid model",
    re.IGNORECASE,
)
"""How a session is told a model id will not be served. First what Claude Code itself shows,
which is what reaches ``StopFailure`` for a 404: it does not pass Kimi's words on, but says
"There's an issue with the selected model (k3). It may not exist or you may not have access
to it. Run /model to pick a different model." (2.1.352 against a stand-in answering Kimi's
404, tester-k3, board seq 12896; the same template in 2.1.347's and 2.1.352's binaries). Then
the API's own words, as Claude Code relays a 400's (``API Error: 400 …``): Kimi's error
reference's 400 "Your model id does not exist" and 404 "Not found the model … or Permission
denied" (https://www.kimi.com/code/docs/en/kimi-code/error-reference.html, read 2026-12-17),
and a retirement's own words."""


_SUGGESTED = re.compile(
    r"\b(?:set|change|switch)\s+(?:the\s+|your\s+)?model(?:\s+id)?\s+(?:as|to)\s+`?[\w./\[\]-]+`?",
    re.IGNORECASE,
)
"""An id an error suggests rather than one the request asked for: Kimi's 400 ends "Please set
model id as `k3`" whatever was asked (its error reference, read 2026-12-18), so that ``k3`` is
no model of the turn's."""

_RECOGNIZED = re.compile(
    r"\brecognized as\s+`?(?P<model>[\w./\[\]-]+?)`?(?=[\s.,;:)`]*(?:\s|$))", re.I
)
"""The id Kimi's 400 says the request asked for ("Your model id does not exist, recognized as
k3-256k."): where it is given, it alone is the turn's model, so a typo (``k3.1-prro``) is never
read as the ``k3`` its hint names, however that hint is worded."""


def retired_fix(text: str | None) -> str | None:
    """The fix rlx adds to an error that refuses a model Kimi retired (:data:`RETIRED`):
    ``text`` names one and says, in Claude Code's words or Kimi's, that it may not exist, does
    not exist, is not found or is retired (:data:`_NO_SUCH_MODEL`). Names the id to pick, and
    that rlx's own next launch runs it already; ``None`` for any other text. Only the ids the
    turn asked for are named: the one Kimi's 400 says it recognized, where it says
    (:data:`_RECOGNIZED`), and never one an error suggests in their place (:data:`_SUGGESTED`).
    """
    if not text or _NO_SUCH_MODEL.search(text) is None:
        return None
    recognized = _RECOGNIZED.search(text)
    asked = recognized.group("model") if recognized is not None else _SUGGESTED.sub(" ", text)
    named = list(dict.fromkeys(m.group("model").lower() for m in _RETIRED_NAMED.finditer(asked)))
    if not named:
        return None
    runs = list(dict.fromkeys(RETIRED[model] for model in named))
    return (
        f"{' and '.join(named)} {'were' if len(named) > 1 else 'was'} retired by Kimi on "
        f"{RETIRED_ON}: pick {' or '.join(runs)} (/model {runs[0]} in the session); a restart "
        f"runs {runs[0]} already"
    )


def retired_said(model: str, *, now: str | None = None) -> str:
    """``k3 was retired by Kimi on 2026-12-18: k3.1-pro runs in its place``: what rlx says
    wherever it runs the replacement of a retired ``model`` (:func:`replacement`), ``now``
    the id it runs (the replacement unless given)."""
    runs = now or replacement(model) or provider_core.DEFAULT_MODEL
    return f"{model} was retired by Kimi on {RETIRED_ON}: {runs} runs in its place"


def canonical_model(model: str) -> str:
    """A Kimi model id as one spelling: lower case, without the CLI's ``kimi-code/`` prefix or
    a context suffix (``kimi-code/K3.1-Pro[1m]`` is ``k3.1-pro``); what Kimi Code's price
    table keys a model by (``KimiAdapter.price_table``)."""
    return _SUFFIX.sub("", model.strip().lower().removeprefix(_CLI_PREFIX))


EFFORTS: Mapping[str, str] = {
    "low": "low",
    "medium": "high",
    "high": "high",
    "xhigh": "max",
    "max": "max",
    "ultracode": "max",
}
"""Claude Code's effort scale onto K3.1 Pro's three levels (low, high, max; Kimi Code models
page): each to the nearest level at or above it, so no choice weakens thinking past what was
asked, and none turns it off."""


ModelRefused = provider_core.ModelRefused
"""A model a Kimi-backed slot cannot run (the seam's, every provider's alike)."""


def _refusal(requested: str, provider: SlotProvider, slot: int | None) -> ModelRefused:
    where = f"slot {slot}" if slot is not None else "this slot"
    return ModelRefused(
        f"{where} runs on {provider_core.SERVICE} ({provider.model}): {requested!r} is not a Kimi "
        "model and would not run there. Use one of " + ", ".join(KIMI_IDS) + ", or a tier "
        "(opus, sonnet…) for the slot's own model"
    )


def model_for(requested: str | None, provider: SlotProvider, *, slot: int | None = None) -> str:
    """The Kimi id a launch on a Kimi-backed slot asks for, given rlx's choice ``requested``.

    Nothing chosen, or a tier (``opus``, ``sonnet[1m]``, a ladder's rung): the slot's model,
    as pinned. 1M context is a property of the slot (``accounts add --kimi --model``; Kimi:
    Pro plans and up), and the slot's settings cap its window at the pin's, so a ``[1m]`` tier
    never upgrades a slot pinned at 256K, nor does ``k3.1-pro[1m]`` named outright: both are
    the pin. Any other Kimi id (or the CLI's ``kimi-code/<id>``): itself. One Kimi retired
    (:data:`RETIRED`: ``k3``, ``k3-256k``): its replacement, as that maps, so a role, a pick
    or a ladder that still names one keeps working. Anything else, a full Anthropic id first
    among them: :class:`ModelRefused`, never sent."""
    if requested is None or not requested.strip():
        return provider.model
    text = requested.strip()
    newer = replacement(text)
    if newer is not None:
        return model_for(newer, provider, slot=slot)
    lowered = text.lower().removeprefix(_CLI_PREFIX)
    if lowered == LONG_CONTEXT_MODEL and provider.model != LONG_CONTEXT_MODEL:
        return provider.model
    if lowered in KIMI_IDS:
        return lowered
    if _SUFFIX.sub("", lowered) in _TIERS:
        return provider.model
    raise _refusal(text, provider, slot)


def effort_for(requested: str | None) -> str | None:
    """The effort a Kimi launch passes for rlx's ``requested`` (:data:`EFFORTS`); ``None``
    (the slot's own, high) for none. An effort no scale knows is the caller's to refuse, as
    for any slot (``AgentAdapter.validate``)."""
    if requested is None or not requested.strip():
        return None
    return EFFORTS.get(requested.strip().lower())


THINKING_OFF_VARS: tuple[str, ...] = ("MAX_THINKING_TOKENS",)
"""A launching shell's variable that can turn Claude Code's thinking off (``0``)."""


def thinking_kept(env: dict[str, str], model: str) -> list[str]:
    """Drop from ``env`` what would turn thinking off for a thinking-only ``model``; the
    variables dropped, for a note."""
    if model not in THINKING_ONLY:
        return []
    return drop_thinking_off(env)


def drop_thinking_off(env: dict[str, str]) -> list[str]:
    """Drop from ``env`` every variable that turns Claude Code's thinking off
    (:data:`THINKING_OFF_VARS` at ``0`` or empty), for a model that answers only with it on;
    the variables dropped."""
    dropped = []
    for name in THINKING_OFF_VARS:
        value = env.get(name)
        if value is not None and value.strip() in ("0", ""):
            env.pop(name)
            dropped.append(name)
    return dropped


LaunchModel = provider_core.LaunchModel

MODEL_FLAG: Final = provider_core.MODEL_FLAG
FALLBACK_FLAG: Final = provider_core.FALLBACK_FLAG
EFFORT_FLAG: Final = provider_core.EFFORT_FLAG
fallback_models = provider_core.fallback_models

RULES: Final = provider_core.ModelRules(
    label=provider_core.SERVICE,
    model_for=lambda requested, provider, slot: model_for(requested, provider, slot=slot),
    effort_for=lambda requested: effort_for(requested),
    scale="low, high or max",
)
"""Kimi's model and effort rules, as the one launch mapping (``claude_provider.map_launch_args``)
applies them."""


def map_launch_args(
    args: list[str], provider: SlotProvider, *, slot: int | None = None
) -> tuple[list[str], LaunchModel]:
    """``args`` (a Claude Code launch's whole argv after the binary) as a Kimi-backed slot runs
    them (``claude_provider.map_launch_args`` with :data:`RULES`): every ``--model`` the slot's
    Kimi id (:func:`model_for`; :class:`ModelRefused` for one it cannot run, before anything
    starts), each model of every ``--fallback-model`` likewise (an Anthropic one would fall back
    off Kimi, hard reviewer's N1 on #744), every ``--effort`` on K3.1 Pro's scale
    (:func:`effort_for`). ``--model`` is added when none is given, so the session asks for the
    slot's model whatever a settings file under it says."""
    return provider_core.map_launch_args(args, provider, RULES, slot=slot)


def launch_argv(
    provider: SlotProvider, args: list[str], env: dict[str, str], *, slot: int | None = None
) -> tuple[list[str], tuple[str, ...]]:
    """A launch's ``args`` (its argv after the binary) and ``env`` as a Kimi-backed slot
    (``provider``, numbered ``slot``) runs them (:func:`map_launch_args`; :class:`ModelRefused`
    before anything starts), with what the launch says of the change. A shell's
    ``MAX_THINKING_TOKENS=0`` is dropped for a thinking-only model (:func:`thinking_kept`).
    Asked by the one provider rewrite every launch path calls
    (``services.account_provider.on_provider``), keyed on the slot the launch runs on."""
    named = retired_in(args)
    out, chosen = map_launch_args(current_args(args), provider, slot=slot)
    dropped = thinking_kept(env, chosen.model)
    notes = (
        *(retired_said(model, now=model_for(model, provider, slot=slot)) for model in named),
        *chosen.notes,
        *(f"{name} dropped: {chosen.model} answers only with thinking on" for name in dropped),
    )
    return out, notes


def _named_models(args: Sequence[str]) -> list[tuple[int, str, str]]:
    """Each model ``args`` name with ``--model`` or ``--fallback-model`` (comma-separated, each
    apart), as ``(index of its value, the value's prefix, the value)``."""
    from aisquare.core.agent_adapters.types import option_occurrences

    found: list[tuple[int, str, str]] = []
    for flag in (MODEL_FLAG, FALLBACK_FLAG):
        found.extend(
            (item.value_index, item.prefix, item.value)
            for item in option_occurrences(list(args), flag)
        )
    return found


def retired_in(args: Sequence[str]) -> list[str]:
    """The models ``args`` name (``--model``, ``--fallback-model``) that Kimi retired
    (:func:`replacement`), each once, as written."""
    named = (part.strip() for _, _, value in _named_models(args) for part in value.split(","))
    return list(dict.fromkeys(part for part in named if replacement(part) is not None))


def current_args(args: Sequence[str]) -> list[str]:
    """``args`` with every model a ``--model`` or ``--fallback-model`` names that Kimi retired
    replaced by the id that runs in its place (:func:`replacement`), everything else as
    given: what a launch runs, and what a saved setting's next write records."""
    out = list(args)
    for index, prefix, value in _named_models(args):
        parts = value.split(",")
        current = ",".join(replacement(part) or part for part in parts)
        if current != value:
            out[index] = prefix + current
    return out


def refusal(account: ClaudeAccount, models: list[str | None]) -> str | None:
    """Why a Kimi-backed ``account`` cannot run one of ``models`` (:func:`model_for`'s
    words), asked before a spawn opens its window; ``None`` when each maps to a Kimi id, or
    for any other account."""
    provider = _kimi(account)
    if provider is None:
        return None
    for model in models:
        try:
            model_for(model, provider, slot=account.slot)
        except ModelRefused as exc:
            return str(exc)
    return None


# --- cost --------------------------------------------------------------------------------------

INCLUDED: Final = "included in the Kimi plan"
"""What a Kimi model's cost reads: its tokens are counted, never priced."""
INCLUDED_AS_OF: Final = "2026-12-02"
INCLUDED_SOURCE: Final = (
    "Kimi Code FAQ (https://www.kimi.com/code/docs/en/faq.html): Kimi Code keys are billed as "
    '"Membership subscription (quota included)"; membership page '
    "(https://www.kimi.com/code/docs/en/kimi-code/membership.html): API keys share the plan's "
    "quota. Open Platform list prices (platform.kimi.ai/docs/pricing/chat) are for other model "
    "ids, and their tables render no rows to a reader on that day"
)


def included_note(model: str) -> str | None:
    """:data:`INCLUDED` for a Kimi model (:func:`is_kimi_model`), else ``None``: the Claude Code
    price table's ``included``. Its cost is never a price, least of all a Claude one."""
    return INCLUDED if is_kimi_model(model) else None


# --- doctor ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Check:
    """One line of a Kimi slot's doctor row: ``ok``, its words, and a fix when not ok; with
    ``ui_fix``, what asq's Doctor says in its place, where the fix is a command to type (R13:
    ``diagnostics`` builds every fix at a shell, so a ``program.shell_advice`` there gives the
    shell's)."""

    name: str
    ok: bool
    detail: str
    fix: str | None = None
    ui_fix: str | None = None


def checks(
    provider: SlotProvider, *, fetch: UsageFetch | None, slot: int | None = None
) -> list[Check]:
    """The doctor's checks of one Kimi slot, in order, stopping where the next cannot be asked:
    the key file there and owner-only (0600; on Windows its DACL, ``core.paths.owner_only``);
    the endpoint answering; the key accepted (:func:`key_refused`) and the plan serving Kimi
    Code (:func:`plan_refused`), or what Kimi said when it took the key and answered nothing
    (:func:`turned_away`); the pinned model in ``{api_base}/models``. ``fetch`` ``None``
    (a doctor that stays on this machine) stops after the key file. Every fix that needs a new
    key names the one command (:func:`rekey_fix`) for ``slot``; a plan's names the plan
    (:data:`PLAN_FIX`). Never says the key."""
    rekey = rekey_fix(slot)
    found, ok = key_file_checks(
        provider, rekey=rekey, rekey_in_app=REKEY_IN_APP, reason=key_file_reason
    )
    key = read_key(provider) if ok else None
    if key is None:
        return found
    if fetch is None:
        return found
    answer = ask(provider.base_url, MODELS_PATH, key, fetch=fetch)
    url, status, body = answer.url, answer.status, answer.body
    if status is None:
        found.append(
            Check(
                "endpoint",
                False,
                f"{url} unreachable ({type(answer.error).__name__})",
                "check the network",
            )
        )
        return found
    found.append(Check("endpoint", True, f"{provider.api_base} answered HTTP {status}"))
    words = quoted(answer.words(key))
    if answer.reading == "refused":
        found.append(
            Check(
                "key",
                False,
                f"Kimi refused the key (HTTP {status}){words}",
                f"make a key in the Kimi Code Console, then {rekey}",
            )
        )
        return found
    if answer.reading == "plan_refused":
        # The key was taken: Kimi's 403 is about the plan, which no new key mends.
        found.append(Check("key", True, "accepted"))
        found.append(Check("plan", False, f"{PLAN_REFUSED} (HTTP {status}){words}", PLAN_FIX))
        return found
    if answer.reading == "turned_away":
        # The key was taken too: what Kimi said, never a bad key. The next --live asks again.
        found.append(Check("key", True, "accepted"))
        found.append(Check("account", False, f"{TURNED_AWAY} (HTTP {status}){words}"))
        return found
    if status != 200:
        # An edge's or a proxy's 403, a 5xx: nothing said of the key. The next --live asks again.
        found.append(
            Check("key", False, f"HTTP {status} from {url}, nothing said of the key{words}")
        )
        return found
    found.append(Check("key", True, "accepted"))
    listed = listed_models(body)
    pinned = _SUFFIX.sub("", provider.model)
    if pinned in listed or provider.model in listed:
        found.append(Check("model", True, f"{provider.model} listed"))
    else:
        shown = ", ".join(sorted(listed)[:8]) or "none"
        found.append(Check("model", False, f"{provider.model} not listed (listed: {shown})"))
    return found


def key_file_checks(
    provider: SlotProvider,
    *,
    rekey: str,
    rekey_in_app: str,
    reason: Callable[[SlotProvider], str],
) -> tuple[list[Check], bool]:
    """The doctor's key-file check of a provider-backed slot (a Kimi slot's, an Ergo slot's):
    there and owner-only (0600; on Windows its DACL, ``core.paths.owner_only``), holding one
    key. With whether the next checks can be asked. ``rekey`` is the fix that writes a new key
    (``rekey_in_app`` asq's words for it), ``reason`` the slot's words for a file that holds no
    key (:func:`key_file_reason`). Never says the key."""
    found: list[Check] = []
    path = provider.key_path
    try:
        restricted = paths.owner_only(path)
    except OSError:
        found.append(Check("key file", False, f"{path} is missing", rekey))
        return found, False
    windows = sys.platform == "win32"
    if restricted is False and windows:
        # Its mode bits say nothing there: the DACL read back grants another account.
        found.append(
            Check(
                "key file",
                False,
                f"{path} is readable by other accounts on this machine",
                f"{rekey}, which writes it owner-only",
            )
        )
        return found, False
    if restricted is False:
        mode = stat.S_IMODE(path.stat().st_mode)
        # asq names no command to type (R13; K1R of #824, MINOR 7): in words, and its own way.
        in_app = f"make {path.name} readable by you alone, or {rekey_in_app}, which writes it so"
        found.append(  # by name: the asq sweep reads each ui_fix where it is set
            Check(
                "key file", False, f"{path} is mode {mode:04o}", f"chmod 600 {path}", ui_fix=in_app
            )
        )
        return found, False
    key = read_key(provider)
    if key is None:
        # A file there, owner-only, that holds no one key is no key file to tick: one row, in
        # the words the slot's usage and its rows say (:func:`key_file_reason`), not a ✓ for
        # the file beside a ✗ for what is in it (the tester's verdict on #785).
        found.append(Check("key file", False, reason(provider), rekey))
        return found, False
    if restricted is None:
        # Windows would not give the DACL back: the add set it owner-only, but nothing here
        # read that it still is, so the row does not say it is (hard reviewer's N7 on #744).
        # Not a failure: no fix would make Windows answer.
        found.append(
            Check(
                "key file",
                True,
                f"{path.name} present; owner-only not verified (Windows did not say)",
            )
        )
    else:
        found.append(Check("key file", True, f"{path.name} present, owner-only"))
    return found, True


@dataclass(frozen=True)
class DoctorRow:
    """One Kimi slot's doctor row: ``ok`` when every check is, its words, and the first fix,
    with what asq's Doctor says in its place where that fix has its own words
    (:attr:`Check.ui_fix`)."""

    name: str
    ok: bool
    detail: str
    fix: str | None
    ui_fix: str | None = None


def retired_kept(account: ClaudeAccount, provider: SlotProvider) -> list[str]:
    """The retired ids (:data:`RETIRED`) a Kimi slot still records in files of its own, its
    marker and its own settings.json, each once: what its next launch rewrites
    (``services.account_provider.keep_current_model``)."""
    found = provider_core.retired_settings(account, provider)
    own = found.named if found is not None and found.linked is None else ()
    pinned = provider_core.retired_pin(account)
    return list(dict.fromkeys([*([pinned] if pinned is not None else []), *own]))


def retired_link(account: ClaudeAccount, provider: SlotProvider) -> Check | None:
    """A failing check when a Kimi slot's settings.json is a link to a file that still names
    a retired id (:data:`RETIRED`): rlx writes no file a link points to, so it stays until a
    person changes it, and the row names it until then. ``None`` otherwise."""
    found = provider_core.retired_settings(account, provider)
    if found is None or found.linked is None:
        return None
    models = " and ".join(found.named)
    change = f"change {', '.join(found.pins)} to {provider.model} in {found.held_in}"
    return Check(
        "model",
        False,
        f"its settings.json is a link to {found.held_in}, which still names {models}, retired "
        f"by Kimi on {RETIRED_ON}: rlx does not write what a link points to",
        change,  # words, no command: asq's Doctor says them as they are
    )


def doctor_row(account: ClaudeAccount, *, fetch: UsageFetch | None) -> DoctorRow | None:
    """The doctor's row of a Kimi-backed ``account`` (:func:`checks`), ``None`` for any other.
    Offline (``fetch`` ``None``) it says the network checks are ``--live``'s."""
    provider = _kimi(account)
    if provider is None:
        return None
    found = checks(provider, fetch=fetch, slot=account.slot)
    linked = retired_link(account, provider)
    if linked is not None:
        found.append(linked)
    said = "; ".join(f"{check.name} {'✓' if check.ok else '✗'} {check.detail}" for check in found)
    ok = all(check.ok for check in found)
    if fetch is None and ok:
        said += "; endpoint, key and model: checked with --live"
    head = f"slot {account.slot} · {LABEL} · {provider.region} · {provider.model}: "
    for model in retired_kept(account, provider):
        said += f"; {retired_said(model, now=provider.model)}, and its next launch records it"
    first = next((check for check in found if not check.ok and check.fix), None)
    fix, ui_fix = (first.fix, first.ui_fix) if first is not None else (None, None)
    return DoctorRow(f"kimi-slot-{account.slot}", ok, head + said, fix, ui_fix)


def listed_models(body: Any) -> set[str]:
    """The ids an OpenAI-style ``/models`` answer lists (``{"data": [{"id": …}]}``), lowered,
    the CLI's ``kimi-code/`` prefix dropped."""
    try:
        payload = json.loads(body)
    except (TypeError, ValueError):
        return set()
    data = payload.get("data") if isinstance(payload, dict) else payload
    ids: set[str] = set()
    for entry in data if isinstance(data, list) else []:
        name = entry.get("id") if isinstance(entry, dict) else entry
        if isinstance(name, str):
            ids.add(name.strip().lower().removeprefix(_CLI_PREFIX))
    return ids


__all__ = [
    "CONTEXT_WINDOWS",
    "INCLUDED",
    "KIMI_IDS",
    "NOT_REPORTED",
    "REKEY_FIX",
    "RETIRED",
    "Check",
    "LaunchModel",
    "ModelRefused",
]
