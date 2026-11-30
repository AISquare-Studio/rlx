"""rlx's own board lines as a person reads them, in asq and on the phone (R13; #85, round 2).

rlx writes some board lines itself, at a shell (a hook's process, a hand-over's worker): a
usage-limit line, a hand-over that failed, a pause, an exit, a ``watch`` line. They keep what
the agents act on: a command, a flag, a setting's key. A hand-over that failed also says why
``fleet.switch`` refused, in the shell's words (the captain is off: "turn it on with rlx config
set experimental.captain true, or AISQUARE_EXPERIMENTAL_CAPTAIN=1"; an account it could not
find: "see: rlx accounts"). The stored text stays as it is, and so does what the CLI prints.

asq's board (``cli.watch.shown_text``) and the phone (``remote_server.remote_board_text``)
show :func:`said_in_rlx` of such a line, after the command its kind keeps for the agents is
cut (``watch.STORED_TAILS``):

- each shell clause a stored refusal can hold is said rlx's way, in a whole sentence: where in
  rlx to act, or nothing (:data:`IN_RLX`);
- then a net: a line that still names a command, a flag or a variable to set shows its first
  clause and when its limit resets, never the rest (:func:`_net`).

An agent's own line (a note, a question, a result) is its author's, shown whole.
"""

from __future__ import annotations

import re

from aisquare.core.experimental import CAPTAIN_OFF_IN_RLX

MACHINE_KINDS: frozenset[str] = frozenset(
    {
        "limited",
        "limited_handing_over",
        "before_limit",
        "handover_failed",
        "agent_paused",
        "agent_exited",
        "watch",
    }
)
"""The board kinds rlx writes itself, never an agent (``services.team``, ``services.hooks``,
``services.fleet``, ``services.watch``)."""

ACCOUNTS_PAGE = "see the Accounts page"
"""Where in rlx an account is added, enabled or named: the app's Accounts page."""

IN_RLX: tuple[tuple[re.Pattern[str], str], ...] = (
    # fleet._refuse_the_captain_while_off, which a hand-over of the captain's row meets.
    (
        re.compile(
            r"the captain is experimental; turn it on with \S+ config set "
            r"experimental\.captain true, or [A-Z][A-Z0-9_]*=1"
        ),
        CAPTAIN_OFF_IN_RLX,
    ),
    # fleet._paused_by_the_owner: the refusal a hand-over gets (it is not the owner).
    (
        re.compile(
            r"ask the owner: their `[^`]*\bfleet resume\b[^`]*` \(or (Resume agents… in rlx)\) "
        ),
        r"ask the owner: their \1 ",
    ),
    # fleet.switch's own refusal of a paused row, the owner's.
    (
        re.compile(r": `[^`]*\bfleet resume\b[^`]*` brings it back, and a switch then moves it"),
        ": resume it, then move it",
    ),
    # fleet._refuse_a_replay_spawn_refuses: the captain's board is the home's.
    (re.compile(r" — `\S+ captain` starts it"), ""),
    # fleet._require_role.
    (re.compile(r"one bound with `\S+ team bind`, "), "one with a preset, "),
    # fleet._in_hand_over and fleet._replaced.
    (re.compile(r"`[^`]*\bfleet ls\b[^`]*` shows it come back; "), ""),
    (re.compile(r" \(`[^`]*\bfleet ls\b[^`]*` shows who is running\)"), ""),
    # fleet.switch with every account over the line.
    (re.compile(r", or `[^`]*\bfleet switch\b[^`]*` moves it by hand"), ""),
    # services.claude_accounts' name for a role's binding, as the app says it (_bound_to, _rung).
    (re.compile(r"\bthe role binding for '([^']+)'"), r"\1's preset"),
    (re.compile(r"\(bound to ([^()\s]+)\)"), r"(\1's preset)"),
    # services.claude_accounts' refusals (NoSuchAccount, WrongAgent, AmbiguousAccount, a slot
    # removed meanwhile, a project's default that no longer exists).
    (re.compile(r" \(see: \S+ accounts\)"), f" ({ACCOUNTS_PAGE})"),
    (
        re.compile(r"(; | — )see: \S+ accounts(?: default --project)?(?![\w-])"),
        rf"\1{ACCOUNTS_PAGE}",
    ),
    (
        re.compile(r": \S+ accounts (?:move <slot\|alias\|email> top|enable \S+)"),
        " on the Accounts page",
    ),
    # The hand-over's setting, a refusal's line, a stop's flag, a watch line's command.
    (re.compile(r' \(`on_limit = "switch"`\)'), ""),
    (re.compile(r"\bover switch_at\b"), "over the line"),
    (re.compile(r" \(--force\)"), " (forced)"),
    (re.compile(r": \S+ watch show .*\Z", re.S), ""),
    # The names of two subcommands said in prose: `hook hand-over` and `fleet auto-stop`.
    (re.compile(r"\bhand-over\b"), "handover"),
    (re.compile(r"\bstopped by auto-stop\b"), "stopped automatically"),
)
"""Each shell clause a stored line of rlx's can hold, and how asq and the phone say it: as the
builder's own app words say it where it has them (``prog.shell_advice``' ``app=``), else where
in rlx to act. A sentence stays whole: the role list stays, an owner's Resume stays theirs."""

PROGRAMS = ("rlx", "asq", "aisquare", "relax")
"""The names rlx is typed by (``views.doctor.PROGRAMS``, which a test holds this to)."""

RLX_COMMANDS = (
    "accounts", "agents", "auth", "board", "brief", "captain", "capture", "code", "config",
    "connectors", "context", "ctx", "doctor", "enforce", "exec", "explainability", "fleet",
    "hook", "init", "inject", "instances", "launch", "log", "login", "logout", "metrics",
    "move-home", "note", "open", "outcomes", "persona", "policy", "project", "remember",
    "remote", "reports", "serve", "service", "status", "sync", "task", "team", "tidy", "ui",
    "uninstall", "upgrade", "watch", "whoami", "why", "workspace",
)  # fmt: skip
"""Every top-level command of rlx's CLI (``views.doctor.RLX_COMMANDS``, which a test holds
this to): reading them off the CLI would load all of it here."""


COMMAND_PAIRS: tuple[str, ...] = (
    "accounts add", "accounts alias", "accounts default", "accounts disable", "accounts enable",
    "accounts list", "accounts move", "accounts order", "accounts remove", "accounts run",
    "accounts sessions", "accounts settings", "accounts share", "accounts statusline",
    "accounts trust", "accounts usage", "agents connect", "agents disconnect", "agents list",
    "agents refresh-hooks", "agents scan", "agents status", "agents use", "auth status",
    "auth token", "brief check", "brief create", "brief evidence", "brief finding", "brief link",
    "brief list", "brief show", "brief update", "captain actions", "captain attention",
    "captain bt", "captain chat", "captain log", "captain next", "captain resolve", "captain say",
    "captain serve", "captain since", "captain snooze", "captain uav", "captain voice",
    "captain wololo", "capture pause", "capture resume", "capture start", "capture status",
    "capture stop", "code find", "code index", "code refs", "code similar", "config get",
    "config list", "config redaction", "config reset", "config set", "connectors add",
    "connectors list", "connectors remove", "connectors status", "context add", "context edit",
    "context export", "context import", "context list", "context preview", "context promote",
    "context remove", "context search", "context show", "ctx add", "ctx edit", "ctx export",
    "ctx import", "ctx list", "ctx preview", "ctx promote", "ctx remove", "ctx search", "ctx show",
    "enforce disable", "enforce enable", "enforce status", "explainability disable",
    "explainability doctor", "explainability enable", "explainability env",
    "explainability post-root", "explainability register", "explainability reset",
    "explainability ship", "explainability status", "explainability studios", "explainability use",
    "explainability workspaces", "fleet adopt", "fleet attach", "fleet capacity", "fleet gate",
    "fleet ls", "fleet manager-policy", "fleet pause", "fleet reap", "fleet relabel",
    "fleet rename", "fleet restart", "fleet resume", "fleet shutdown", "fleet spawn",
    "fleet status", "fleet stop", "fleet switch", "fleet tell", "fleet top", "gate enroll",
    "gate lock", "gate status", "gate unlock", "group add", "group cap", "group create",
    "group delete", "group list", "group move", "group parent", "group remove", "group rename",
    "group route", "hook auto-stop", "hook before-limit", "hook codex", "hook compact-check",
    "hook event", "hook hand-over", "hook notification", "hook session-end", "hook session-start",
    "hook stop", "hook stop-failure", "hook user-prompt-submit", "key clear", "key set",
    "key show", "metrics backfill", "metrics ledger", "metrics list", "metrics ping",
    "metrics ship", "metrics show", "metrics stats", "metrics tokens", "persona attach",
    "persona edit", "persona export", "persona import", "persona list", "persona new",
    "persona rm", "persona show", "persona validate", "policy list", "project forget",
    "project fresh", "project info", "project link", "project list", "project move",
    "project onboard", "project pin", "project prune", "project rename", "project reset",
    "project switch", "project unpin", "remote allow-write", "remote install-page", "remote needs",
    "remote regenerate-password", "remote revoke", "remote serve", "remote status", "reports list",
    "reports prune", "reports seal", "reports show", "reports stats", "service install",
    "service refresh", "service restart", "service run", "service start", "service status",
    "service stop", "service sweep", "service tray", "service uninstall", "share off", "share on",
    "share preview", "share reset-id", "share status", "task add", "task block", "task claim",
    "task done", "task drop", "task list", "task next", "task release", "task reopen",
    "task review", "task show", "team bind", "team focus", "team harness", "team log", "team on",
    "team prune", "team read-env-file", "team role", "team show", "team signal", "team signals",
    "team spawn", "team standby", "team status", "team verify", "watch show", "workspace forget",
    "workspace fresh", "workspace info", "workspace link", "workspace list", "workspace move",
    "workspace onboard", "workspace pin", "workspace prune", "workspace rename", "workspace reset",
    "workspace switch", "workspace unpin",
)  # fmt: skip
"""Every command path of rlx's CLI, by its last two words (a sub-group's commands by its own
name). ``fleet resume`` is a command with no program word before it, said in prose ("wait for
fleet resume"), which the net catches as the phone's guard does (tester #5672). A pair counts
only when both words make a real path, so English that shares a word does not. A test holds
this to the CLI (``tests/test_remote_board_words.py``)."""

HYPHENATED_COMMANDS = (
    "allow-write", "auto-stop", "before-limit", "compact-check", "hand-over", "install-page",
    "manager-policy", "move-home", "post-root", "read-env-file", "refresh-hooks",
    "regenerate-password", "reset-id", "session-end", "session-start", "stop-failure",
    "user-prompt-submit",
)  # fmt: skip
"""Every hyphenated name in rlx's CLI (``regenerate-password``, ``read-env-file``): a word no
prose has, a command wherever it stands. A test holds this to the CLI."""


def _either(words: tuple[str, ...]) -> str:
    return "|".join(sorted(map(re.escape, words), key=lambda word: (-len(word), word)))


NAMES_A_COMMAND = re.compile(
    r"`"
    r"|(?<![\w-])--[a-z]"
    rf"|\b(?:{_either(PROGRAMS)}) (?:{_either(RLX_COMMANDS)})\b"
    rf"|\b(?:{_either(COMMAND_PAIRS)})\b"
    rf"|(?<![\w-])(?:{_either(HYPHENATED_COMMANDS)})(?![\w-])"
    r"|\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+="
)
"""What the net looks for in a line after :data:`IN_RLX`: a code span, a long flag, one of
rlx's commands with or without its program word (a path's last two words, a hyphenated name),
a variable set for a command (``AISQUARE_EXPERIMENTAL_CAPTAIN=1``): PHONE_GUARD's parts."""

_CLAUSES = (" — ", "; ")
"""What a line of rlx's is made of: its first clause, then the rest, each after one of these."""

_RESET = re.compile(r"(?:; its own limit resets| · resets) [^;—]*?(?=; | — |\Z)")
"""How a line says when a limit lifts (``hooks._own_reset``, ``team._limited_text``)."""


def _net(text: str) -> str:
    """``text``, or, while it still names a command (:data:`NAMES_A_COMMAND`), its first clause
    and when its limit resets: up to the command where the first clause names it."""
    hit = NAMES_A_COMMAND.search(text)
    if hit is None:
        return text
    first = min((at for at in (text.find(sep) for sep in _CLAUSES) if at >= 0), default=len(text))
    head = text[: min(first, hit.start())].rstrip(" :;,(—")
    reset = _RESET.search(text, len(head))
    said = head + (reset.group(0) if reset is not None and reset.start() >= first else "")
    return said if NAMES_A_COMMAND.search(said) is None else ""


def said_in_rlx(kind: str, text: str) -> str:
    """A line of ``kind`` as asq and the phone say it: rlx's own (:data:`MACHINE_KINDS`) in
    rlx's words (:data:`IN_RLX`), then through the net (:func:`_net`); an agent's whole."""
    if kind not in MACHINE_KINDS:
        return text
    for pattern, words in IN_RLX:
        text = pattern.sub(words, text)
    return _net(text)
