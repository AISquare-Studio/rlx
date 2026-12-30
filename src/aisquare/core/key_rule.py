"""The one rule for an API key a person gave rlx: whether a request can carry it.

Standard library only, so the Amazon Ergo bridge, the one process that reads an Ergo account's
Bedrock key, applies it without loading what the rest of rlx does
(``services.bedrock_bridge.slot_files``; tests/test_bedrock_bridge_imports.py holds it there).
The providers' side (``agent_adapters.claude_provider``) applies the same function.
"""

from __future__ import annotations

from typing import Literal

KeyFlaw = Literal["missing", "empty", "split", "not_ascii"]
"""Why a slot holds no key to send (``claude_provider.key_file_flaw``): its file is missing or
unreadable, empty, has spaces, line breaks or control characters inside (``split``), or a
character no key has (``not_ascii``: a pasted key cut short ends in '…')."""


def key_flaw(key: str) -> KeyFlaw | None:
    """Why ``key`` (already stripped) is not one key a request can carry, else ``None``: THE
    rule, which the add (``services.provider_slots.clean_key``) and each reader
    (``claude_provider.read_key``, the bridge's ``slot_files.read_key``) apply. A key with a
    line break inside put in a request header makes the HTTP client raise an error that quotes
    the header, the key with it (tester's S3 on #784)."""
    if not key:
        return "empty"
    if any(ch.isspace() or not ch.isprintable() for ch in key):
        return "split"
    if not key.isascii():
        return "not_ascii"
    return None
