"""The model provider behind a Claude Code slot: Anthropic's, or Kimi Code's.

A Kimi-backed account is an ordinary managed Claude Code slot (``core.claude_accounts``) whose
model backend is Kimi Code's Anthropic-compatible endpoint, authenticated by a Kimi Code Console
key, so its requests draw on the owner's Kimi Code membership quota. Everything rlx does for a
Claude Code slot (hooks, folder trust, resume, the fleet) holds for it, because the agent is
still Claude Code. This module is the one place that says whether an account is such a slot,
and what its provider is: every other module asks :func:`provider_of` (or :func:`is_kimi`) and
never reads the marker's ``provider`` field or the slot's key itself.

**The record.** The slot's marker (``core.claude_accounts.MARKER``) carries a ``provider``
object (:data:`MARKER_FIELD`)::

    "provider": {"name": "kimi", "region": "global",
                 "base_url": "https://api.kimi.ai/coding/", "model": "k3.1-pro",
                 "key_file": "kimi-code.key"}

``key_file`` is relative to the slot's directory. A marker without the field is an
Anthropic-backed slot, as every slot made before this module is.

**The key** sits in the slot alone, in a 0600 file (:data:`KEY_FILE`), and nowhere else: the
slot's ``settings.json`` names it through ``apiKeyHelper`` (``cat <that file>``), so the key is
in no settings file, no environment rlx builds and no log. :func:`read_key` is the one reader;
nothing prints what it returns.

**The settings** (:func:`settings_env`) are Kimi's own Claude Code configuration
(https://www.kimi.com/code/docs/en/third-party-tools/claude-code.html): the region's base URL,
the model pinned in ``ANTHROPIC_MODEL``, every ``ANTHROPIC_DEFAULT_*_MODEL`` and the subagents',
effort high, and the context window. Only Kimi's ids are ever written: an id Kimi does not know
falls back, silently, to another model without thinking, and K3.1 Pro refuses a request with
thinking off.
"""

from __future__ import annotations

import json
import os
import shlex
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final, Literal
from urllib.parse import urlparse

from aisquare.core import atomic, locking, parsed_files
from aisquare.models import AccountProvider, ClaudeAccount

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
    {"global": "Kimi Code · global (kimi.ai)", "china": "Kimi Code · China (kimi.com)"}
)

LABEL: Final = "Kimi Code"

MENU_NAME: Final = "Kimi (Claude Code on a Kimi key)"
"""What the Accounts page's *+ Add account* ▾ calls the entry that adds a Kimi-backed slot,
beside Kimi Code the agent's, which bears :data:`LABEL` and so reads "Kimi Code (native, beta)"
there (``cli.ui.views.accounts.account_kinds``, #112)."""

IDENTITY: Final = "Kimi Code key"
"""What a Kimi slot reads as where an Anthropic slot shows its email (``ClaudeIdentity.email``):
it is signed in by a key, not by a person's login."""

DEFAULT_MODEL: Final = "k3.1-pro"
LONG_CONTEXT_MODEL: Final = "k3.1-pro[1m]"

CONTEXT_WINDOWS: Mapping[str, int] = MappingProxyType(
    {DEFAULT_MODEL: 262_144, LONG_CONTEXT_MODEL: 1_048_576}
)
"""The models a slot may pin, with the context window Kimi documents for each: K3.1 Pro at
256K, or its 1M variant (Pro plans and up)."""

KIMI_MODELS: tuple[str, ...] = tuple(CONTEXT_WINDOWS)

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
"""rlx's commands a fleet agent runs to take part in its team: add, claim, show, review and
finish a task, leave a note, read the board and a teammate's update. A Kimi slot's own
``settings.json`` allows them (:func:`board_rules`), under every name a printed command starts
with: its sessions run in acceptEdits, with no reviewer to approve a command (Claude Code's
auto mode is Anthropic's), so the kickoff's first ``aisquare task claim`` waited for a person,
and the plain claude's rules may allow nothing (the owner's: board #31290). Narrowly these: a
test run, a commit or any other real work is not allowed by rlx (board #31291). Written at the
add and a re-key, and made sure of at every launch onto the slot and at ``accounts settings
--sync``, so a slot made before they were (the owner's slot 8) has them too (board #31421).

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
"""Variables a launching shell may carry that would reach Kimi in the slot's stead or beside
its key (a key, a token, a header, a cloud provider): Claude Code sends a shell's
``ANTHROPIC_API_KEY`` as ``x-api-key`` over the key helper's, and a shell's custom headers to
whatever base URL the settings name (measured with 2.1.335 by coder-kimi-fleet, board seq
31220). A launch onto a Kimi slot drops them (:func:`launch_drops`, applied in
``core.claude_accounts.apply_launch_env``, so every launch path gets it)."""


@dataclass(frozen=True)
class SlotProvider:
    """What a Kimi-backed slot's marker records, with its key file made absolute."""

    name: str
    region: str
    base_url: str
    model: str
    key_path: Path

    @property
    def api_base(self) -> str:
        """The region's OpenAI-style base (``…/coding/v1``): ``/models``, ``/usages``."""
        return api_base(self.base_url)

    @property
    def context_window(self) -> int:
        return CONTEXT_WINDOWS.get(self.model, CONTEXT_WINDOWS[DEFAULT_MODEL])

    @property
    def label(self) -> str:
        """``Kimi Code``: the provider as a person reads it."""
        return LABEL

    @property
    def host(self) -> str:
        """``api.kimi.ai``: where its requests go, for a dim line."""
        return host(self.base_url)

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
    from aisquare.core.claude_accounts import MARKER  # it imports the adapters

    return account.config_dir / MARKER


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
    if recorded is None or recorded.get("name") != KIMI:
        return None
    region = recorded.get("region")
    model = recorded.get("model")
    key_file = recorded.get("key_file") or KEY_FILE
    if not isinstance(region, str) or region not in REGIONS:
        return None
    if not isinstance(model, str) or model not in CONTEXT_WINDOWS:
        return None
    if not isinstance(key_file, str):
        return None
    return SlotProvider(
        name=KIMI,
        region=region,
        # The region's own URL, whatever else the marker says: the key goes to Kimi alone.
        base_url=REGIONS[region],
        model=model,
        key_path=account.config_dir / Path(key_file).name,
    )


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
    """``Kimi Code · global (kimi.ai)``: the region as a person reads it."""
    return REGION_LABELS.get(region, f"Kimi Code · {region}")


def names_kimi(name: str | None) -> bool:
    """Whether a provider's name (``AccountProvider.name``, a usage row's key) is Kimi's,
    :data:`KIMI`: asked here, since Kimi Code the agent goes by the same word, so a shared
    module's comparison with it would read as one with an agent's id."""
    return name == KIMI


def is_kimi(account: ClaudeAccount) -> bool:
    """Whether ``account`` is a Kimi Code-backed Claude Code slot."""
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


KeyFlaw = Literal["missing", "empty", "split", "not_ascii"]
"""Why a slot holds no key to send (:func:`key_file_flaw`): its file is missing or unreadable,
empty, has spaces, line breaks or control characters inside (``split``), or a character no key
has (``not_ascii``: a pasted key cut short ends in '…')."""

KEY_FLAW_WORDS: Final[dict[KeyFlaw, str]] = {
    "missing": "is missing or cannot be read",
    "empty": "is empty",
    "split": "is not one key: it has spaces, line breaks or control characters inside",
    "not_ascii": "is not a whole key: it has a character no key has",
}
"""How a key file with each flaw is said, after its name (never with any of its bytes)."""


def key_flaw(key: str) -> KeyFlaw | None:
    """Why ``key`` (already stripped) is not one key a request can carry, else ``None``: THE
    rule, which the add (``services.kimi_slots.clean_key``) and the reader (:func:`read_key`)
    both apply. A key with a line break inside put in a request header makes the HTTP client
    raise an error that quotes the header, the key with it (tester's S3 on #784)."""
    if not key:
        return "empty"
    if any(ch.isspace() or not ch.isprintable() for ch in key):
        return "split"
    if not key.isascii():
        return "not_ascii"
    return None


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
    """The slot's Kimi Code key, stripped; ``None`` when its file is missing or holds no one key
    (:func:`key_flaw`: empty, or a hand-edited file with a line break inside), which is then
    never sent. The one reader of the key: what it returns is sent to Kimi and never printed,
    logged or stored."""
    key = _key_text(provider)
    return key if key is not None and key_flaw(key) is None else None


def marker_record(region: str, model: str) -> dict[str, str]:
    """The marker's ``provider`` object for a new Kimi slot."""
    return {
        "name": KIMI,
        "region": region,
        "base_url": REGIONS[region],
        "model": model,
        "key_file": KEY_FILE,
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


def settings_env(model: str, base_url: str) -> dict[str, str]:
    """The ``env`` block of a Kimi slot's ``settings.json``: Kimi's Claude Code configuration."""
    window = str(CONTEXT_WINDOWS[model])
    env = {BASE_URL_VAR: base_url}
    env.update(dict.fromkeys(MODEL_VARS, model))
    env[EFFORT_VAR] = EFFORT
    env.update(dict.fromkeys(WINDOW_VARS, window))
    return env


def board_rules() -> list[str]:
    """``Bash(aisquare task claim:*)`` and the like: :data:`BOARD_COMMANDS` as Claude Code
    permission rules, for each word a printed command starts with (``core.program.PRINTED``)."""
    return _rules(BOARD_COMMANDS)


def retired_board_rules() -> list[str]:
    """``Bash(aisquare team:*)`` and the like: :data:`RETIRED_BOARD_COMMANDS`' rules, which no
    Kimi slot keeps."""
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


def apply_settings(settings: Mapping[str, Any], provider: SlotProvider) -> dict[str, Any]:
    """``settings`` (a slot's parsed ``settings.json``) with the provider's keys set over it:
    the key helper and :func:`settings_env`, and rlx's board commands added to its own
    ``permissions.allow`` (:func:`board_rules`) where it lacks them; everything else (rlx's
    hooks among it, its other rules) kept. A ``permissions`` or ``allow`` that is not what
    Claude Code reads is left as it is."""
    merged = dict(settings)
    env = merged.get("env")
    merged["env"] = {
        **(env if isinstance(env, dict) else {}),
        **settings_env(provider.model, provider.base_url),
    }
    merged[KEY_HELPER] = key_helper(provider.key_path)
    from aisquare.core.claude_sharing import with_allowed

    return with_allowed(merged, board_rules(), retired=retired_board_rules())


def launch_drops(account: ClaudeAccount) -> tuple[str, ...]:
    """The launching shell's variables a session on ``account`` must not inherit: for a Kimi
    slot, every login Claude Code would prefer to its key helper (:data:`LOGIN_OVERRIDES`)."""
    return LOGIN_OVERRIDES if is_kimi(account) else ()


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
    """Delete a Kimi slot's key file: before its slot is retired (``accounts remove`` keeps
    the directory beside itself, and the key must not stay there). Whether one was deleted."""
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
    write. ``TimeoutError`` (an ``OSError``) past
    :data:`MARKER_LOCK_WAIT_SECONDS`; ``load``'s errors as it raises them."""
    marker = _marker(account)
    with locking.holding(account.config_dir / MARKER_LOCK, wait_s=MARKER_LOCK_WAIT_SECONDS):
        data = load(marker)
        if not change(data):
            return False
        atomic.write_replacing(marker, dump(data))
        forget(marker)  # this process's kept answer is the old bytes' (a number reused, too)
    return True
