"""Whether a Bedrock API key can run Amazon Ergo, asked before an Ergo slot is made.

One ConverseStream call, the smallest Ergo answers (``ok``, 16 tokens, low effort; about 30
tokens billed). ConverseStream and not Converse: the bridge streams every turn, and
streaming is its own IAM action (``bedrock:InvokeModelWithResponseStream``), so a Converse
check would pass a key that every real turn is then refused. Nothing cheaper proves a key:
Bedrock counts no tokens for Ergo, and no "who am I" call takes a bearer token.

Any 200 proves the key, its Region and the model's access. A throttle (429, or a spent
service quota) proves them too: the key is good and its quota is spent.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Final

from aisquare.services.bedrock_bridge import converse, slot_files, upstream

CHECK_BODY: Final[dict[str, Any]] = {
    "messages": [{"role": "user", "content": [{"text": "ok"}]}],
    "inferenceConfig": {"maxTokens": 16},
    "additionalModelRequestFields": {"reasoning_config": "low"},
}
CHECK_READ_TIMEOUT_S: Final = 60.0
ACCEPTED: Final = ("ThrottlingException", "ServiceQuotaExceededException")
"""Refusals that prove the key: it was read and allowed, and its quota is spent."""


@dataclass(frozen=True)
class KeyCheck:
    """Bedrock's answer to a key check.

    ``ok``: the key can run Ergo (a 200, or a throttle). ``status``: Bedrock's HTTP status.
    ``aws_code``: the AWS exception's name (``AccessDeniedException``), for a refusal.
    ``aws_message``: Bedrock's own words, with the key taken out."""

    ok: bool
    status: int | None
    aws_code: str | None = None
    aws_message: str | None = None

    @property
    def key_refused(self) -> bool:
        """Bedrock refused the key itself (wrong, expired, cut short, of another region), in its
        own words or by the exception's name: the fix is another key, not IAM."""
        return not self.ok and converse.key_refused(self.aws_code, self.aws_message)


def check_key(key: str, region: str, profile_id: str) -> KeyCheck:
    """Ask Bedrock in ``region`` whether ``key`` can run ``profile_id`` (one of
    :data:`converse.PROFILES`). Raises nothing for a refusal: Bedrock's answer is the
    :class:`KeyCheck`. :class:`ValueError` for a region, profile or key that is no such thing
    (nothing is sent); :class:`upstream.UpstreamUnreachable` (an :class:`OSError`) when no
    answer came. It goes to Bedrock's endpoint for ``region`` alone
    (``upstream.endpoint_in_use``)."""
    if not upstream.region_ok(region):
        raise ValueError("the Region is not an AWS Region name")
    if profile_id not in converse.PROFILES:
        raise ValueError("the profile is not an Amazon Ergo inference profile")
    cleaned = slot_files.cleaned_key(key)
    if cleaned is None:
        raise ValueError("the key holds spaces or characters a Bedrock API key never has")
    target = upstream.endpoint_in_use(region)
    response = upstream.post(
        target,
        converse.path(profile_id, stream=True),
        CHECK_BODY,
        cleaned,
        accept="application/vnd.amazon.eventstream",
        read_timeout=CHECK_READ_TIMEOUT_S,
    )
    try:
        if response.status == 200:
            return KeyCheck(ok=True, status=200)
        raw = response.read()
    except OSError:
        raw = b""
    finally:
        response.close()
    code, said = _refusal(response.headers, raw, cleaned)
    return KeyCheck(ok=code in ACCEPTED, status=response.status, aws_code=code, aws_message=said)


def _refusal(headers: dict[str, str], raw: bytes, key: str) -> tuple[str | None, str | None]:
    """Bedrock's exception name and words, the key taken out of them before they are cut."""
    try:
        found: Any = json.loads(raw or b"{}")
    except ValueError:
        found = {}
    typed = headers.get("x-amzn-errortype", "")
    message = None
    if isinstance(found, dict):
        typed = typed or str(found.get("__type") or "")
        said = found.get("message") or found.get("Message")
        message = converse.bedrock_words(str(said), [key]) if said else None
    return (converse.exception_name(typed) if typed else None), message
