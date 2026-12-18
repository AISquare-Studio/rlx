"""rlx's own local bridge from Claude Code to Amazon Bedrock, for Amazon Ergo.

Bedrock serves no Anthropic Messages API for Ergo, so an Ergo slot's Claude Code talks to
this bridge on 127.0.0.1, which answers through Bedrock's Converse API with the slot's
Bedrock key. No third-party proxy: the process that reads the key runs on rlx's own code, the
standard library and truststore (the OS trust store, for Bedrock's certificate; certifi's
bundle where truststore cannot be imported).

The provider (the Ergo account kind) calls :func:`ensure_running` at every launch onto an
Ergo slot and merges :func:`settings_for` into the slot's settings; the doctor calls
:func:`status`; the slot's removal asks :func:`running_sessions`, then calls :func:`forget`;
adding a slot asks :func:`check_key` first. ``lifecycle`` says who starts the bridge and how
it comes back, ``server`` what it answers, ``converse`` how a request and its reply translate.
"""

from __future__ import annotations

from aisquare.services.bedrock_bridge.converse import PROFILES
from aisquare.services.bedrock_bridge.keycheck import KeyCheck, check_key
from aisquare.services.bedrock_bridge.lifecycle import (
    BridgeError,
    BridgeSlot,
    BridgeStatus,
    Running,
    ensure_running,
    forget,
    key_helper,
    running_sessions,
    settings_for,
    status,
    stop,
)

__all__ = [
    "PROFILES",
    "BridgeError",
    "BridgeSlot",
    "BridgeStatus",
    "KeyCheck",
    "Running",
    "check_key",
    "ensure_running",
    "forget",
    "key_helper",
    "running_sessions",
    "settings_for",
    "status",
    "stop",
]
